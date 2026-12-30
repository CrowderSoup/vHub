"""S6 hub checks: Worker screens/actions compared with the Django app running locally on the
CPU fixture data, BUGS #1/#2, permissions, and live-source failure/concurrency behaviour."""
import concurrent.futures, glob, http.client, json, os, re, signal, sqlite3, subprocess, sys, tempfile, threading, time, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); APP = os.path.dirname(ROOT)
CROWDER = os.path.dirname(APP)
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(CROWDER, "vSuite-blood", "common", "dev"))
from oidc import Provider
from local import Server, Client
from compare import norm_html
PORT = int(os.environ.get("VHUB_HUB_PORT", "8830")); IPORT = int(os.environ.get("VHUB_HUB_IDP_PORT", "8831")); DPORT = int(os.environ.get("VHUB_HUB_DJ_PORT", "8832"))
PORT2 = int(os.environ.get("VHUB_HUB_PORT2", "8841")); FPORT2 = int(os.environ.get("VHUB_HUB_FAKE_PORT", "8840"))
failed = []
def ok(name, cond, more=""):
    if cond: print("PASS", name)
    else: failed.append(name); print("FAIL", name, str(more)[:1600])
def login(server, client, person, idp):
    idp.person = dict(person)
    r = client.get("/accounts/oidc/pocketid/login/")
    tok = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r.body).group(1)
    r = client.post("/accounts/oidc/pocketid/login/", body="", headers={"content-type": "application/x-www-form-urlencoded", "origin": server.main, "x-csrftoken": tok})
    if r.status != 302: return r
    loc = urllib.parse.urlsplit(r.header("location"))
    c = http.client.HTTPConnection("127.0.0.1", loc.port, timeout=10)
    c.request("GET", loc.path + "?" + loc.query); pr = c.getresponse(); pr.read(); cb = pr.getheader("location"); c.close()
    cbu = urllib.parse.urlsplit(cb)
    return client.go("GET", cbu.path + "?" + cbu.query)
def form_post(client, path, fields, csrf):
    body = urllib.parse.urlencode({**fields, "csrfmiddlewaretoken": csrf})
    return client.post(path, body=body, headers={"content-type": "application/x-www-form-urlencoded", "origin": client.s.main, "sec-fetch-site": "same-origin", "x-csrftoken": csrf})
def norm_for_compare(html):
    t = norm_html(html)
    # dynamic clock/date and light span timestamps are normalised; structure/attributes stay exact
    t = re.sub(r"<span data-clock=\?> [^<]+ </span>", "<span data-clock> <clock> </span>", t)
    t = re.sub(r"<small data-date=\?> [^<]+ </small>", "<small data-date> <date> </small>", t)
    t = re.sub(r'data-light="[^"]*"', 'data-light="<light>"', t)
    return t
class Dj:
    def __init__(self):
        self.port = DPORT; self.main = f"http://localhost:{DPORT}"; self.db = tempfile.mktemp(prefix="vhub-djhub-", suffix=".sqlite3", dir="/tmp/opencode")
        self.env = os.environ.copy()
        self.env.update(DJANGO_SETTINGS_MODULE="config.test_settings", DATABASE_URL="sqlite:///" + self.db,
                        POCKET_ID_URL=f"http://127.0.0.1:{IPORT}", POCKET_ID_CLIENT_ID="vhub", POCKET_ID_CLIENT_SECRET="dev-secret",
                        HUB_SOURCE="fixture", ALLOWED_HOSTS="localhost,127.0.0.1", DEBUG="1")
        subprocess.run([os.path.join(APP, ".venv/bin/python"), "manage.py", "migrate", "--noinput"], cwd=APP, env=self.env, check=True, stdout=subprocess.DEVNULL)
        code = '''
from django.contrib.auth import get_user_model, SESSION_KEY, BACKEND_SESSION_KEY, HASH_SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
from apps.households.models import Household, HouseholdMember
U=get_user_model(); u=U.objects.create_user("admin", email="admin@example.com", password="x")
h=Household.objects.create(name="CPU", slug="cpu", timezone="America/Denver", vtodo_workspace_id=4, vtodo_chore_project_ids=[1])
for i,(name,role,col,assignee,user) in enumerate([("Aaron","admin","#0F766E",1,u),("Avery","admin","#C3722C",3,None),("Eloise","kid","#7C5CC4",4,None),("Rosa","kid","#D0507A",5,None)]):
    HouseholdMember.objects.create(id=i+1, household=h, user=user, display_name=name, role=role, color=col, vtodo_assignee_id=assignee, sort_order=i)
s=SessionStore(); s[SESSION_KEY]=str(u.pk); s[BACKEND_SESSION_KEY]="django.contrib.auth.backends.ModelBackend"; s[HASH_SESSION_KEY]=u.get_session_auth_hash(); s.save(); print("SESSION="+s.session_key)
'''
        r = subprocess.run([os.path.join(APP, ".venv/bin/python"), "-c", "import django; django.setup();" + code], cwd=APP, env=self.env, check=True, capture_output=True, text=True)
        self.sess = re.search(r"SESSION=(\S+)", r.stdout).group(1)
        self.proc = subprocess.Popen([os.path.join(APP, ".venv/bin/python"), "manage.py", "runserver", f"localhost:{DPORT}", "--noreload"], cwd=APP, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(160):
            try:
                c = http.client.HTTPConnection("127.0.0.1", DPORT, timeout=2); c.request("GET", "/healthz", headers={"host": f"localhost:{DPORT}"}); rr = c.getresponse(); rr.read(); c.close()
                if rr.status == 200: return
            except Exception: pass
            time.sleep(0.25)
        raise RuntimeError("django didn't start")
    def stop(self):
        if self.proc.poll() is None:
            try: os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError: pass
            try: self.proc.wait(10)
            except subprocess.TimeoutExpired: os.killpg(self.proc.pid, signal.SIGKILL)
        for p in (self.db, self.db+"-wal", self.db+"-shm"):
            try: os.unlink(p)
            except OSError: pass
    def request(self, method, path, body=None, headers=None):
        h = {"host": f"localhost:{DPORT}", "cookie": f"sessionid={self.sess}"}
        if headers: h.update(headers)
        if isinstance(body, dict):
            body = urllib.parse.urlencode(body); h.setdefault("content-type", "application/x-www-form-urlencoded")
        c = http.client.HTTPConnection("127.0.0.1", DPORT, timeout=30); c.request(method, path, body=body, headers=h); r = c.getresponse(); data = r.read(); hd = r.getheaders(); st = r.status; c.close()
        class RR:
            pass
        x = RR(); x.status = st; x.raw = data; x.headers = hd; x.body = data.decode("utf-8", "replace")
        def hdr(n):
            for k,v in hd:
                if k.lower() == n: return v
        x.header = hdr
        return x

seed = """
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at) VALUES (1, 'CPU', 'cpu', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00');
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES (60, '', 'admin', 'admin@example.com', 'Ada', 'Admin', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, vtodo_assignee_id, sort_order) VALUES
 (1, 1, 60, 'Aaron', '#0F766E', 'admin', 1, 0),
 (2, 1, NULL, 'Avery', '#C3722C', 'admin', 3, 1),
 (3, 1, NULL, 'Eloise', '#7C5CC4', 'kid', 4, 2),
 (4, 1, NULL, 'Rosa', '#D0507A', 'kid', 5, 3);
"""
idp = Provider(IPORT, client="vhub", secret="dev-secret")
worker = dj = None
try:
    worker = Server(port=PORT, issuer=idp.issuer, seed_sql=seed, hub_source="fixture")
    admin = Client(worker)
    ok("hub: admin signs in", login(worker, admin, {"sub": "sub-admin", "preferred_username": "admin", "email": "admin@example.com", "email_verified": True}, idp).status == 302)
    dj = Dj()
    # fetch CSRF cookie/token from Django page and Worker page
    def csrf_from_worker():
        r = admin.get("/hub/"); m = re.search(r'data-csrf="([^"]+)"', r.body); return m.group(1)
    csrf = csrf_from_worker()
    r = dj.request("GET", "/hub/")
    dj_csrf = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r.body)
    # Django hub templates include csrf token in forms only; also Set-Cookie csrftoken header
    dj_tok = None
    for k,v in r.headers:
        if k.lower() == "set-cookie" and v.startswith("csrftoken="): dj_tok = v.split(";",1)[0].split("=",1)[1]
    def dj_post(path, fields):
        body = urllib.parse.urlencode({**fields, "csrfmiddlewaretoken": dj_tok})
        return dj.request("POST", path, body=body, headers={"content-type": "application/x-www-form-urlencoded", "origin": f"http://localhost:{DPORT}", "referer": f"http://localhost:{DPORT}/hub/", "x-csrftoken": dj_tok, "cookie": f"sessionid={dj.sess}; csrftoken={dj_tok}"})
    cases = ["/hub/", "/hub/day/4/", "/hub/day/everyone/", "/hub/day/2/", "/hub/week/", "/hub/week/?w=1",
             "/hub/lists/aaaaaaaa-0000-4000-8000-000000000001/", "/hub/lists/aaaaaaaa-0000-4000-8000-000000000002/"]
    for path in cases:
        wr = admin.get(path); dr = dj.request("GET", path)
        o = norm_for_compare(dr.body).split(" "); n = norm_for_compare(wr.body).split(" ")
        i = next((i for i,(a,b) in enumerate(zip(o,n)) if a != b), min(len(o),len(n)))
        ok(f"hub page parity: {path}", wr.status == dr.status == 200 and o == n,
           (wr.status, dr.status, i, "OLD:", o[max(0,i-8):i+12], "NEW:", n[max(0,i-8):i+12]))
    # BUGS #1 idle parsing never 500s
    for q in ("?idle=abc", "?idle=", "?idle=-5", "?idle=99999999"):
        r = admin.get("/hub/" + q)
        ok(f"BUGS #1 hub idle {q} is 200 with a safe value", r.status == 200 and "data-idle-after=" in r.body, r.status)
    ok("BUGS #1 invalid idle falls back to config (300s)", 'data-idle-after="300"' in admin.get("/hub/?idle=abc").body)
    # add item parity + wrong stale + re-add checked
    L1 = "aaaaaaaa-0000-4000-8000-000000000001"
    wr = form_post(admin, f"/hub/lists/{L1}/items", {"text": "  Pickles  "}, csrf)
    dr = dj_post(f"/hub/lists/{L1}/items", {"text": "  Pickles  "})
    ok("add list item parity", wr.status == dr.status == 200 and norm_for_compare(wr.body) == norm_for_compare(dr.body), (wr.status, dr.status, norm_for_compare(wr.body)[:400], norm_for_compare(dr.body)[:400]))
    ok("added item visible after refresh", "Pickles" in admin.get(f"/hub/lists/{L1}/").body)
    wr = form_post(admin, f"/hub/lists/{L1}/items", {"text": "EGGS"}, csrf)
    dr = dj_post(f"/hub/lists/{L1}/items", {"text": "EGGS"})
    ok("re-adding checked item unchecks once (parity)", wr.status == dr.status == 200 and norm_for_compare(wr.body) == norm_for_compare(dr.body) and wr.body.count("Eggs") == dr.body.count("Eggs"), (wr.body[:300], dr.body[:300]))
    # complete chore + double completion (idempotent 204) + not-due 404 + GET 405
    wr1 = form_post(admin, "/hub/chores/9004/done", {}, csrf)
    dr1 = dj_post("/hub/chores/9004/done", {})
    ok("complete chore 204 parity", wr1.status == dr1.status == 204, (wr1.status, dr1.status))
    wr2 = form_post(admin, "/hub/chores/9004/done", {}, csrf)
    ok("second completion of same chore is idempotent 204", wr2.status == 204, wr2.status)
    wr = form_post(admin, "/hub/chores/491/done", {}, csrf)
    ok("not-due-today chore completion 404", wr.status == 404, wr.status)
    wr = admin.get("/hub/chores/9004/done")
    ok("complete chore is POST-only (405)", wr.status == 405 and wr.header("allow") == "POST", wr.status)
    # after completion parity home and day
    for path in ("/hub/", "/hub/day/4/", "/hub/day/everyone/"):
        wr = admin.get(path); dr = dj.request("GET", path)
        ok(f"hub page parity after write: {path}", wr.status == dr.status == 200 and norm_for_compare(wr.body) == norm_for_compare(dr.body),
           (next(((i,a[:20],b[:20]) for i,(a,b) in enumerate(zip(norm_for_compare(wr.body).split(' '), norm_for_compare(dr.body).split(' '))) if a!=b), None)))
    # permission: anonymous, shell, paired screen no menu
    anon = Client(worker)
    r = anon.get("/hub/")
    ok("anonymous /hub/ redirects to login", r.status == 302 and "/login/" in (r.header("location") or ""), r)
    # seed a paired device and use its cookie
    import hashlib
    devhash = hashlib.sha256(b"hubdevtok").hexdigest()
    c = sqlite3.connect(glob.glob(os.path.join(worker.state, "d1", "**", "*.sqlite"), recursive=True)[0] if False else [f for f in glob.glob(os.path.join(worker.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f][0])
    c.execute("INSERT INTO devices_hubdevice (id, household_id, name, token_hash, approved_at) VALUES (9, 1, 'Kitchen', ?, '2026-01-01T00:00:00+00:00')", (devhash,)); c.commit(); c.close()
    paired = Client(worker); paired.jar[(paired.host, "/", "vhub_device")] = "hubdevtok"
    r = paired.get("/hub/")
    ok("paired screen reaches hub without login and no phone menu", r.status == 200 and "data-screen=\"home\"" in r.body and "class=\"hub-menu\"" not in r.body and "data-tz=\"America/Denver\"" in r.body, r.status)
    # --- live-source failures/concurrency: never claim a save that didn't happen -------------
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import datetime as dt, zoneinfo
    worker.stop(); worker = None
    dj.stop(); dj = None
    L1 = "aaaaaaaa-0000-4000-8000-000000000001"
    class FState:
        patches = 0; task_status = "open"; list_get_mode = "ok"; list_index_mode = "ok"; ops_mode = "ok"
        items = [{"id": "m1", "text": "Milk", "checked": False}]; revision = 1
    FS = FState()
    class FHandler(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def ans(self, st, body=""):
            d = json.dumps(body).encode() if not isinstance(body, str) else body.encode()
            self.send_response(st); self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(d))); self.end_headers()
            try: self.wfile.write(d)
            except Exception: pass
        def do_GET(self):
            u = urllib.parse.urlsplit(self.path); path = u.path
            today = dt.datetime.now(zoneinfo.ZoneInfo("America/Denver")).date().isoformat()
            if path == "/api/v1/statuses/": return self.ans(200, [{"slug": "done", "is_done": True}])
            if path == "/api/v1/tasks/":
                t = {"id": 9001, "title": "Live chore", "status": FS.task_status, "due_date": today, "is_archived": False}
                if FS.task_status == "done": t["completed_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                return self.ans(200, [t])
            if path == "/api/v1/lists":
                if FS.list_index_mode == "fail": return self.ans(500, {"error": {"code": "down", "message": "down"}})
                return self.ans(200, {"lists": [{"id": L1, "path": "/Test list.list"}]})
            if path == f"/api/v1/lists/{L1}":
                if FS.list_get_mode == "fail": return self.ans(500, {"error": {"code": "down", "message": "down"}})
                return self.ans(200, {"id": L1, "title": "Test list", "revision": FS.revision, "items": FS.items})
            self.ans(404, {})
        def do_POST(self):
            n = int(self.headers.get("content-length") or 0); body = self.rfile.read(n).decode() if n else ""
            u = urllib.parse.urlsplit(self.path)
            if u.path == f"/api/v1/lists/{L1}/ops":
                if FS.ops_mode == "slow": time.sleep(6); return self.ans(500, {"error": {"code": "slow", "message": "slow"}})
                if FS.ops_mode == "fail": return self.ans(500, {"error": {"code": "down", "message": "down"}})
                payload = json.loads(body)
                results = []
                for op in payload.get("ops", []):
                    if op["op"] == "add":
                        iid = "new%d" % (len(FS.items) + 1); FS.items.append({"id": iid, "text": op["text"], "checked": False}); results.append({"id": iid})
                    elif op["op"] == "uncheck":
                        next(i for i in FS.items if i["id"] == op["id"])["checked"] = False; results.append({})
                FS.revision += 1
                if FS.ops_mode == "ok_then_get_fail": FS.list_get_mode = "fail"
                return self.ans(200, {"id": L1, "title": "Test list", "revision": FS.revision, "items": FS.items, "results": results})
            self.ans(404, {})
        def do_PATCH(self):
            n = int(self.headers.get("content-length") or 0); self.rfile.read(n)
            FS.patches += 1
            if FS.patch_mode == "slow": time.sleep(6); return self.ans(500, "slow")
            if FS.patch_mode == "fail": return self.ans(500, "down")
            FS.task_status = "done"; return self.ans(200, "")
    FHandler.patch_mode = "ok"
    FHandler.patch_mode = "ok"
    # mode lives on the shared state for simple mutation
    class FServer(ThreadingHTTPServer):
        daemon_threads = True; allow_reuse_address = True
    # attach mode via FS using a property-like attribute
    class FS2(FState):
        patch_mode = "ok"
    # monkey-patch handler to read FS2.patch_mode
    orig_patch = FHandler.do_PATCH
    def do_patch(self):
        n = int(self.headers.get("content-length") or 0); self.rfile.read(n); FS.patches += 1
        mode = getattr(FS2, "patch_mode", "ok")
        if mode == "slow": time.sleep(6); return self.ans(500, "slow")
        if mode == "fail": return self.ans(500, "down")
        FS.task_status = "done"; return self.ans(200, "")
    FHandler.do_PATCH = do_patch
    fake = FServer(("127.0.0.1", FPORT2), FHandler)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    live_seed = """
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at) VALUES (1, 'CPU', 'cpu', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00');
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES (60, '', 'admin', 'admin@example.com', 'Ada', 'Admin', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, vtodo_assignee_id, sort_order) VALUES (1, 1, 60, 'Aaron', '#0F766E', 'admin', 1, 0);
"""
    live = Server(port=PORT2, issuer=idp.issuer, seed_sql=live_seed, vtodo_url=f"http://127.0.0.1:{FPORT2}", vtodo_token="tok_vtodo",
                  vjournal_url=f"http://127.0.0.1:{FPORT2}", vjournal_token="tok_vjournal", hub_source="live")
    try:
        la = Client(live)
        ok("live hub: admin signs in", login(live, la, {"sub": "sub-live", "preferred_username": "admin", "email": "admin@example.com", "email_verified": True}, idp).status == 302)
        lc = next(v for (h,p,k),v in la.jar.items() if k == "csrftoken")
        def lform(path, fields): return form_post(la, path, fields, lc)
        r = la.get("/hub/")
        ok("live hub home shows live chore and list", r.status == 200 and "Live chore" in r.body and "Test list" in r.body, r.status)
        FS2.patch_mode = "fail"; FS.patches = 0
        r = lform("/hub/chores/9001/done", {})
        ok("vTodo 500 on complete returns 502 and does not claim saved", r.status == 502 and "vTodo didn't take it" in r.body, (r.status, r.body[:100]))
        r = la.get("/hub/day/everyone/")
        ok("after failed complete the chore is still shown open", r.status == 200 and "Live chore" in r.body and 'data-chore="9001"' in r.body, r.status)
        FS2.patch_mode = "slow"; t0 = time.time(); r = lform("/hub/chores/9001/done", {}); elapsed = time.time() - t0
        ok("vTodo slow past 5s on complete returns 502", r.status == 502 and 4.5 <= elapsed < 8.0, (r.status, elapsed))
        FS2.patch_mode = "ok"; FS.task_status = "open"; FS.patches = 0
        # two screens at once
        c2 = Client(live); c2.jar = dict(la.jar)
        def comp(cl):
            return form_post(cl, "/hub/chores/9001/done", {}, lc).status
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            got = list(pool.map(comp, [la, c2]))
        ok("two screens completing the same chore at once both get 204", sorted(got) == [204, 204], got)
        FS.task_status = "open"; FS.ops_mode = "ok"; FS.list_get_mode = "ok"; FS.list_index_mode = "ok"
        r = lform(f"/hub/lists/{L1}/items", {"text": "Pickles"})
        ok("live list add saves and shows Pickles", r.status == 200 and "Pickles" in r.body, r.body[:200])
        FS.ops_mode = "fail"
        r = lform(f"/hub/lists/{L1}/items", {"text": "Beans"})
        ok("vJournal down on add shows error partial, not a saved item", r.status == 200 and "That didn&#x27;t save. Try again." in r.body and "Beans" not in r.body, r.body[:300])
        FS.ops_mode = "slow"; t0 = time.time(); r = lform(f"/hub/lists/{L1}/items", {"text": "Slowbeans"}); elapsed = time.time() - t0
        ok("vJournal slow past 5s on add shows error partial, no false save", r.status == 200 and "That didn&#x27;t save. Try again." in r.body and "Slowbeans" not in r.body and 4.5 <= elapsed < 8.0, (r.status, elapsed))
        FS.ops_mode = "ok"; FS.list_index_mode = "fail"; FS.list_get_mode = "fail"
        r = la.get("/hub/")
        ok("vJournal down on home still renders with no list cards", r.status == 200 and 'data-screen="home"' in r.body, r.status)
        r = lform(f"/hub/lists/{L1}/items", {"text": "NoList"})
        ok("BUGS #2: vJournal down on add item returns error partial (no 500)", r.status == 200 and "That didn&#x27;t save. Try again." in r.body, (r.status, r.body[:200]))
        FS.list_index_mode = "ok"; FS.list_get_mode = "ok"; FS.ops_mode = "ok_then_get_fail"
        r = lform(f"/hub/lists/{L1}/items", {"text": "Cheese"})
        ok("BUGS #2: vJournal down on refresh after add returns error partial (no 500)", r.status == 200 and "That didn&#x27;t save. Try again." in r.body, (r.status, r.body[:200]))
        FS.ops_mode = "ok"; FS.list_get_mode = "ok"
        r = la.get("/hub/")
        ok("added item shows after generation bump / refresh", r.status == 200 and "Cheese" in r.body, r.status)
    finally:
        live.stop()
        try: fake.shutdown(); fake.server_close()
        except Exception: pass

finally:
    if worker: worker.stop()
    if dj: dj.stop()
    idp.close()
if failed:
    print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nALL S6 HUB CHECKS PASSED")
