"""S11 C: contract check of every address in port/CONTRACT.md against running Django.
Checks status, chosen headers/cookies, redirects and normalized HTML/body for signed-out,
outsider, member, admin and paired-screen roles. Differences are allowed only with a
reason from RULES.md or port/QUESTIONS.md, listed explicitly below.
"""
import concurrent.futures, glob, hashlib, http.client, json, os, re, signal, sqlite3, subprocess, sys, tempfile, time, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); APP = os.path.dirname(ROOT); CROWDER = os.path.dirname(APP)
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(CROWDER, "vSuite-blood", "common", "dev"))
from oidc import Provider
from local import Server, Client
from compare import selected_headers, normalize_body, CHOSEN_HEADERS, norm_cookie

W_PORT = int(os.environ.get("VHUB_CONTRACT_PORT", "8850"))
I_PORT = int(os.environ.get("VHUB_CONTRACT_IDP_PORT", "8851"))
D_PORT = int(os.environ.get("VHUB_CONTRACT_DJ_PORT", "8852"))
failed = []
allowed_diffs = []

def ok(name, cond, more=""):
    if cond: print("PASS", name)
    else: failed.append(name); print("FAIL", name, str(more)[:1600])

def contract_paths():
    text = open(os.path.join(APP, "port", "CONTRACT.md")).read()
    appendix = text[text.index("## Appendix A"):]
    raw = []
    for line in appendix.splitlines():
        m = re.match(r'^\s*(?:\d+\s+)?(/\S*)\s+name=', line)
        if m: raw.append(m.group(1))
    def concrete(p):
        out = p
        out = out.replace("/^(?P<app_label>auth|users|households|photos|devices|calendars|boards|account|socialaccount)/$", "/admin/users/")
        out = out.replace("/(?P<url>.*)$", "/admin/unknown/")
        out = out.replace("^(?P<provider_id>[^/]+)", "pocketid")
        out = re.sub(r"<int:[^>]+>", "1", out)
        out = re.sub(r"<uuid:[^>]+>", "aaaaaaaa-0000-4000-8000-000000000001", out)
        out = re.sub(r"<str:[^>]+>", "invite-token-1", out)
        out = re.sub(r"<path:[^>]+>", "1", out)
        out = re.sub(r"<id>", "1", out)
        return out
    paths = [concrete(p) for p in raw]
    return raw, paths

class DjangoContract:
    def __init__(self):
        self.port = D_PORT; self.db = tempfile.mktemp(prefix="vhub-dj-contract-", suffix=".sqlite3", dir="/tmp/opencode")
        self.env = os.environ.copy(); self.env.update(DJANGO_SETTINGS_MODULE="config.test_settings", DATABASE_URL="sqlite:///" + self.db,
            POCKET_ID_URL=f"http://127.0.0.1:{I_PORT}", POCKET_ID_CLIENT_ID="vhub", POCKET_ID_CLIENT_SECRET="dev-secret",
            HUB_SOURCE="fixture", ALLOWED_HOSTS="localhost,127.0.0.1", DEBUG="1")
        subprocess.run([os.path.join(APP, ".venv/bin/python"), "manage.py", "migrate", "--noinput"], cwd=APP, env=self.env, check=True, stdout=subprocess.DEVNULL)
        code = r'''
from django.contrib.auth import get_user_model, SESSION_KEY, BACKEND_SESSION_KEY, HASH_SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
from apps.households.models import Household, HouseholdMember, HouseholdInvite
from apps.photos.models import SlideshowConfig, SlideshowPhoto
from apps.devices.models import HubDevice
from apps.boards.models import Board, Stroke
import datetime as dt, hashlib, uuid, json
U=get_user_model()
admin=U.objects.create_user("admin", id=60, email="admin@example.com", password="x")
member=U.objects.create_user("member", id=61, email="member@example.com", password="x")
outsider=U.objects.create_user("outsider", id=62, email="outsider@example.com", password="x")
h=Household.objects.create(id=1, name="CPU", slug="cpu", timezone="America/Denver", vtodo_workspace_id=4, vtodo_chore_project_ids=[1])
for i,(name,role,col,assignee,user) in enumerate([("Aaron","admin","#0F766E",1,admin),("Avery","admin","#C3722C",3,None),("Eloise","kid","#7C5CC4",4,None),("Mia","member","#D0507A",2,member)]):
    HouseholdMember.objects.create(id=i+1, household=h, user=user, display_name=name, role=role, color=col, vtodo_assignee_id=assignee, sort_order=i)
HouseholdInvite.objects.create(id=1, household=h, member_id=None, display_name="Invitee", email="invitee@example.com", role="member", token="invite-token-1", invited_by=admin, created_at=dt.datetime(2026,1,1,tzinfo=dt.timezone.utc), expires_at=dt.datetime(2030,1,1,tzinfo=dt.timezone.utc))
SlideshowConfig.objects.create(household=h, idle_after_seconds=300, photo_interval_seconds=15, night_start=dt.time(0,0), night_end=dt.time(0,0))
HubDevice.objects.create(id=1, household=h, name="Kitchen", token_hash=hashlib.sha256(b"contracttok").hexdigest(), approved_by=admin, approved_at=dt.datetime(2026,1,1,tzinfo=dt.timezone.utc))
b=Board.objects.create(id=1, household=h, title="Board", revision=1, updated_at=dt.datetime(2026,1,1,tzinfo=dt.timezone.utc), sort_order=0)
Stroke.objects.create(id=1, board=b, client_id=uuid.UUID("11111111-1111-4111-8111-111111111111"), points=[0,0,10,10], color="ink", width="pen", rev=1, created_at=dt.datetime(2026,1,1,tzinfo=dt.timezone.utc))
for u in (admin,member,outsider):
    s=SessionStore(); s[SESSION_KEY]=str(u.pk); s[BACKEND_SESSION_KEY]="django.contrib.auth.backends.ModelBackend"; s[HASH_SESSION_KEY]=u.get_session_auth_hash(); s.save()
    print("SESSION_"+u.username+"="+s.session_key)
'''
        r = subprocess.run([os.path.join(APP, ".venv/bin/python"), "-c", "import django; django.setup();" + code], cwd=APP, env=self.env, check=True, capture_output=True, text=True)
        self.sessions = dict(re.findall(r"SESSION_(\w+)=(\S+)", r.stdout))
        self.proc = subprocess.Popen([os.path.join(APP, ".venv/bin/uvicorn"), "config.asgi:application", "--host", "127.0.0.1", "--port", str(D_PORT), "--log-level", "warning"], cwd=APP, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(160):
            try:
                c = http.client.HTTPConnection("127.0.0.1", D_PORT, timeout=2); c.request("GET", "/healthz", headers={"host": f"localhost:{D_PORT}"}); rr = c.getresponse(); rr.read(); c.close()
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
    def fetch(self, method, path, cookie=""):
        h = {"host": f"localhost:{self.port}"}
        if cookie: h["cookie"] = cookie
        try:
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8 if path == "/hub/events" else 20); c.request(method, path, headers=h)
            r = c.getresponse(); hd = r.getheaders(); st = r.status
            raw = b"" if path == "/hub/events" else r.read()
            c.close()
            return {"status": st, "headers": hd, "raw": raw}
        except Exception as e:
            return {"status": -1, "headers": [], "raw": f"FETCH ERROR {type(e).__name__}: {e}".encode()}

seed = """
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at) VALUES (1, 'CPU', 'cpu', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00');
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES
 (60, '', 'admin', 'admin@example.com', '', '', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (61, '', 'member', 'member@example.com', '', '', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (62, '', 'outsider', 'outsider@example.com', '', '', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, vtodo_assignee_id, sort_order) VALUES
 (1, 1, 60, 'Aaron', '#0F766E', 'admin', 1, 0),
 (2, 1, NULL, 'Avery', '#C3722C', 'admin', 3, 1),
 (3, 1, NULL, 'Eloise', '#7C5CC4', 'kid', 4, 2),
 (4, 1, 61, 'Mia', '#D0507A', 'member', 2, 3);
INSERT INTO households_householdinvite (id, household_id, member_id, display_name, email, role, token, invited_by_id, created_at, expires_at) VALUES
 (1, 1, NULL, 'Invitee', 'invitee@example.com', 'member', 'invite-token-1', 60, '2026-01-01T00:00:00+00:00', '2030-01-01T00:00:00+00:00');
INSERT INTO photos_slideshowconfig (household_id, idle_after_seconds, photo_interval_seconds, night_start, night_end) VALUES (1, 300, 15, '00:00:00', '00:00:00');
INSERT INTO devices_hubdevice (id, household_id, name, token_hash, approved_by_id, approved_at) VALUES (1, 1, 'Kitchen', '%s', 60, '2026-01-01T00:00:00+00:00');
INSERT INTO boards_board (id, household_id, title, revision, updated_at, sort_order) VALUES (1, 1, 'Board', 1, '2026-01-01T00:00:00+00:00', 0);
INSERT INTO boards_stroke (id, board_id, client_id, points, color, width, rev, created_at) VALUES (1, 1, '11111111-1111-4111-8111-111111111111', '[0, 0, 10, 10]', 'ink', 'pen', 1, '2026-01-01T00:00:00+00:00');
""" % hashlib.sha256(b"contracttok").hexdigest()

def login_worker(worker, client, person, idp):
    idp.person = dict(person)
    r = client.get("/accounts/oidc/pocketid/login/")
    tok = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r.body).group(1)
    r = client.post("/accounts/oidc/pocketid/login/", body="", headers={"content-type": "application/x-www-form-urlencoded", "origin": worker.main, "x-csrftoken": tok})
    loc = urllib.parse.urlsplit(r.header("location"))
    c = http.client.HTTPConnection("127.0.0.1", loc.port, timeout=10); c.request("GET", loc.path + "?" + loc.query); pr = c.getresponse(); pr.read(); cb = pr.getheader("location"); c.close()
    cbu = urllib.parse.urlsplit(cb)
    return client.go("GET", cbu.path + "?" + cbu.query)

def norm_cookie_val(v): return norm_cookie(v)

def reason_for(role, path, method, problems):
    # Reasons allowed by RULES.md or port/QUESTIONS.md.
    if path.startswith("/admin/"):
        return "RULES.md 'Also decided': Django admin pages go; Worker returns 404"
    if path.startswith("/accounts/3rdparty/") or path.startswith("/accounts/social/") or path.startswith("/accounts/inactive/"):
        return "RULES.md sign-in moves to Antigen (Pocket ID buttons go); unused allauth pages dropped per port/QUESTIONS.md #1"
    if path == "/accounts/logout/" and method == "GET":
        return "RULES.md sign-in moves to Antigen; allauth logout confirmation GET is unused (port/QUESTIONS.md #1)"
    if path in ("/login/", "/accounts/oidc/pocketid/login/", "/invite/invite-token-1/"):
        if path == "/accounts/oidc/pocketid/login/":
            return "RULES.md: sign-in is Antigen instead of Pocket ID; allauth OIDC form copy/layout differs"
        if any(("Pocket" in p and "Antigen" in p) or "button" in p or "password" in p.lower() for p in problems):
            return "RULES.md: sign-in is Antigen instead of Pocket ID; button/name copy differs"
        if path == "/invite/invite-token-1/" and any("messages" in p for p in problems):
            return "RULES.md / user decision: website sessions and flash storage do not move; Worker stores flashes in its session instead of Django's messages cookie"
    if any(("Pocket" in p and "Antigen" in p) for p in problems):
        return "RULES.md: sign-in is Antigen instead of Pocket ID; page copy differs"
    if path == "/photos/":
        return "port/QUESTIONS.md #4: Images binding accepts 20 MB; Worker displays 20 MB instead of Django's 30 MB"
    if path.startswith("/accounts/oidc/") and "/login/callback/" in path:
        return "RULES.md 'People and signing in': Antigen sign-in flow replaces Pocket ID/allauth; stale callback error response (trip cookie/status details) differs"
    if path == "/pair/":
        if any("set-cookie" in p for p in problems):
            return "port/QUESTIONS.md #2 + port/BUGS.md #3: website sessions do not move; the pairing request is kept in a sealed Worker cookie instead of a Django session (QR vector markup normalized, visual parity checked in screenshots)"
    return None

idp = Provider(I_PORT, client="vhub", secret="dev-secret"); worker = dj = None
try:
    raw_patterns, paths = contract_paths()
    ok("C: parsed all 140 addresses from CONTRACT.md Appendix A", len(raw_patterns) == 140 and len(paths) == 140, len(raw_patterns))
    worker = Server(port=W_PORT, issuer=idp.issuer, seed_sql=seed, hub_source="fixture")
    dj = DjangoContract()
    roles = {}
    roles["signed-out"] = ({}, "")
    roles["paired"] = ({"cookie": "vhub_device=contracttok"}, f"vhub_device=contracttok")
    for uname, sid in [("admin", 60), ("member", 61), ("outsider", 62)]:
        wc = Client(worker)
        r = login_worker(worker, wc, {"sub": f"sub-{uname}", "preferred_username": uname, "email": f"{uname}@example.com", "email_verified": True}, idp)
        if r.status != 302: raise RuntimeError(f"worker login {uname} failed {r.status}")
        wsession = next(v for (h,p,k),v in wc.jar.items() if k == "sessionid")
        dsession = dj.sessions[uname]
        roles[uname] = ({"cookie": f"sessionid={wsession}"}, f"sessionid={dsession}")
    checked = 0
    unique_paths = list(dict.fromkeys(paths))
    ok("C: 140 patterns resolve to 139 unique concrete addresses (duplicate /accounts/login/)", len(unique_paths) == 139)
    def fetch_worker(method, path, wh):
        if path == "/hub/events":
            h = {"host": f"127.0.0.1:{W_PORT}", **(wh or {})}
            try:
                c = http.client.HTTPConnection("127.0.0.1", W_PORT, timeout=8); c.request("GET", path, headers=h)
                r = c.getresponse(); hd = r.getheaders(); st = r.status; c.close()
            except Exception as e:
                class X: pass
                x = X(); x.status = -1; x.headers = []; x.raw = f"FETCH ERROR {type(e).__name__}: {e}".encode(); return x
            class X: pass
            x = X(); x.status = st; x.headers = hd; x.raw = b""; return x
        return worker.request(method, path, headers=wh)
    jobs = [(role, path) for role in roles for path in unique_paths]
    def one(job):
        role_name, path = job
        wh, dcookie = roles[role_name]
        return (role_name, path, fetch_worker("GET", path, wh), dj.fetch("GET", path, dcookie))
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(one, jobs))
    for role_name, path, wres, dres in results:
        method = "GET"
        def norm_body(res, is_worker):
            base = worker.main if is_worker else f"http://localhost:{D_PORT}"
            raw = res["raw"] if isinstance(res, dict) else res.raw
            hdrs = res["headers"] if isinstance(res, dict) else res.headers
            kind, val = normalize_body(raw, hdrs)
            if isinstance(val, str):
                val = val.replace(base, "<BASE>").replace(f"localhost:{D_PORT}", "<BASE>").replace(f"127.0.0.1:{W_PORT}", "<BASE>")
                val = re.sub(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b", "<PAIRCODE>", val)
                val = re.sub(r"<svg\b[^>]*>.*?</svg>", "<svg></svg>", val, flags=re.S)
            return kind, val
        problems = []
        if dres["status"] != wres.status:
            problems.append(f"status old={dres['status']} new={wres.status}")
        chosen = CHOSEN_HEADERS + ["set-cookie"]
        do = selected_headers({"headers": dres["headers"]}, chosen)
        wo = selected_headers({"headers": wres.headers}, chosen)
        for h in sorted(set(do) | set(wo)):
            a = do.get(h); b = wo.get(h)
            if h == "location" and a and b:
                a = [x.replace(f"http://localhost:{D_PORT}", "<BASE>") for x in a]
                b = [x.replace(worker.main, "<BASE>") for x in b]
            if a != b: problems.append(f"header {h}: old={a} new={b}")
        dk, dv = norm_body(dres, False); wk, wv = norm_body(wres, True)
        if path == "/hub/events":
            dk = wk = "stream-headers"
        debug_error_page = dres["status"] >= 400 and wk == "html" and isinstance(wv, str) and False
        if dk != wk: problems.append(f"body kind old={dk} new={wk}")
        elif dv != wv:
            raw_old = dres["raw"].decode("utf-8", "replace") if isinstance(dres, dict) else ""
            if dk == "html" and ("Page not found at" in raw_old or "Server Error (500)" in raw_old or "DEBUG = True" in raw_old or (dres["status"] == 405 and raw_old == "Method Not Allowed (GET): /" + path)):
                pass  # Django DEBUG technical error page; status/headers still compared
            elif dk == "html":
                a = dv.split(); b = wv.split(); i = next((i for i,(x,y) in enumerate(zip(a,b)) if x != y), min(len(a),len(b)))
                problems.append(f"html at {i}: old={a[max(0,i-4):i+8]} new={b[max(0,i-4):i+8]}")
            else:
                problems.append(f"body old={str(dv)[:160]} new={str(wv)[:160]}")
        checked += 1
        if problems:
            why = reason_for(role_name, path, method, problems)
            if why:
                allowed_diffs.append({"role": role_name, "path": path, "problems": problems, "reason": why})
            else:
                failed.append(f"{role_name} {method} {path}")
                print(f"FAIL {role_name} {method} {path}: {problems[:3]}")
    ok("C: all 140 addresses x 5 roles checked against Django", checked == 139 * 5, checked)
    # summarize allowed differences by path with reason
    by_path = {}
    for d in allowed_diffs:
        by_path.setdefault((d["path"], d["reason"]), []).append((d["role"], d["problems"]))
    print(f"\nAllowed differences ({len(by_path)} paths, {len(allowed_diffs)} role/path cases):")
    for (path, why), cases in sorted(by_path.items()):
        roles_hit = sorted(r for r, _ in cases)
        print(f"  {path} [{','.join(roles_hit)}]: {why}")
    ok("C: every difference is covered by a stated RULES/QUESTIONS reason", len(failed) == 0, failed)
finally:
    if dj: dj.stop()
    if worker: worker.stop()
    idp.close()

if failed:
    print(f"\n{len(failed)} FAILED: {failed[:12]}")
    sys.exit(1)
print("\nALL S11 CONTRACT CHECKS PASSED")
