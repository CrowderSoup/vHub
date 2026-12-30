"""S9 idle screen checks: page parity with Django locally (photos/order/portrait/first src),
night window, recent board stroke, permissions and hooks attributes."""
import glob, http.client, json, os, re, signal, sqlite3, subprocess, sys, tempfile, time, urllib.parse, datetime as dt, zoneinfo
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); APP = os.path.dirname(ROOT); CROWDER = os.path.dirname(APP)
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(CROWDER, "vSuite-blood", "common", "dev"))
from oidc import Provider
from local import Server, Client
from compare import norm_html
PORT = int(os.environ.get("VHUB_IDLE_PORT", "8860")); IPORT = int(os.environ.get("VHUB_IDLE_IDP_PORT", "8861")); DPORT = int(os.environ.get("VHUB_IDLE_DJ_PORT", "8862"))
failed = []
def ok(name, cond, more=""):
    if cond: print("PASS", name)
    else: failed.append(name); print("FAIL", name, str(more)[:1500])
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
def norm_idle(html):
    t = norm_html(html)
    t = re.sub(r'<div class="idle-clock" data-clock=\?> [^<]+ </div>', '<div class="idle-clock" data-clock> <clock> </div>', t)
    t = re.sub(r'<div class="idle-date" data-date=\?> [^<]+ </div>', '<div class="idle-date" data-date> <date> </div>', t)
    return t
class Dj:
    def __init__(self):
        self.port = DPORT; self.db = tempfile.mktemp(prefix="vhub-djidle-", suffix=".sqlite3", dir="/tmp/opencode")
        self.env = os.environ.copy(); self.env.update(DJANGO_SETTINGS_MODULE="config.test_settings", DATABASE_URL="sqlite:///" + self.db, POCKET_ID_URL=f"http://127.0.0.1:{IPORT}", POCKET_ID_CLIENT_ID="vhub", POCKET_ID_CLIENT_SECRET="dev-secret", HUB_SOURCE="fixture", ALLOWED_HOSTS="localhost,127.0.0.1", DEBUG="1")
        subprocess.run([os.path.join(APP, ".venv/bin/python"), "manage.py", "migrate", "--noinput"], cwd=APP, env=self.env, check=True, stdout=subprocess.DEVNULL)
        code = '''
from django.contrib.auth import get_user_model, SESSION_KEY, BACKEND_SESSION_KEY, HASH_SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
from apps.households.models import Household, HouseholdMember
from apps.photos.models import SlideshowConfig, SlideshowPhoto
import datetime as dt
U=get_user_model(); u=U.objects.create_user("admin", email="admin@example.com", password="x")
h=Household.objects.create(name="CPU", slug="cpu", timezone="America/Denver", vtodo_workspace_id=4, vtodo_chore_project_ids=[1])
for i,(name,role,col,assignee,user) in enumerate([("Aaron","admin","#0F766E",1,u),("Avery","admin","#C3722C",3,None),("Eloise","kid","#7C5CC4",4,None),("Rosa","kid","#D0507A",5,None)]):
    HouseholdMember.objects.create(id=i+1, household=h, user=user, display_name=name, role=role, color=col, vtodo_assignee_id=assignee, sort_order=i)
SlideshowConfig.objects.create(household=h, idle_after_seconds=300, photo_interval_seconds=15, night_start=dt.time(0,0), night_end=dt.time(0,0))
for pk,w,ht,hid,ts in [(1,4000,3000,False,"2026-11-25T20:00:00+00:00"),(2,3000,4000,False,"2026-11-25T21:00:00+00:00"),(3,800,600,True,"2026-11-25T22:00:00+00:00")]:
    SlideshowPhoto.objects.create(id=pk, household=h, width=w, height=ht, size=10, is_hidden=hid, file_id=f"f{pk}")
    SlideshowPhoto.objects.filter(pk=pk).update(created_at=ts)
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
        r = c.getresponse(); d = r.read(); st = r.status; c.close()
        class X: pass
        x = X(); x.status = st; x.body = d.decode("utf-8", "replace"); x.raw = d; x.headers = r.getheaders(); return x
seed = """
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at) VALUES (1, 'CPU', 'cpu', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00');
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES (60, '', 'admin', 'admin@example.com', 'Ada', 'Admin', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, vtodo_assignee_id, sort_order) VALUES
 (1, 1, 60, 'Aaron', '#0F766E', 'admin', 1, 0), (2, 1, NULL, 'Avery', '#C3722C', 'admin', 3, 1),
 (3, 1, NULL, 'Eloise', '#7C5CC4', 'kid', 4, 2), (4, 1, NULL, 'Rosa', '#D0507A', 'kid', 5, 3);
INSERT INTO photos_slideshowconfig (household_id, idle_after_seconds, photo_interval_seconds, night_start, night_end) VALUES (1, 300, 15, '00:00:00', '00:00:00');
INSERT INTO photos_slideshowphoto (id, household_id, uploaded_by_id, file_id, width, height, size, is_hidden, created_at) VALUES
 (1, 1, 60, 'f1', 4000, 3000, 10, 0, '2026-11-25T20:00:00+00:00'),
 (2, 1, 60, 'f2', 3000, 4000, 10, 0, '2026-11-25T21:00:00+00:00'),
 (3, 1, 60, 'f3', 800, 600, 10, 1, '2026-11-25T22:00:00+00:00');
"""
idp = Provider(IPORT, client="vhub", secret="dev-secret"); worker = dj = None
try:
    worker = Server(port=PORT, issuer=idp.issuer, seed_sql=seed, hub_source="fixture")
    admin = Client(worker)
    ok("idle: admin signs in", login(worker, admin, {"sub": "sub-admin", "preferred_username": "admin", "email": "admin@example.com", "email_verified": True}, idp).status == 302)
    dj = Dj()
    wr = admin.get("/hub/idle/"); dr = dj.get("/hub/idle/")
    o = norm_idle(dr.body).split(" "); n = norm_idle(wr.body).split(" ")
    i = next((i for i,(a,b) in enumerate(zip(o,n)) if a != b), min(len(o),len(n)))
    ok("idle page matches Django HTML (photos, order, portrait, first src, next-up)", wr.status == dr.status == 200 and o == n,
       (wr.status, dr.status, i, "OLD", o[max(0,i-6):i+12], "NEW", n[max(0,i-6):i+12]))
    ok("idle page has exact hooks attributes", 'data-home="/hub/"' in wr.body and 'data-interval="15"' in wr.body and 'data-night="0"' in wr.body and 'data-tz="America/Denver"' in wr.body and '/static/hub/idle.js' in wr.body)
    # hidden photo omitted, order newest first and portrait class
    r = admin.get("/hub/idle/")
    ok("idle excludes hidden photo and puts newest first", "/photos/3.webp" not in r.body and "data-src=\"/photos/2.webp\"" in r.body and r.body.index("/photos/2.webp") < r.body.index("/photos/1.webp"))
    ok("portrait photo has portrait class and first has src", 'class="portrait is-on" src="/photos/2.webp"' in r.body and 'data-src="/photos/1.webp" alt="" decoding="async" class="portrait"' not in r.body, r.body[r.body.find("slides"):r.body.find("slides")+500])
    # night window: set around current local time
    local_now = dt.datetime.now(zoneinfo.ZoneInfo("America/Denver"))
    sec = local_now.hour*3600 + local_now.minute*60 + local_now.second
    start = (sec - 60) % 86400; end = (sec + 3600) % 86400
    c = sqlite3.connect([f for f in glob.glob(os.path.join(worker.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f][0])
    c.execute("UPDATE photos_slideshowconfig SET night_start = ?, night_end = ? WHERE household_id = 1", (f"{start//3600:02d}:{(start%3600)//60:02d}:{start%60:02d}", f"{end//3600:02d}:{(end%3600)//60:02d}:{end%60:02d}")); c.commit(); c.close()
    r = admin.get("/hub/idle/")
    ok("night window hides slides and sets is-night/data-night", 'data-night="1"' in r.body and 'class="idle is-night"' in r.body and 'data-slides' not in r.body and 'idle-next' not in r.body, r.body[:300])
    # recent board stroke adds first board slide
    c = sqlite3.connect([f for f in glob.glob(os.path.join(worker.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f][0])
    c.execute("UPDATE photos_slideshowconfig SET night_start='00:00:00', night_end='00:00:00' WHERE household_id = 1")
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    c.execute("INSERT INTO boards_board (household_id, title, revision, updated_at, sort_order) VALUES (1, 'Board', 1, ?, 0)", (now_iso,))
    c.execute("INSERT INTO boards_stroke (board_id, client_id, points, color, width, rev, created_at) VALUES (1, '11111111-1111-4111-8111-111111111111', '[0, 0, 10, 10]', 'ink', 'pen', 1, ?)", (now_iso,))
    c.commit(); c.close()
    r = admin.get("/hub/idle/")
    ok("recent board stroke appears as first board slide", 'class="board-slide is-on"' in r.body and 'board-svg' in r.body, r.body[r.body.find("slides"):r.body.find("slides")+500])
    # permissions
    anon = Client(worker); r = anon.get("/hub/idle/")
    ok("anonymous idle redirects to login", r.status == 302 and "/login/" in (r.header("location") or ""), r.status)
    r = worker.request("GET", "/hub/idle/", headers={"user-agent": "vHubShell/1"}); 
    ok("unpaired shell idle redirects to /pair/", r.status == 302 and r.header("location") == "/pair/", r.status)
finally:
    if worker: worker.stop()
    if dj: dj.stop()
    idp.close()
if failed:
    print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nALL S9 IDLE CHECKS PASSED")
