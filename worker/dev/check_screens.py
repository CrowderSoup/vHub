"""S11 D: screenshots of every page in both Django and Worker at phone, laptop and
kitchen-screen (1920x1080) sizes, fixed time and data, compared by pixels."""
import base64, datetime as dt, glob, hashlib, http.client, json, os, re, shutil, signal, sqlite3, subprocess, sys, tempfile, time, urllib.parse, uuid
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); APP = os.path.dirname(ROOT); CROWDER = os.path.dirname(APP)
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(CROWDER, "vSuite-blood", "common", "dev"))
from oidc import Provider
from local import Server, Client
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from PIL import Image, ImageChops
PYTHON = os.path.join(APP, ".venv/bin/python")
PORT = int(os.environ.get("VHUB_SHOTS_PORT", "8870"))
W_PORT = PORT
I_PORT = int(os.environ.get("VHUB_SHOTS_IDP_PORT", "8871"))
D_PORT = PORT
FIXED = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=5)).replace(microsecond=0)
FIXED_MS = int(FIXED.timestamp() * 1000)
WORK = "/tmp/opencode/vhub-shots"
failed = []
allowed_shots = []
def ok(name, cond, more=""):
    if cond: print("PASS", name)
    else: failed.append(name); print("FAIL", name, str(more)[:1200])

DEV_KEY = base64.b64decode("ZGV2ZWxvcG1lbnQtb25seS1rZXktMzItYnl0ZXMhISE=")
PAIR_CODE = "fixed-device-code-0123456789abcdefghijklmnop"

def sealed_pair_cookie():
    nonce = os.urandom(12)
    ct = AESGCM(DEV_KEY).encrypt(nonce, PAIR_CODE.encode(), b"vhub-pair")
    return base64.urlsafe_b64encode(nonce + ct).rstrip(b"=").decode()

DSEED = '''
from django.contrib.auth import get_user_model, SESSION_KEY, BACKEND_SESSION_KEY, HASH_SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
from apps.households.models import Household, HouseholdMember, HouseholdInvite
from apps.photos.models import SlideshowConfig
from apps.devices.models import HubDevice, PairingRequest, hash_secret
from apps.boards.models import Board, Stroke
import datetime as dt, hashlib, uuid
U=get_user_model()
admin=U.objects.create_user("admin", id=60, email="admin@example.com", password="x")
member=U.objects.create_user("member", id=61, email="member@example.com", password="x")
outsider=U.objects.create_user("outsider", id=62, email="outsider@example.com", password="x")
h=Household.objects.create(id=1, name="CPU", slug="cpu", timezone="America/Denver", vtodo_workspace_id=4, vtodo_chore_project_ids=[1])
for i,(name,role,col,assignee,user) in enumerate([("Aaron","admin","#0F766E",1,admin),("Avery","admin","#C3722C",3,None),("Eloise","kid","#7C5CC4",4,None),("Mia","member","#D0507A",2,member)]):
    HouseholdMember.objects.create(id=i+1, household=h, user=user, display_name=name, role=role, color=col, vtodo_assignee_id=assignee, sort_order=i)
HouseholdInvite.objects.create(id=1, household=h, member_id=None, display_name="Invitee", email="invitee@example.com", role="member", token="invite-token-1", invited_by=admin, created_at=dt.datetime(2026,1,1,tzinfo=dt.timezone.utc), expires_at=dt.datetime(2030,1,1,tzinfo=dt.timezone.utc))
SlideshowConfig.objects.create(household=h, idle_after_seconds=300, photo_interval_seconds=15, night_start=dt.time(0,0), night_end=dt.time(0,0))
dev=HubDevice.objects.create(id=1, household=h, name="Kitchen", token_hash=hashlib.sha256(b"screens-token").hexdigest(), approved_by=admin, approved_at=dt.datetime(2026,1,1,tzinfo=dt.timezone.utc))
b=Board.objects.create(id=1, household=h, title="Board", revision=1, updated_at=dt.datetime(2026,1,1,tzinfo=dt.timezone.utc), sort_order=0)
Stroke.objects.create(id=1, board=b, client_id=uuid.UUID("11111111-1111-4111-8111-111111111111"), points=[100,100,400,300], color="ink", width="pen", rev=1, created_at=dt.datetime(2026,1,1,tzinfo=dt.timezone.utc))
PairingRequest.objects.create(id=1, device_code_hash=hash_secret(PAIR_CODE), user_code="ABCD-EFGH", status="pending", expires_at=dt.datetime(2030,1,1,tzinfo=dt.timezone.utc))
for u in (admin,member,outsider):
    s=SessionStore(); s[SESSION_KEY]=str(u.pk); s[BACKEND_SESSION_KEY]="django.contrib.auth.backends.ModelBackend"; s[HASH_SESSION_KEY]=u.get_session_auth_hash(); s.save()
    print("SESSION_"+u.username+"="+s.session_key)
ps=SessionStore(); ps["pairing_device_code"]=PAIR_CODE; ps.save(); print("SESSION_pair="+ps.session_key)
'''.replace("PAIR_CODE", repr(PAIR_CODE))

def make_seeds():
    pair_hash = hashlib.sha256(PAIR_CODE.encode()).hexdigest()
    wseed = f"""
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
INSERT INTO devices_hubdevice (id, household_id, name, token_hash, approved_by_id, approved_at) VALUES (1, 1, 'Kitchen', '{hashlib.sha256(b'screens-token').hexdigest()}', 60, '2026-01-01T00:00:00+00:00');
INSERT INTO boards_board (id, household_id, title, revision, updated_at, sort_order) VALUES (1, 1, 'Board', 1, '2026-01-01T00:00:00+00:00', 0);
INSERT INTO boards_stroke (id, board_id, client_id, points, color, width, rev, created_at) VALUES (1, 1, '11111111-1111-4111-8111-111111111111', '[100,100,400,300]', 'ink', 'pen', 1, '2026-01-01T00:00:00+00:00');
INSERT INTO devices_pairingrequest (id, device_code_hash, user_code, status, pending_token, device_id, created_at, expires_at) VALUES (1, '{pair_hash}', 'ABCD-EFGH', 'pending', '', NULL, '2026-01-01T00:00:00+00:00', '2030-01-01T00:00:00+00:00');
"""
    return wseed

class DjangoShots:
    def __init__(self, launcher_path, seed_path):
        self.db = tempfile.mktemp(prefix="vhub-dj-shots-", suffix=".sqlite3", dir="/tmp/opencode")
        open(launcher_path, "w").write(f'''import os, sys, datetime as dt, types
sys.path.insert(0, {APP!r})
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.test_settings")
import django; django.setup()
FIXED = dt.datetime.fromisoformat({FIXED.isoformat()!r})
from django.utils import timezone
timezone.now = lambda: FIXED
import django.template.defaulttags as dtt
class _DT:
    @staticmethod
    def now(tz=None):
        return FIXED.astimezone(tz) if tz else FIXED.replace(tzinfo=None)
dtt.datetime = _DT
from django.core.management import execute_from_command_line
execute_from_command_line(["manage.py", "runserver", "localhost:{D_PORT}", "--noreload"])
''')
        sdir = os.path.dirname(launcher_path)
        open(os.path.join(sdir, "shots_settings.py"), "w").write("from config.test_settings import *\nALLOWED_HOSTS = ['localhost', '127.0.0.1', 'testserver']\n")
        self.env = os.environ.copy(); self.env.update(DJANGO_SETTINGS_MODULE="shots_settings", DATABASE_URL="sqlite:///" + self.db,
            POCKET_ID_URL=f"http://127.0.0.1:{I_PORT}", POCKET_ID_CLIENT_ID="vhub", POCKET_ID_CLIENT_SECRET="dev-secret",
            HUB_SOURCE="fixture", ALLOWED_HOSTS="localhost,127.0.0.1", DEBUG="1",
            PYTHONPATH=sdir + os.pathsep + APP + os.pathsep + os.environ.get("PYTHONPATH", ""))
        subprocess.run([PYTHON, "manage.py", "migrate", "--noinput"], cwd=APP, env=self.env, check=True, stdout=subprocess.DEVNULL)
        r = subprocess.run([PYTHON, "-c", "import django; django.setup();" + DSEED], cwd=APP, env=self.env, check=True, capture_output=True, text=True)
        self.sessions = dict(re.findall(r"SESSION_(\w+)=(\S+)", r.stdout))
        self.proc = subprocess.Popen([PYTHON, launcher_path], cwd=APP, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(200):
            try:
                c = http.client.HTTPConnection("127.0.0.1", D_PORT, timeout=2); c.request("GET", "/healthz", headers={"host": f"localhost:{D_PORT}"}); rr = c.getresponse(); rr.read(); c.close()
                if rr.status == 200: return
            except Exception: pass
            time.sleep(0.25)
        raise RuntimeError("django screenshots server didn't start")
    def stop(self):
        if self.proc.poll() is None:
            try: os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError: pass
            try: self.proc.wait(10)
            except subprocess.TimeoutExpired: os.killpg(self.proc.pid, signal.SIGKILL)
        for p in (self.db, self.db+"-wal", self.db+"-shm"):
            try: os.unlink(p)
            except OSError: pass

def login_worker(worker, client, person, idp):
    idp.person = dict(person)
    r = client.get("/accounts/oidc/pocketid/login/")
    tok = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r.body).group(1)
    r = client.post("/accounts/oidc/pocketid/login/", body="", headers={"content-type": "application/x-www-form-urlencoded", "origin": worker.main, "x-csrftoken": tok})
    loc = urllib.parse.urlsplit(r.header("location"))
    c = http.client.HTTPConnection("127.0.0.1", loc.port, timeout=10); c.request("GET", loc.path + "?" + loc.query); pr = c.getresponse(); pr.read(); cb = pr.getheader("location"); c.close()
    cbu = urllib.parse.urlsplit(cb)
    return client.go("GET", cbu.path + "?" + cbu.query)

def diff_bbox(a, b):
    if a.size != b.size: return ("size", a.size, b.size, None)
    d = ImageChops.difference(a.convert("RGB"), b.convert("RGB"))
    bbox = d.getbbox()
    if not bbox: return None
    pixels = sum(1 for px in (d.get_flattened_data() if hasattr(d, "get_flattened_data") else d.getdata()) if px != (0, 0, 0))
    return (pixels, bbox)

def main():
    shutil.rmtree(WORK, ignore_errors=True); os.makedirs(WORK)
    launcher = os.path.join(WORK, "dj_launcher.py")
    idp = Provider(I_PORT, client="vhub", secret="dev-secret"); worker = dj = None
    try:
        worker = Server(port=W_PORT, issuer=idp.issuer, seed_sql=make_seeds(), hub_source="fixture", fixed_now=str(int(FIXED.timestamp())))
        # Worker role sessions by OIDC
        wsessions = {}
        for uname in ("admin", "member", "outsider"):
            c = Client(worker)
            r = login_worker(worker, c, {"sub": f"sub-{uname}", "preferred_username": uname, "email": f"{uname}@example.com", "email_verified": True}, idp)
            if r.status != 302: raise RuntimeError(f"worker login {uname}: {r.status}")
            wsessions[uname] = next(v for (h,p,k),v in c.jar.items() if k == "sessionid")
        wcookie = {
            "signed-out": [],
            "admin": [{"name": "sessionid", "value": wsessions["admin"]}],
            "member": [{"name": "sessionid", "value": wsessions["member"]}],
            "outsider": [{"name": "sessionid", "value": wsessions["outsider"]}],
            "paired": [{"name": "vhub_device", "value": "screens-token"}],
            "pair": [{"name": "vhub_pair", "value": sealed_pair_cookie()}],
        }
        pages = [
            ("login", "/login/", "signed-out"),
            ("login-next", "/login/?next=/hub/", "signed-out"),
            ("hub-home-admin", "/hub/", "admin"),
            ("hub-home-paired", "/hub/", "paired"),
            ("hub-week", "/hub/week/", "admin"),
            ("hub-day-1", "/hub/day/1/", "admin"),
            ("hub-day-everyone", "/hub/day/everyone/", "admin"),
            ("hub-list", "/hub/lists/aaaaaaaa-0000-4000-8000-000000000001/", "admin"),
            ("hub-board", "/hub/board/", "admin"),
            ("hub-idle", "/hub/idle/", "admin"),
            ("photos", "/photos/", "admin"),
            ("household", "/household/", "admin"),
            ("household-settings", "/household/settings/", "admin"),
            ("invite", "/invite/invite-token-1/", "signed-out"),
            ("invite-gone", "/invite/no-such-token/", "signed-out"),
            ("pair", "/pair/", "pair"),
            ("activate", "/activate/?code=ABCD-EFGH", "admin"),
            ("no-household", "/hub/", "outsider"),
        ]
        viewports = [("phone", 390, 844), ("laptop", 1366, 768), ("kitchen", 1920, 1080)]
        base_url = f"http://127.0.0.1:{PORT}"
        def jobs_for(side, cookies_map):
            out = []
            for pname, path, role in pages:
                for vname, w, h in viewports:
                    out.append({"side": side, "page": pname, "viewport": vname, "base": base_url, "path": path, "width": w, "height": h, "cookies": cookies_map[role], "out": os.path.join(WORK, side, vname, pname + ".png")})
            return out
        cfg_new = os.path.join(WORK, "shots-new.json")
        open(cfg_new, "w").write(json.dumps({"fixed_ms": FIXED_MS, "jobs": jobs_for("new", wcookie)}))
        r = subprocess.run(["node", os.path.join(HERE, "shots.mjs"), cfg_new], capture_output=True, text=True, timeout=240)
        ok("D: Playwright captured all Worker page/viewport pairs", r.returncode == 0 and len(glob.glob(os.path.join(WORK, "new", "*", "*.png"))) == len(pages)*len(viewports), r.stderr[-1000:])
        worker.stop(); worker = None
        # Same port for Django so the origin (and therefore pair URLs/codes) matches exactly.
        dj = DjangoShots(launcher, os.path.join(WORK, "djseed.py"))
        dcookie = {
            "signed-out": [],
            "admin": [{"name": "sessionid", "value": dj.sessions["admin"]}],
            "member": [{"name": "sessionid", "value": dj.sessions["member"]}],
            "outsider": [{"name": "sessionid", "value": dj.sessions["outsider"]}],
            "paired": [{"name": "vhub_device", "value": "screens-token"}],
            "pair": [{"name": "sessionid", "value": dj.sessions["pair"]}],
        }
        cfg_old = os.path.join(WORK, "shots-old.json")
        open(cfg_old, "w").write(json.dumps({"fixed_ms": FIXED_MS, "jobs": jobs_for("old", dcookie)}))
        r = subprocess.run(["node", os.path.join(HERE, "shots.mjs"), cfg_old], capture_output=True, text=True, timeout=240)
        ok("D: Playwright captured all Django page/viewport pairs", r.returncode == 0 and len(glob.glob(os.path.join(WORK, "old", "*", "*.png"))) == len(pages)*len(viewports), r.stderr[-1000:])
        # Pixel comparison
        reasons = [
            ("login", "RULES.md: sign-in page says Antigen instead of Pocket ID"),
            ("login-next", "RULES.md: sign-in page says Antigen instead of Pocket ID"),
            ("invite", "RULES.md: sign-in button on invite page says Antigen instead of Pocket ID"),
            ("no-household", "RULES.md: copy says Antigen instead of Pocket ID"),
            ("photos", "port/QUESTIONS.md #4: Worker shows 20 MB per photo instead of Django's 30 MB (Images binding limit)"),
            ("pair", "QR pixels differ: Django renders with segno, Worker with qrcode.mjs; both encode the identical activate URL (verified with zbarimg) and layout is otherwise identical"),
        ]
        allowed_map = dict(reasons)
        compared = 0
        for pname, path, role in pages:
            for vname, w, h in viewports:
                op = os.path.join(WORK, "old", vname, pname + ".png")
                npth = os.path.join(WORK, "new", vname, pname + ".png")
                a = Image.open(op); b = Image.open(npth)
                d = diff_bbox(a, b)
                compared += 1
                if d is None:
                    continue
                why = allowed_map.get(pname)
                if why:
                    allowed_shots.append((pname, vname, d, why))
                else:
                    failed.append(f"screenshot {pname} {vname}")
                    print(f"FAIL screenshot {pname} {vname}: {d}")
        ok("D: every page screenshot compared at phone, laptop and kitchen sizes", compared == len(pages) * len(viewports), compared)
        # Decode the pair QR in both versions at every size and require the same URL.
        qr_ok = True; qr_more = []
        for vname, w, h in viewports:
            urls = []
            for side in ("old", "new"):
                pth = os.path.join(WORK, side, vname, "pair.png")
                z = subprocess.run(["zbarimg", "--raw", "-q", "--nodbus", pth], capture_output=True, text=True)
                urls.append(z.stdout.strip())
            if not (urls[0] == urls[1] == f"http://127.0.0.1:{PORT}/activate/?code=ABCD-EFGH"):
                qr_ok = False; qr_more.append((vname, urls))
        ok("D: pair QR encodes the same activate URL in both versions at every size", qr_ok, qr_more)
        print(f"\nScreenshot pixel differences allowed ({len(allowed_shots)}):")
        for pname, vname, d, why in allowed_shots:
            print(f"  {pname} {vname}: pixels={d[0] if isinstance(d[0], int) else d} reason={why}")
        if failed:
            raise SystemExit(1)
    finally:
        if dj: dj.stop()
        if worker: worker.stop()
        idp.close()

if __name__ == "__main__":
    main()
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}")
        sys.exit(1)
    print("\nALL S11 SCREENSHOT CHECKS PASSED")
