"""S7 checks: board routes/HTML vs Django on made-up households, concurrency (board creation,
same client_id retries, distinct revisions, 3000 limit), paired screen, 7-day purge and old
clear-batch restore (BUGS #4/#5). One workerd + Django at a time."""
import concurrent.futures, hashlib, json, os, re, sqlite3, sys, time, uuid, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from check_support import (Server, DjangoServer, DjangoClient, Client, FakeUpstream, compare,
                           sha256_hex, wait_memory, db_rows, db_one, db_exec, R)

failed = []
def ok(name, cond, more=""):
    if cond: print(f"PASS {name}")
    else:
        failed.append(name); print(f"FAIL {name}: {str(more)[:1400]}")

TOKEN = "D" * 43
DEVTOK = "device-token-abcdefghijklmnopqrstuvwxyz"
SEED = f"""
CREATE TABLE IF NOT EXISTS devices_hubdevice (
  id INTEGER PRIMARY KEY AUTOINCREMENT, household_id INTEGER NOT NULL, name TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE, approved_by_id INTEGER, approved_at TEXT NOT NULL,
  last_seen_at TEXT, revoked_at TEXT
);
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES
 (1, '', 'aaron', 'aaron@example.com', 'Aaron', '', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at, fahrenheit, latitude, longitude, place_name) VALUES
 (1, 'CPU', 'cpu', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00', 1, NULL, NULL, '');
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, vtodo_assignee_id, sort_order) VALUES
 (1, 1, 1, 'Aaron', '#0F766E', 'admin', 1, 0);
INSERT INTO django_session (session_key, session_data, expire_date) VALUES
 ('{sha256_hex(TOKEN)}', '{{"user_id":1}}', '2099-01-01T00:00:00+00:00');
INSERT INTO devices_hubdevice (id, household_id, name, token_hash, approved_at) VALUES
 (1, 1, 'Kitchen', '{sha256_hex(DEVTOK)}', '2026-01-01T00:00:00+00:00');
"""

def django_seed(dj):
    out = dj.shell("""
from apps.users.models import User
from apps.households.models import Household, HouseholdMember
from django.contrib.sessions.backends.db import SessionStore
u = User.objects.create(id=1, username='aaron', email='aaron@example.com', first_name='Aaron')
h = Household.objects.create(id=1, name='CPU', slug='cpu', timezone='America/Denver', vtodo_workspace_id=4, vtodo_chore_project_ids=[1], fahrenheit=True, latitude=None, longitude=None, place_name='')
HouseholdMember.objects.create(id=1, household=h, user=u, display_name='Aaron', role='admin', vtodo_assignee_id=1)
s = SessionStore(); s['_auth_user_id'] = '1'; s['_auth_user_backend'] = 'django.contrib.auth.backends.ModelBackend'; s['_auth_user_hash'] = u.get_session_auth_hash(); s.save(); print("SESSION:" + s.session_key)
""")
    return [x.split("SESSION:", 1)[1].strip() for x in out.splitlines() if "SESSION:" in x][0]

def stroke(points=(10, 10, 200, 120, 400, 300), color="ink", width="pen", sid=None):
    return {"id": str(sid or uuid.uuid4()), "p": list(points), "c": color, "w": width}

def hdr(cookie): return {"cookie": cookie}

def worker_client(server, cookie_token):
    c = Client(server); c.jar[(f"127.0.0.1:{server.port}", "/", "sessionid")] = cookie_token
    return c

wait_memory()
fake = FakeUpstream(8795)
worker = dj = None
try:
    worker = Server(port=8790, fake_port=8795, seed_sql=SEED)
    dj = DjangoServer(8870, 8795)
    dkey = django_seed(dj)
    wc = worker_client(worker, TOKEN)
    dc = DjangoClient(dj); dc.jar[("localhost:8870", "/", "sessionid")] = dkey
    # seed CSRF cookies by GETting the board page on both
    wr = wc.get("/hub/board/"); dr = dc.get("/hub/board/")
    ok("board page 200 on both", wr.status == 200 and dr.status == 200, (wr.status, dr.status))
    diffs = compare(dj.base, worker.main, [{"name": "board page empty", "path": "/hub/board/", "old_headers": hdr(dc.cookie_header()), "new_headers": hdr(wc.cookie_header())}])
    ok("board page HTML matches Django (empty)", not diffs, diffs)
    ok("board screen markers", all(x in wr.body for x in ["data-board", 'id="board-data"', 'data-color="danger"', 'data-screen="board"']))
    ok("board created once on GET", db_one(worker, "SELECT COUNT(*) FROM boards_board WHERE household_id=1") == 1 and dj.shell("from apps.boards.models import Board; print('COUNT:' + str(Board.objects.filter(household_id=1).count()))").split("COUNT:")[-1].strip() == "1")

    # anonymous redirects
    diffs = compare(dj.base, worker.main, [{"name": "board anon GET", "path": "/hub/board/"}])
    ok("board anonymous GET redirect like Django", not diffs, diffs)
    a = worker.post("/hub/board/strokes", body={"stroke": json.dumps(stroke())}, headers={"origin": worker.main})
    b = DjangoClient(dj).request("POST", "/hub/board/strokes", body=urllib.parse.urlencode({"stroke": json.dumps(stroke())}), headers={"content-type": "application/x-www-form-urlencoded", "origin": dj.base})
    ok("board anonymous POST without CSRF is 403 on both", a.status == 403 and b.status == 403, (a.status, b.status))

    def both(method, path, fields=None, raw_body=None):
        if method == "GET":
            a = wc.go("GET", path); b = dc.get(path)
            return a, b
        # form posts with CSRF on both
        a = wc.post_form(path, fields or {})
        # Django client post_form
        tok = dc.csrf()
        import urllib.parse
        body = urllib.parse.urlencode({**(fields or {}), "csrfmiddlewaretoken": tok})
        b = dc.request("POST", path, body=body, headers={"host": f"localhost:{dj.port}", "content-type": "application/x-www-form-urlencoded", "origin": dj.base, "referer": dj.base + path, "x-csrftoken": tok})
        return a, b
    def same(name, a, b, compare_body=True):
        if compare_body:
            ok(name, a.status == b.status and a.body == b.body, (a.status, a.body[:300], b.status, b.body[:300]))
        else:
            ok(name, a.status == b.status, (a.status, b.status, a.body[:200], b.body[:200]))

    A = stroke(); B = stroke(points=(0, 0, 5, 5, 100, 100, 400, 400), color="danger", width="marker"); R = stroke(points=(-50, 10.6, 99999, 2000))
    a, b = both("POST", "/hub/board/strokes", {"stroke": json.dumps(A)}); same("add stroke", a, b)
    ok("add returns rev 1", a.status == 200 and a.json == {"rev": 1}, a.body)
    a, b = both("POST", "/hub/board/strokes", {"stroke": json.dumps(A)}); same("add idempotent", a, b)
    ok("retry returns existing rev 1", a.json == {"rev": 1})
    ok("idempotent keeps one row", db_one(worker, "SELECT COUNT(*) FROM boards_stroke WHERE board_id=1") == 1 and db_one(worker, "SELECT revision FROM boards_board WHERE household_id=1") == 1)
    ok("stroke stores member, no device", db_rows(worker, "SELECT member_id, device_id FROM boards_stroke WHERE board_id=1")[0] == {"member_id": 1, "device_id": None}, db_rows(worker, "SELECT member_id, device_id FROM boards_stroke"))

    a, b = both("POST", "/hub/board/strokes", {"stroke": json.dumps(B)}); same("add second stroke", a, b)
    ok("second rev 2", a.json == {"rev": 2})
    a, b = both("POST", "/hub/board/strokes", {"stroke": json.dumps(R)}); same("add rounded stroke", a, b)
    ok("points rounded/clamped", db_one(worker, "SELECT points FROM boards_stroke WHERE client_id=?", (R["id"],)) == "[0, 11, 1600, 1000]", db_one(worker, "SELECT points FROM boards_stroke WHERE client_id=?", (R["id"],)))

    # bad strokes and too many points on both
    bads = [stroke(color="chartreuse"), stroke(width="crayon"), stroke(points=(1, 2, 3)), stroke(points=()), stroke(points=("a", 1)), stroke(points=(True, 1)), {"id": "not-a-uuid", "p": [1, 2], "c": "ink", "w": "pen"}]
    for i, bad in enumerate(bads):
        a, b = both("POST", "/hub/board/strokes", {"stroke": json.dumps(bad)}); same(f"bad stroke {i} refused", a, b)
        ok(f"bad stroke {i} status 400", a.status == 400 and b.status == 400)
    huge = stroke(points=[5] * 4002)
    a, b = both("POST", "/hub/board/strokes", {"stroke": json.dumps(huge)}); same("too many points", a, b)

    # page HTML with strokes matches
    diffs = compare(dj.base, worker.main, [{"name": "board page with strokes", "path": "/hub/board/", "old_headers": hdr(dc.cookie_header()), "new_headers": hdr(wc.cookie_header())}])
    ok("board page HTML matches Django (with strokes)", not diffs, diffs)

    # changes
    for since in [0, 1, 2, 3, 99]:
        a, b = both("GET", f"/hub/board/changes?since={since}")
        same(f"changes since {since}", a, b)
        if since == 0:
            ok("changes since 0 lists all three in order", a.status == 200 and [s["id"] for s in a.json["added"]] == [A["id"], B["id"], R["id"]] and a.json["deleted"] == [] and a.json["full"] is False and a.json["restorable"] is False, a.body)
        if since == 99:
            ok("changes since ahead sends full", a.json["full"] is True and len(a.json["added"]) == 3, a.body)
    a, b = both("GET", "/hub/board/changes?since=3"); same("changes at revision 204", a, b)
    a, b = both("GET", "/hub/board/changes?since=abc"); same("changes invalid since -> 0", a, b)
    a, b = both("GET", "/hub/board/changes"); same("changes without since -> 0", a, b)

    # delete and restore
    a, b = both("POST", "/hub/board/strokes/delete", {"ids": f"{A['id']},nonsense"}); same("delete stroke + junk id", a, b)
    a, b = both("GET", "/hub/board/changes?since=3"); same("changes after delete", a, b)
    ok("deleted lists A", a.json["deleted"] == [A["id"]] and a.json["added"] == [])
    a, b = both("POST", "/hub/board/strokes/restore", {"ids": A["id"]}); same("restore stroke", a, b)
    a, b = both("GET", "/hub/board/changes?since=4"); same("changes after restore", a, b)
    ok("restored A comes back on top with new rev", [s["id"] for s in a.json["added"]] == [A["id"]])
    a, b = both("POST", "/hub/board/strokes/delete", {"ids": str(uuid.uuid4())}); same("erasing nothing", a, b)
    a, b = both("GET", "/hub/board/changes?since=5"); same("erasing nothing moves nothing", a, b)
    ok("erasing nothing keeps revision 5 (204 at since 5)", a.status == 204)
    a, b = both("POST", "/hub/board/strokes/delete", {"ids": "nonsense"}); same("invalid ids 404", a, b, compare_body=False)
    ok("invalid ids 404", a.status == 404 and b.status == 404)
    # clear up to revision 3: A (now rev5) stays, B and R (rev2/3) clear
    a, b = both("POST", "/hub/board/clear?upto=3"); same("clear upto 3", a, b)
    ok("clear 204", a.status == 204)
    a, b = both("GET", "/hub/board/changes?since=5"); same("changes after clear", a, b)
    ok("clear removed B and R but kept A (drawn since upto)", sorted(a.json["deleted"]) == sorted([B["id"], R["id"]]) and a.json["added"] == [] and a.json["restorable"] is True, a.body)
    a, b = both("POST", "/hub/board/restore-cleared"); same("restore cleared", a, b)
    ok("restore-cleared 204", a.status == 204)
    a, b = both("GET", "/hub/board/changes?since=6"); same("changes after restore-cleared", a, b)
    ok("restore-cleared brings back last clear batch", sorted(s["id"] for s in a.json["added"]) == sorted([B["id"], R["id"]]) and a.json["restorable"] is False, a.body)
    a, b = both("POST", "/hub/board/clear"); same("clear needs a revision", a, b)
    ok("clear without upto is 400", a.status == 400 and a.body == "Which revision?")

    # BUGS #4: as today, what was wiped can be brought back until the next clear, however old it is
    C = stroke(); a, b = both("POST", "/hub/board/strokes", {"stroke": json.dumps(C)}); same("add C", a, b)
    # C now rev8; delete it into a clear batch so last_cleared would see it, then age it 8 days
    a, b = both("POST", "/hub/board/clear?upto=100"); same("clear all", a, b)
    old_ts = "2026-01-01T00:00:00+00:00"  # far older than 7 days
    # set deleted_at old on all deleted strokes
    for _ in range(20):
        try:
            db_exec(worker, "UPDATE boards_stroke SET deleted_at = ? WHERE deleted_rev IS NOT NULL", (old_ts,)); break
        except sqlite3.OperationalError: time.sleep(0.2)
    wc.get("/hub/board/")
    r = wc.get("/hub/board/changes?since=999")
    ok("BUGS#4: a wipe older than 7 days survives reading the board and can be brought back", db_one(worker, "SELECT COUNT(*) FROM boards_stroke WHERE board_id=1 AND clear_batch IS NOT NULL") > 0 and r.json.get("restorable") is True, r.body)
    a, b = both("POST", "/hub/board/clear?upto=100"); same("clear of an empty board", a, b)
    ok("BUGS#4: a clear that wipes nothing removes nothing", db_one(worker, "SELECT COUNT(*) FROM boards_stroke WHERE board_id=1 AND clear_batch IS NOT NULL") > 0)
    a, b = both("POST", "/hub/board/restore-cleared"); same("restore an old wipe", a, b)
    a, b = both("GET", "/hub/board/changes?since=9"); same("changes after restoring an old wipe", a, b)
    ok("BUGS#4: the old wipe is back", C["id"] in [x["id"] for x in a.json["added"]], a.body)
    a, b = both("POST", "/hub/board/clear?upto=100"); same("clear once more", a, b)
    for _ in range(20):
        try:
            db_exec(worker, "UPDATE boards_stroke SET deleted_at = ? WHERE deleted_rev IS NOT NULL", (old_ts,)); break
        except sqlite3.OperationalError: time.sleep(0.2)
    N = stroke(); a, b = both("POST", "/hub/board/strokes", {"stroke": json.dumps(N)}); same("add N", a, b)
    a, b = both("POST", "/hub/board/clear?upto=100"); same("the next clear", a, b)
    ok("BUGS#4: the next clear removes what is older than 7 days and keeps its own", [r["client_id"] for r in db_rows(worker, "SELECT client_id FROM boards_stroke WHERE board_id=1 AND deleted_rev IS NOT NULL")] == [N["id"]])

    # a paired screen draws as itself (device, no member)
    dvc = Client(worker)
    dvc.jar[(f"127.0.0.1:{worker.port}", "/", "vhub_device")] = DEVTOK
    dvc.get("/hub/board/")
    S = stroke(); resp = dvc.post_form("/hub/board/strokes", {"stroke": json.dumps(S)})
    ok("paired screen adds stroke", resp.status == 200 and resp.json.get("rev", 0) > 0, (resp.status, resp.body))
    row = db_rows(worker, "SELECT member_id, device_id FROM boards_stroke WHERE client_id=?", (S["id"],))
    ok("paired screen stroke has device and no member", row and row[0]["device_id"] == 1 and row[0]["member_id"] is None, row)
    # unpaired shell goes to /pair/
    shell = worker.get("/hub/board/", headers={"user-agent": "vHubView vHubShell/1.0"})
    ok("unpaired shell board -> /pair/", shell.status == 302 and shell.header("location") == "/pair/", shell)

    # same household isolation: a second household's user/session sees its own board only
    db_exec(worker, """
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES (2, '', 'zed', 'zed@example.com', 'Zed', '', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at, fahrenheit, place_name) VALUES (2, 'Other', 'other', 'America/Denver', NULL, '[]', '2026-01-01T00:00:00+00:00', 1, '');
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, sort_order) VALUES (2, 2, 2, 'Zed', '#0F766E', 'admin', 0);
""")
    T2 = "E" * 43
    db_exec(worker, "INSERT INTO django_session (session_key, session_data, expire_date) VALUES (?, ?, '2099-01-01T00:00:00+00:00')", (sha256_hex(T2), '{"user_id":2}'))
    oc = worker_client(worker, T2)
    ok("other household has empty board", oc.get("/hub/board/changes?since=0").status == 204)
    before = db_one(worker, "SELECT COUNT(*) FROM boards_stroke WHERE board_id=1 AND deleted_rev IS NULL")
    oc.post_form("/hub/board/strokes/delete", {"ids": S["id"]})
    oc.post_form("/hub/board/clear?upto=999", {})
    after = db_one(worker, "SELECT COUNT(*) FROM boards_stroke WHERE board_id=1 AND deleted_rev IS NULL")
    ok("other household cannot delete/clear this board", before == after and after >= 1, (before, after))
finally:
    if worker: worker.stop()
    if dj: dj.stop()

# --- concurrency and 3000 limit on fresh workers ----------------------------------------------
SEED_FRESH = """
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES
 (1, '', 'aaron', 'aaron@example.com', 'Aaron', '', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at, fahrenheit, place_name) VALUES
 (1, 'CPU', 'cpu', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00', 1, '');
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, vtodo_assignee_id, sort_order) VALUES
 (1, 1, 1, 'Aaron', '#0F766E', 'admin', 1, 0);
INSERT INTO django_session (session_key, session_data, expire_date) VALUES
 ('%s', '{"user_id":1}', '2099-01-01T00:00:00+00:00');
""" % sha256_hex(TOKEN)

worker = None
try:
    worker = Server(port=8790, fake_port=8795, seed_sql=SEED_FRESH)
    def fresh_client():
        c = worker_client(worker, TOKEN); c.get("/hub/board/"); return c
    # simultaneous board creation: many GET /hub/board/ racing on a new household
    workers = [fresh_client() for _ in range(8)]
    # fresh_client GET /hub/board/ already created; instead clear board before race
    for _ in range(20):
        try: db_exec(worker, "DELETE FROM boards_stroke; DELETE FROM boards_board"); break
        except sqlite3.OperationalError: time.sleep(0.2)
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        res = list(pool.map(lambda c: c.get("/hub/board/").status, workers))
    ok("concurrent board creation: one board row", all(s == 200 for s in res) and db_one(worker, "SELECT COUNT(*) FROM boards_board WHERE household_id=1") == 1, (res, db_rows(worker, "SELECT id, household_id FROM boards_board")))
    c = workers[0]
    # same client_id concurrently: one stroke, all answer same rev 1
    SAME = stroke()
    def add_same(_):
        cl = worker_client(worker, TOKEN)
        # csrf cookie copied from c jar
        for k, v in c.jar.items(): cl.jar[k] = v
        return cl.post_form("/hub/board/strokes", {"stroke": json.dumps(SAME)})
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        outs = list(pool.map(add_same, range(8)))
    ok("concurrent same client_id: all rev 1, one row", all(o.status == 200 and o.json.get("rev") == 1 for o in outs) and db_one(worker, "SELECT COUNT(*) FROM boards_stroke") == 1, ([(o.status, o.body) for o in outs], db_one(worker, "SELECT COUNT(*) FROM boards_stroke")))
    # distinct strokes concurrently: distinct revisions 2..11 and revision 11
    def add_distinct(i):
        cl = worker_client(worker, TOKEN)
        for k, v in c.jar.items(): cl.jar[k] = v
        return cl.post_form("/hub/board/strokes", {"stroke": json.dumps(stroke(sid=uuid.UUID(int=0x10000000000000000000000000000000 + i)))})
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        outs = list(pool.map(add_distinct, range(10)))
    revs = sorted(o.json.get("rev") for o in outs if o.status == 200)
    ok("concurrent distinct strokes: distinct revisions 2..11", revs == list(range(2, 12)) and db_one(worker, "SELECT revision FROM boards_board WHERE household_id=1") == 11, (revs, [(o.status, o.body) for o in outs], db_rows(worker, "SELECT id, household_id, revision FROM boards_board")))
finally:
    if worker: worker.stop()

# --- full board at 2999: only one of two simultaneous adds succeeds ------------------------
SEED_FULL = SEED_FRESH + """
INSERT INTO boards_board (id, household_id, title, revision, updated_at, sort_order) VALUES (1, 1, 'Board', 2999, '2026-01-01T00:00:00+00:00', 0);
WITH RECURSIVE seq(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM seq WHERE x < 2999)
INSERT INTO boards_stroke (board_id, client_id, points, color, width, rev, created_at)
SELECT 1, printf('00000000-0000-4000-8000-%012d', x), '[1, 2]', 'ink', 'pen', x, '2026-01-01T00:00:00+00:00' FROM seq;
"""
worker = None
try:
    worker = Server(port=8790, fake_port=8795, seed_sql=SEED_FULL)
    c1 = worker_client(worker, TOKEN); c1.get("/hub/board/")
    c2 = worker_client(worker, TOKEN)
    for k, v in c1.jar.items(): c2.jar[k] = v
    s1, s2 = stroke(), stroke()
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        f1 = pool.submit(c1.post_form, "/hub/board/strokes", {"stroke": json.dumps(s1)})
        f2 = pool.submit(c2.post_form, "/hub/board/strokes", {"stroke": json.dumps(s2)})
        r1, r2 = f1.result(), f2.result()
    statuses = sorted([r1.status, r2.status])
    ok("at 2999 visible, simultaneous adds: one 200, one 409 full", statuses == [200, 409] and "full" in ([r1.body, r2.body][0] + [r1.body, r2.body][1]), (r1.status, r1.body, r2.status, r2.body))
    ok("board never exceeds 3000 visible", db_one(worker, "SELECT COUNT(*) FROM boards_stroke WHERE board_id=1 AND deleted_rev IS NULL") == 3000)
    c3 = worker_client(worker, TOKEN)
    for k, v in c1.jar.items(): c3.jar[k] = v
    r = c3.post_form("/hub/board/strokes", {"stroke": json.dumps(stroke())})
    ok("full board refuses another stroke with exact message", r.status == 409 and r.body == "The board is full. Clear it or rub some out to keep drawing.", (r.status, r.body))
    # restore also respects the 3000 limit (clear one stroke, add one, then try restore -> 409)
    one = db_rows(worker, "SELECT client_id FROM boards_stroke WHERE board_id=1 AND deleted_rev IS NULL ORDER BY id LIMIT 1")[0]["client_id"]
    c3.post_form("/hub/board/strokes/delete", {"ids": one})
    r = c3.post_form("/hub/board/strokes", {"stroke": json.dumps(stroke())})
    ok("after deleting one, add succeeds", r.status == 200, (r.status, r.body))
    r = c3.post_form("/hub/board/strokes/restore", {"ids": one})
    ok("restore refuses when board full", r.status == 409 and r.body == "The board is full. Clear it or rub some out to keep drawing.", (r.status, r.body))
    # H1: 500 ids in one delete/restore stay one bound JSON parameter (D1 allows 100).
    ids500 = [x["client_id"] for x in db_rows(worker, "SELECT client_id FROM boards_stroke WHERE board_id=1 AND deleted_rev IS NULL ORDER BY id LIMIT 500")]
    ok("H1: 500 visible strokes selected for one gesture", len(ids500) == 500, len(ids500))
    r = c3.post_form("/hub/board/strokes/delete", {"ids": ",".join(ids500)})
    ok("H1: deleting 500 stroke ids in one request succeeds", r.status == 204 and db_one(worker, "SELECT COUNT(*) FROM boards_stroke WHERE board_id=1 AND deleted_rev IS NULL") == 2500,
       (r.status, r.body[:300], db_one(worker, "SELECT COUNT(*) FROM boards_stroke WHERE board_id=1 AND deleted_rev IS NULL")))
    r = c3.post_form("/hub/board/strokes/restore", {"ids": ",".join(ids500)})
    ok("H1: restoring 500 stroke ids in one request succeeds", r.status == 204 and db_one(worker, "SELECT COUNT(*) FROM boards_stroke WHERE board_id=1 AND deleted_rev IS NULL") == 3000,
       (r.status, r.body[:300], db_one(worker, "SELECT COUNT(*) FROM boards_stroke WHERE board_id=1 AND deleted_rev IS NULL")))
finally:
    if worker: worker.stop()
    fake.close()

if failed:
    print(f"\n{len(failed)} FAILED: {failed}")
    sys.exit(1)
print("\nALL S7 CHECKS PASSED")
