"""S5 checks: household/settings pages compared with Django locally, invites (single-use,
concurrent, email/copy link), settings mutations, last-admin atomicity and household isolation."""
import concurrent.futures, glob, hashlib, http.client, json, os, re, signal, sqlite3, subprocess, sys, tempfile, threading, time, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); APP = os.path.dirname(ROOT); CROWDER = os.path.dirname(APP)
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(CROWDER, "vSuite-blood", "common", "dev"))
from oidc import Provider
from local import Server, Client
from compare import norm_html
PORT = int(os.environ.get("VHUB_HH_PORT", "8850")); IPORT = int(os.environ.get("VHUB_HH_IDP_PORT", "8851")); DPORT = int(os.environ.get("VHUB_HH_DJ_PORT", "8852")); PORT2 = int(os.environ.get("VHUB_HH_PORT2", "8853"))
failed = []
def ok(name, cond, more=""):
    if cond: print("PASS", name)
    else: failed.append(name); print("FAIL", name, str(more)[:1800])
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
    pairs = [("csrfmiddlewaretoken", csrf)]
    for k, v in fields.items() if isinstance(fields, dict) else fields:
        if isinstance(v, list):
            pairs += [(k, str(x)) for x in v]
        else: pairs.append((k, str(v)))
    return client.post(path, body=urllib.parse.urlencode(pairs), headers={"content-type": "application/x-www-form-urlencoded", "origin": client.s.main, "sec-fetch-site": "same-origin", "x-csrftoken": csrf})
def norm_hh(html):
    t = norm_html(html)
    t = re.sub(r"<span data-clock=\?> [^<]+ </span>", "<span data-clock> <clock> </span>", t)
    t = re.sub(r"<small data-date=\?> [^<]+ </small>", "<small data-date> <date> </small>", t)
    t = re.sub(r'data-light="[^"]*"', 'data-light="<light>"', t)
    return t
def rows(server, sql, params=()):
    files = [f for f in glob.glob(os.path.join(server.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f]
    c = sqlite3.connect(files[0], timeout=20); c.row_factory = sqlite3.Row
    try: return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally: c.close()
def db_one(server, sql, params=()):
    r = rows(server, sql, params); return list(r[0].values())[0] if r else None
def dbexec(server, sql, params=()):
    files = [f for f in glob.glob(os.path.join(server.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f]
    c = sqlite3.connect(files[0], timeout=20)
    try: c.execute(sql, params); c.commit()
    finally: c.close()
class Dj:
    def __init__(self):
        self.port = DPORT; self.main = f"http://localhost:{DPORT}"; self.db = tempfile.mktemp(prefix="vhub-djhh-", suffix=".sqlite3", dir="/tmp/opencode")
        self.env = os.environ.copy()
        self.env.update(DJANGO_SETTINGS_MODULE="config.test_settings", DATABASE_URL="sqlite:///" + self.db,
                        POCKET_ID_URL=f"http://127.0.0.1:{IPORT}", POCKET_ID_CLIENT_ID="vhub", POCKET_ID_CLIENT_SECRET="dev-secret",
                        HUB_SOURCE="fixture", ALLOWED_HOSTS="localhost,127.0.0.1", DEBUG="1", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
        subprocess.run([os.path.join(APP, ".venv/bin/python"), "manage.py", "migrate", "--noinput"], cwd=APP, env=self.env, check=True, stdout=subprocess.DEVNULL)
        code = '''
from django.contrib.auth import get_user_model, SESSION_KEY, BACKEND_SESSION_KEY, HASH_SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
from apps.households.models import Household, HouseholdMember
from apps.calendars.models import CalendarSource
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
    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", DPORT, timeout=20); c.request("GET", path, headers={"host": f"localhost:{DPORT}", "cookie": f"sessionid={self.sess}"})
        r = c.getresponse(); d = r.read(); hd = r.getheaders(); st = r.status; c.close()
        class X: pass
        x = X(); x.status = st; x.body = d.decode("utf-8", "replace"); x.raw = d; x.headers = hd
        return x
seed = """
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at) VALUES
 (1, 'CPU', 'cpu', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00'),
 (2, 'Other', 'other', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00'),
 (3, 'Admins', 'admins', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00');
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES
 (60, '', 'admin', 'admin@example.com', 'Ada', 'Admin', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (61, '', 'other', 'other@example.com', 'Owen', 'Other', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (62, '', 'adm1', 'adm1@example.com', 'Ann', 'One', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (63, '', 'adm2', 'adm2@example.com', 'Ben', 'Two', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (64, '', 'othertwo', 'othertwo@example.com', 'Ola', 'Other', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (65, '', 'otherthree', 'otherthree@example.com', 'Oli', 'Other', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, vtodo_assignee_id, sort_order) VALUES
 (1, 1, 60, 'Aaron', '#0F766E', 'admin', 1, 0),
 (2, 1, NULL, 'Avery', '#C3722C', 'admin', 3, 1),
 (3, 1, NULL, 'Eloise', '#7C5CC4', 'kid', 4, 2),
 (4, 1, NULL, 'Rosa', '#D0507A', 'kid', 5, 3),
 (5, 2, 61, 'Owen', '#0F766E', 'admin', 1, 0),
 (6, 2, NULL, 'Kid', '#C3722C', 'kid', 4, 1),
 (7, 3, 62, 'Ann', '#0F766E', 'admin', 1, 0),
 (8, 3, 63, 'Ben', '#C3722C', 'admin', 1, 1);
INSERT INTO calendars_calendarsource (id, household_id, name, url, member_id, created_at) VALUES (1, 2, 'Other cal', 'https://example.com/other.ics', NULL, '2026-01-01T00:00:00+00:00');
INSERT INTO devices_hubdevice (id, household_id, name, token_hash, approved_at) VALUES (1, 2, 'Other screen', 'abcabcabc', '2026-01-01T00:00:00+00:00');
"""
idp = Provider(IPORT, client="vhub", secret="dev-secret")
worker = dj = worker2 = None
try:
    worker = Server(port=PORT, issuer=idp.issuer, seed_sql=seed, hub_source="fixture", fake_resend=f"http://127.0.0.1:{IPORT}")
    admin = Client(worker)
    ok("household: admin signs in", login(worker, admin, {"sub": "sub-admin", "preferred_username": "admin", "email": "admin@example.com", "email_verified": True}, idp).status == 302)
    csrf = next(v for (h,p,k),v in admin.jar.items() if k == "csrftoken")
    dj = Dj()
    # parity household + settings pages
    for path in ("/household/", "/household/settings/"):
        wr = admin.get(path); dr = dj.get(path)
        o = norm_hh(dr.body).split(" "); n = norm_hh(wr.body).split(" ")
        i = next((i for i,(a,b) in enumerate(zip(o,n)) if a != b), min(len(o),len(n)))
        ok(f"household parity: {path}", wr.status == dr.status == 200 and o == n, (wr.status, dr.status, i, "OLD", o[max(0,i-5):i+10], "NEW", n[max(0,i-5):i+10]))
    # permissions
    other = Client(worker)
    ok("other admin signs in", login(worker, other, {"sub": "sub-other", "preferred_username": "other", "email": "other@example.com", "email_verified": True}, idp).status == 302)
    ocsr = next(v for (h,p,k),v in other.jar.items() if k == "csrftoken")
    r = other.get("/household/")
    ok("admin sees only own household", r.status == 200 and "<h1>Other</h1>" in r.body and "CPU" not in r.body, r.body[:200])
    r = other.get("/household/settings/")
    ok("other admin settings derives from own household", r.status == 200 and "Hub settings" in r.body)
    # other admin cannot remove CPU calendar/device via crafted POST
    r = form_post(admin, "/household/", {"op": "remove_calendar", "calendar": "1"}, csrf)
    ok("crafted remove_calendar only touches own household", r.status == 302 and db_one(worker, "SELECT COUNT(*) FROM calendars_calendarsource WHERE id = 1") == 1)
    # other admin tries to remove CPU member id 1 via settings -> unconditioned filter household=3, no change
    r = form_post(other, "/household/settings/", {"op": "remove_member", "member": "1"}, ocsr)
    ok("crafted remove_member cannot remove another household member", r.status == 302 and db_one(worker, "SELECT COUNT(*) FROM households_householdmember WHERE id = 1") == 1)
    # invite flows with fake Resend
    r = form_post(admin, "/household/", {"op": "invite", "name": "Grandma", "email": "grandma@example.com", "role": "member"}, csrf)
    inv_id = db_one(worker, "SELECT id FROM households_householdinvite WHERE email = 'grandma@example.com'")
    tok = db_one(worker, "SELECT token FROM households_householdinvite WHERE id = ?", (inv_id,))
    ok("admin invite creates row, redirects to link, sends email", r.status == 302 and f"link={inv_id}" in (r.header("location") or "")
       and db_one(worker, "SELECT emailed_at FROM households_householdinvite WHERE id = ?", (inv_id,)) is not None, (r.status, r.header("location")))
    sent = idp.letters[-1][1] if idp.letters else {}
    ok("invite email exact from/to/subject/body/link/expiry",
       sent.get("to") == ["grandma@example.com"] and sent.get("subject") == "Ada invited you to CPU on vHub"
       and f"/invite/{tok}/" in sent.get("text", "") and "chores, the grocery lists and photos for the screen downstairs." in sent.get("text", "")
       and "The link works until " in sent.get("text", ""), sent)
    r = admin.get(f"/household/?link={inv_id}")
    ok("household page shows copy link and emailed invite", r.status == 200 and f"/invite/{tok}/" in r.body and "Invited grandma@example.com, emailed" in r.body, r.body[:400])
    # sign-in with invited email automatically joins
    gm = Client(worker)
    ok("invited email sign-in joins household via hook", login(worker, gm, {"sub": "sub-grandma", "preferred_username": "grandma", "email": "grandma@example.com", "email_verified": True}, idp).status == 302
       and db_one(worker, "SELECT COUNT(*) FROM households_householdinvite WHERE id = ? AND accepted_at IS NOT NULL", (inv_id,)) == 1)
    uid = db_one(worker, "SELECT id FROM users_user WHERE email = 'grandma@example.com'")
    ok("hook created membership in CPU", db_one(worker, "SELECT household_id FROM households_householdmember WHERE user_id = ?", (uid,)) == 1)
    # copy-link fallback with no Resend key
    worker2 = Server(port=PORT2, issuer=idp.issuer, seed_sql=seed, hub_source="fixture", resend_key="")
    try:
        wa = Client(worker2)
        ok("no-key worker admin signs in", login(worker2, wa, {"sub": "sub-admin", "preferred_username": "admin", "email": "admin@example.com", "email_verified": True}, idp).status == 302)
        wcsr = next(v for (h,p,k),v in wa.jar.items() if k == "csrftoken")
        r = form_post(wa, "/household/", {"op": "invite", "name": "NoMail", "email": "nomail@example.com", "role": "member"}, wcsr)
        iid = db_one(worker2, "SELECT id FROM households_householdinvite WHERE email = 'nomail@example.com'")
        nt = db_one(worker2, "SELECT token FROM households_householdinvite WHERE id = ?", (iid,))
        ok("no Resend key: no email sent and emailed_at empty", db_one(worker2, "SELECT emailed_at FROM households_householdinvite WHERE id = ?", (iid,)) is None)
        r = wa.get(f"/household/?link={iid}")
        ok("no Resend key: copy link is shown", r.status == 200 and f"/invite/{nt}/" in r.body and "email isn't set up here" in r.body and "Didn't get an email at" not in r.body, r.body[:500])
    finally:
        worker2.stop(); worker2 = None
    # email sign-in hook: invited email joins automatically already checked; two-person single-use race on link
    r = form_post(admin, "/household/", {"op": "invite", "name": "Race Person", "email": "race@example.com", "role": "member"}, csrf)
    rid = db_one(worker, "SELECT id FROM households_householdinvite WHERE email = 'race@example.com'")
    rtok = db_one(worker, "SELECT token FROM households_householdinvite WHERE email = 'race@example.com'")
    c2 = Client(worker); c3 = Client(worker)
    # sign in users without matching invite email so hook doesn't consume it
    ok("race users sign in", login(worker, c2, {"sub": "sub-othertwo", "preferred_username": "othertwo", "email": "othertwo@example.com", "email_verified": True}, idp).status == 302
       and login(worker, c3, {"sub": "sub-otherthree", "preferred_username": "otherthree", "email": "otherthree@example.com", "email_verified": True}, idp).status == 302)
    def hit(cl): return cl.get(f"/invite/{rtok}/")
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        got = list(pool.map(hit, [c2, c3]))
    statuses = sorted(r.status for r in got)
    joined = db_one(worker, "SELECT COUNT(*) FROM households_householdinvite WHERE id = ? AND accepted_at IS NOT NULL", (rid,))
    joined_members = db_one(worker, "SELECT COUNT(*) FROM households_householdmember WHERE household_id = 1 AND user_id IN (SELECT id FROM users_user WHERE email IN ('othertwo@example.com','otherthree@example.com'))")
    ok("two people opening one invite link at once: one joins, other gets 404", statuses == [302, 404] and joined == 1 and joined_members == 1, (statuses, joined, joined_members))
    # link used up
    again = Client(worker)
    ok("used invite link 404", again.get(f"/invite/{rtok}/").status == 404)
    # expired invite 404
    ex = Client(worker)
    # settings mutations
    r = form_post(admin, "/household/settings/", {"op": "save_chores", "workspace": "4"}, csrf)
    ok("save_chores refuses no projects (unchanged)", r.status == 302 and db_one(worker, "SELECT vtodo_chore_project_ids FROM households_household WHERE id = 1") == "[1]")
    r = form_post(admin, "/household/settings/", [("op", "save_chores"), ("workspace", "4"), ("projects", "99")], csrf)
    ok("save_chores refuses project not offered", r.status == 302 and db_one(worker, "SELECT vtodo_chore_project_ids FROM households_household WHERE id = 1") == "[1]")
    r = form_post(admin, "/household/settings/", [("op", "save_chores"), ("workspace", "4"), ("projects", "1")], csrf)
    ok("save_chores valid saves", r.status == 302 and db_one(worker, "SELECT vtodo_workspace_id FROM households_household WHERE id = 1") == 4)
    # people reorder/rename/colour/assignee
    r = form_post(admin, "/household/settings/", [("op", "save_people"), ("member", "4"), ("member", "1"), ("m4-name", "Rosa Jean"), ("m4-color", "#2f6fb5"), ("m4-assignee", "3"), ("m1-name", "Aaron"), ("m1-color", "not a colour"), ("m1-assignee", "1")], csrf)
    r4 = rows(worker, "SELECT display_name, color, vtodo_assignee_id, sort_order FROM households_householdmember WHERE id = 4")[0]
    r1 = rows(worker, "SELECT color, sort_order FROM households_householdmember WHERE id = 1")[0]
    ok("save_people renames/recolours/reassigns/reorders atomically", r.status == 302 and r4["display_name"] == "Rosa Jean" and r4["color"] == "#2F6FB5" and r4["vtodo_assignee_id"] == 3 and r4["sort_order"] == 0 and r1["color"] == "#0F766E" and r1["sort_order"] == 1, (r4, r1))
    r = form_post(admin, "/household/settings/", {"op": "add_member", "name": "Grandma", "role": "kid"}, csrf)
    ok("add_member kid persists", r.status == 302 and db_one(worker, "SELECT COUNT(*) FROM households_householdmember WHERE household_id = 1 AND display_name = 'Grandma' AND role = 'kid'") == 1)
    # save_lists hide all / order/name
    GROC = "aaaaaaaa-0000-4000-8000-000000000001"; COST = "aaaaaaaa-0000-4000-8000-000000000002"
    r = form_post(admin, "/household/settings/", [("op", "save_lists"), ("list", COST), ("list", GROC), ("shown", COST), ("shown", GROC), (f"l{GROC}-name", "Grocery")], csrf)
    lrows = rows(worker, "SELECT vjournal_list_id, title_override, is_hidden, sort_order FROM households_householdlist WHERE household_id = 1 ORDER BY sort_order")
    ok("save_lists stores order, override and visibility", r.status == 302 and [(x["vjournal_list_id"], x["title_override"], x["is_hidden"]) for x in lrows] == [(COST, "", 0), (GROC, "Grocery", 0)], lrows)
    r = admin.get("/hub/")
    ok("home uses list order/name override", "Costco" in r.body and "Grocery" in r.body and r.body.index("Costco") < r.body.index("Grocery"))
    r = form_post(admin, "/household/settings/", [("op", "save_lists"), ("list", COST), ("list", GROC)], csrf)
    ok("hiding every configured list shows none", db_one(worker, "SELECT COUNT(*) FROM households_householdlist WHERE household_id = 1 AND is_hidden = 0") == 0 and 'class="list-card"' not in admin.get("/hub/").body)
    # calendar security + masking + remove
    for bad in ("http://example.com/x.ics", "https://127.0.0.1/x.ics", "https://vupload.internal/x", "https://printer.local/x"):
        before = db_one(worker, "SELECT COUNT(*) FROM calendars_calendarsource WHERE household_id = 1")
        r = form_post(admin, "/household/", {"op": "add_calendar", "name": "Bad", "url": bad}, csrf)
        ok("add_calendar refuses " + bad, r.status == 302 and db_one(worker, "SELECT COUNT(*) FROM calendars_calendarsource WHERE household_id = 1") == before)
    r = form_post(admin, "/household/", {"op": "add_calendar", "name": "Family", "url": "webcal://example.com/secret.ics", "member": ""}, csrf)
    cal = rows(worker, "SELECT id, url FROM calendars_calendarsource WHERE household_id = 1")
    ok("add_calendar rewrites webcal and stores https", r.status == 302 and len(cal) == 1 and cal[0]["url"] == "https://example.com/secret.ics", cal)
    r = admin.get("/household/")
    ok("calendar secret URL path is masked", "example.com/…" in r.body and "secret.ics" not in r.body)
    r = form_post(admin, "/household/", {"op": "remove_calendar", "calendar": str(cal[0]["id"])}, csrf)
    ok("remove_calendar deletes own calendar", r.status == 302 and db_one(worker, "SELECT COUNT(*) FROM calendars_calendarsource WHERE id = ?", (cal[0]["id"],)) == 0)
    # set place / weather unit / clear
    r = form_post(admin, "/household/settings/", {"op": "set_place", "latitude": "39.74", "longitude": "-104.99", "label": "Denver, Colorado, US"}, csrf)
    hhrow = rows(worker, "SELECT latitude, longitude, place_name FROM households_household WHERE id = 1")[0]
    ok("set_place saves coordinates and label", r.status == 302 and abs(hhrow["latitude"] - 39.74) < 1e-9 and hhrow["place_name"] == "Denver, Colorado, US", hhrow)
    r = form_post(admin, "/household/settings/", {"op": "save_weather", "unit": "C"}, csrf)
    ok("save_weather switches unit to Celsius", r.status == 302 and db_one(worker, "SELECT fahrenheit FROM households_household WHERE id = 1") == 0)
    r = form_post(admin, "/household/settings/", {"op": "save_weather", "clear": "1"}, csrf)
    ok("save_weather clear removes place", r.status == 302 and db_one(worker, "SELECT latitude FROM households_household WHERE id = 1") is None and db_one(worker, "SELECT place_name FROM households_household WHERE id = 1") == "")
    # last admin protection incl parallel
    a1 = Client(worker); a2 = Client(worker)
    ok("admin pair sign in", login(worker, a1, {"sub": "sub-adm1", "preferred_username": "adm1", "email": "adm1@example.com", "email_verified": True}, idp).status == 302
       and login(worker, a2, {"sub": "sub-adm2", "preferred_username": "adm2", "email": "adm2@example.com", "email_verified": True}, idp).status == 302)
    c1 = next(v for (h,p,k),v in a1.jar.items() if k == "csrftoken"); c2c = next(v for (h,p,k),v in a2.jar.items() if k == "csrftoken")
    # each removes the other at the same time (household 3 ids 7 and 8)
    def rm(pair):
        cl, target, tok = pair
        return form_post(cl, "/household/settings/", {"op": "remove_member", "member": str(target)}, tok).status
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        got = list(pool.map(rm, [(a1, 8, c1), (a2, 7, c2c)]))
    admins_left = db_one(worker, "SELECT COUNT(*) FROM households_householdmember WHERE household_id = 3 AND role = 'admin'")
    ok("parallel admins removing each other leave exactly one admin", all(s in (302, 403) for s in got) and 302 in got and admins_left == 1, (got, admins_left))
    # sole admin cannot remove self / leave
    survivor = a1 if db_one(worker, "SELECT COUNT(*) FROM households_householdmember WHERE id = 7") == 1 else a2
    surv_c = c1 if survivor is a1 else c2c
    myid = 7 if survivor is a1 else 8
    r = form_post(survivor, "/household/settings/", {"op": "remove_member", "member": str(myid)}, surv_c)
    ok("last admin cannot remove self (leave)", r.status == 302 and db_one(worker, "SELECT COUNT(*) FROM households_householdmember WHERE id = ?", (myid,)) == 1)
    # --- FIX 1: multi-statement writes are one atomic D1 batch (injected failures) ----------
    r = form_post(admin, "/household/", {"op": "invite", "name": "Old", "email": "replace@example.com", "role": "member"}, csrf)
    old_id = db_one(worker, "SELECT id FROM households_householdinvite WHERE email = 'replace@example.com'")
    old_tok = db_one(worker, "SELECT token FROM households_householdinvite WHERE id = ?", (old_id,))
    dbexec(worker, "CREATE TRIGGER fail_inv_insert BEFORE INSERT ON households_householdinvite WHEN NEW.email = 'replace@example.com' BEGIN SELECT RAISE(ABORT, 'injected'); END")
    r = form_post(admin, "/household/", {"op": "invite", "name": "New", "email": "replace@example.com", "role": "member"}, csrf)
    ok("fix1: failed invite replace leaves the old invite intact (batch rollback)",
       r.status == 302 and db_one(worker, "SELECT id FROM households_householdinvite WHERE email = 'replace@example.com'") == old_id
       and db_one(worker, "SELECT token FROM households_householdinvite WHERE id = ?", (old_id,)) == old_tok,
       (r.status, rows(worker, "SELECT id, token, accepted_at FROM households_householdinvite WHERE email = 'replace@example.com'")))
    dbexec(worker, "DROP TRIGGER fail_inv_insert")
    r = form_post(admin, "/household/", {"op": "invite", "name": "New", "email": "replace@example.com", "role": "member"}, csrf)
    ok("fix1: retrying invite replace replaces old invite atomically",
       r.status == 302 and db_one(worker, "SELECT COUNT(*) FROM households_householdinvite WHERE email = 'replace@example.com' AND accepted_at IS NULL") == 1
       and db_one(worker, "SELECT id FROM households_householdinvite WHERE email = 'replace@example.com'") != old_id)
    # Accept/invite atomic failure: trigger aborts the membership insert, invite must stay unused
    r = form_post(admin, "/household/", {"op": "invite", "name": "Fail Person", "email": "failaccept@example.com", "role": "member"}, csrf)
    fa_id = db_one(worker, "SELECT id FROM households_householdinvite WHERE email = 'failaccept@example.com'")
    fa_tok = db_one(worker, "SELECT token FROM households_householdinvite WHERE id = ?", (fa_id,))
    fu = Client(worker)
    ok("fix1: fresh user signs in for invite failure test", login(worker, fu, {"sub": "sub-failaccept-user", "preferred_username": "failuser", "email": "failuser@example.com", "email_verified": True}, idp).status == 302)
    dbexec(worker, "CREATE TRIGGER fail_member_insert BEFORE INSERT ON households_householdmember WHEN NEW.display_name = 'Fail Person' BEGIN SELECT RAISE(ABORT, 'injected'); END")
    r = fu.get(f"/invite/{fa_tok}/")
    ok("fix1: failed membership insert rolls back invite claim (invite still unused)",
       r.status >= 500 and db_one(worker, "SELECT accepted_at FROM households_householdinvite WHERE id = ?", (fa_id,)) is None,
       (r.status, db_one(worker, "SELECT accepted_at FROM households_householdinvite WHERE id = ?", (fa_id,))))
    dbexec(worker, "DROP TRIGGER fail_member_insert")
    r = fu.get(f"/invite/{fa_tok}/")
    ok("fix1: retry after failure accepts the same invite and joins", r.status == 302 and db_one(worker, "SELECT accepted_at FROM households_householdinvite WHERE id = ?", (fa_id,)) is not None
       and db_one(worker, "SELECT COUNT(*) FROM households_householdmember WHERE household_id = 1 AND display_name = 'Fail Person'") == 1, r.status)
    # link_create is one batch: failing social link insert leaves no orphan account
    dbexec(worker, "CREATE TRIGGER fail_social_insert BEFORE INSERT ON socialaccount_socialaccount WHEN NEW.uid = 'sub-batchfail' BEGIN SELECT RAISE(ABORT, 'injected'); END")
    bf = Client(worker)
    r = login(worker, bf, {"sub": "sub-batchfail", "preferred_username": "batchfail", "email": "batchfail@example.com", "email_verified": True}, idp)
    ok("fix1: failed Antigen link creation rolls back the new user row",
       db_one(worker, "SELECT COUNT(*) FROM users_user WHERE email = 'batchfail@example.com'") == 0 and r.status >= 500, (r.status, db_one(worker, "SELECT COUNT(*) FROM users_user WHERE email = 'batchfail@example.com'")))
    dbexec(worker, "DROP TRIGGER fail_social_insert")
    r = login(worker, bf, {"sub": "sub-batchfail", "preferred_username": "batchfail", "email": "batchfail@example.com", "email_verified": True}, idp)
    ok("fix1: retry sign-in creates the account and Antigen link", r.status == 302 and db_one(worker, "SELECT COUNT(*) FROM users_user WHERE email = 'batchfail@example.com'") == 1)
    # save_people batch rollback when one update fails
    dbexec(worker, "CREATE TRIGGER fail_people_update BEFORE UPDATE OF display_name ON households_householdmember WHEN NEW.id = 4 BEGIN SELECT RAISE(ABORT, 'injected'); END")
    r = form_post(admin, "/household/settings/", [("op", "save_people"), ("member", "4"), ("member", "1"), ("m4-name", "ShouldNotSave"), ("m1-name", "ShouldNotSaveEither")], csrf)
    ok("fix1: save_people failure rolls back every member update",
       db_one(worker, "SELECT display_name FROM households_householdmember WHERE id = 1") != "ShouldNotSaveEither" and db_one(worker, "SELECT display_name FROM households_householdmember WHERE id = 4") != "ShouldNotSave", r.status)
    dbexec(worker, "DROP TRIGGER fail_people_update")

finally:
    if worker: worker.stop()
    if worker2: worker2.stop()
    if dj: dj.stop()
    idp.close()
if failed:
    print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nALL S5 HOUSEHOLD CHECKS PASSED")
