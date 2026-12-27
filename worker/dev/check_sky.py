"""S4 checks: weather route with fake Open-Meteo, caching, units/timezone, failure mode, and
comparison with the Django app on made-up households. Daylight vectors are Blood tests
(app/sky_tests.blood, run by this script too)."""
import json, os, re, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from check_support import Server, DjangoServer, DjangoClient, Client, FakeUpstream, compare, sha256_hex, wait_memory, R

failed = []
def ok(name, cond, more=""):
    if cond: print(f"PASS {name}")
    else:
        failed.append(name); print(f"FAIL {name}: {str(more)[:1200]}")

# Blood daylight/weather/cache unit tests first (fast, no server).
import subprocess
TOKEN = "B" * 43
TOKEN2 = "C" * 43
SEED = f"""
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES
 (1, '', 'aaron', 'aaron@example.com', 'Aaron', '', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (2, '', 'rosa', 'rosa@example.com', 'Rosa', '', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at, fahrenheit, latitude, longitude, place_name) VALUES
 (1, 'CPU', 'cpu', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00', 1, 39.74, -104.99, 'Denver, Colorado, US'),
 (2, 'Tokyo', 'tokyo', 'Asia/Tokyo', NULL, '[]', '2026-01-01T00:00:00+00:00', 0, 35.676, 139.65, 'Tokyo');
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, vtodo_assignee_id, sort_order) VALUES
 (1, 1, 1, 'Aaron', '#0F766E', 'admin', 1, 0),
 (2, 2, 2, 'Rosa', '#0F766E', 'admin', NULL, 0);
INSERT INTO django_session (session_key, session_data, expire_date) VALUES
 ('{sha256_hex(TOKEN)}', '{{"user_id":1}}', '2099-01-01T00:00:00+00:00'),
 ('{sha256_hex(TOKEN2)}', '{{"user_id":2}}', '2099-01-01T00:00:00+00:00');
"""

def django_seed(dj):
    out = dj.shell("""
from apps.users.models import User
from apps.households.models import Household, HouseholdMember
from django.contrib.sessions.backends.db import SessionStore
u1 = User.objects.create(id=1, username='aaron', email='aaron@example.com', first_name='Aaron')
u2 = User.objects.create(id=2, username='rosa', email='rosa@example.com', first_name='Rosa')
h1 = Household.objects.create(id=1, name='CPU', slug='cpu', timezone='America/Denver', vtodo_workspace_id=4, vtodo_chore_project_ids=[1], fahrenheit=True, latitude=39.74, longitude=-104.99, place_name='Denver, Colorado, US')
h2 = Household.objects.create(id=2, name='Tokyo', slug='tokyo', timezone='Asia/Tokyo', fahrenheit=False, latitude=35.676, longitude=139.65, place_name='Tokyo')
HouseholdMember.objects.create(id=1, household=h1, user=u1, display_name='Aaron', role='admin', vtodo_assignee_id=1)
HouseholdMember.objects.create(id=2, household=h2, user=u2, display_name='Rosa', role='admin')
for u in (u1, u2):
    s = SessionStore()
    s['_auth_user_id'] = str(u.pk)
    s['_auth_user_backend'] = 'django.contrib.auth.backends.ModelBackend'
    s['_auth_user_hash'] = u.get_session_auth_hash()
    s.save()
    print("SESSION:" + s.session_key)
""")
    keys = [x.split("SESSION:", 1)[1].strip() for x in out.splitlines() if "SESSION:" in x]
    return keys[0], keys[1]

def headers(cookie): return {"cookie": cookie}

pok = subprocess.run(["blood", "test", "app", "-k", "weather"], cwd=os.path.dirname(HERE), capture_output=True, text=True)
ok("Blood weather/daylight tests pass", pok.returncode == 0, pok.stdout + pok.stderr)
pd = subprocess.run(["blood", "test", "app", "-k", "daylight"], cwd=os.path.dirname(HERE), capture_output=True, text=True)
ok("Blood daylight vectors pass", pd.returncode == 0, pd.stdout + pd.stderr)

wait_memory()
fake = FakeUpstream(8795)
worker = dj = None
try:
    worker = Server(port=8790, fake_port=8795, seed_sql=SEED)
    dj = DjangoServer(8870, 8795)
    dk1, dk2 = django_seed(dj)
    wc_f = Client(worker); wc_f.jar[("127.0.0.1:8790", "/", "sessionid")] = TOKEN
    wc_c = Client(worker); wc_c.jar[("127.0.0.1:8790", "/", "sessionid")] = TOKEN2
    dc_f = DjangoClient(dj); dc_f.jar[("localhost:8870", "/", "sessionid")] = dk1
    dc_c = DjangoClient(dj); dc_c.jar[("localhost:8870", "/", "sessionid")] = dk2

    # anonymous access vs Django
    cases = [{"name": "weather anonymous", "path": "/hub/weather"}]
    diffs = compare(dj.base, worker.main, cases)
    ok("anonymous /hub/weather same as Django (302 login)", not diffs or all("location" in p for _, ps in diffs for p in ps), diffs)

    # first authenticated call: both fetch Open-Meteo once and render the same HTML
    fake.requests.clear()
    rw = wc_f.get("/hub/weather")
    rd = dc_f.get("/hub/weather")
    ok("weather Fahrenheit status/HTML matches Django", rw.status == 200 and rd.status == 200 and rw.body.strip() == rd.body.strip(), (rw.status, rd.status, rw.body, rd.body))
    ok("weather Fahrenheit shows rounded 70 / H 76 L 55 Clear", "70°" in rw.body and "H 76° L 55°" in rw.body and "Clear" in rw.body, rw.body)
    reqs = list(fake.requests)
    ok("weather request sent household latitude/longitude (3 decimals), timezone and unit",
       any(p == "/v1/forecast" and q.get("latitude") == "39.74" and q.get("longitude") == "-104.99" and q.get("timezone") == "America/Denver" and q.get("temperature_unit") == "fahrenheit" and q.get("forecast_days") == "1" for p, q in reqs), reqs)
    # second call: cache (no new upstream request for either Worker or Django)
    fake.requests.clear()
    rw2 = wc_f.get("/hub/weather"); rd2 = dc_f.get("/hub/weather")
    ok("weather cache: second call same body", rw2.body == rw.body and rd2.body == rd.body, (rw2.body,))
    ok("weather cache: no new upstream call", len(fake.requests) == 0, fake.requests)

    # Celsius household, Asia/Tokyo timezone
    fake.requests.clear()
    rwc = wc_c.get("/hub/weather"); rdc = dc_c.get("/hub/weather")
    diffs = compare(dj.base, worker.main, [{"name": "weather Celsius", "path": "/hub/weather", "old_headers": headers(dc_c.cookie_header()), "new_headers": headers(wc_c.cookie_header())}])
    ok("weather Celsius HTML matches Django", not diffs, diffs)
    ok("weather Celsius uses celsius and household timezone", any(p == "/v1/forecast" and q.get("temperature_unit") == "celsius" and q.get("timezone") == "Asia/Tokyo" and q.get("latitude") == "35.676" and q.get("longitude") == "139.65" for p, q in fake.requests), fake.requests)

    # partial exact HTML shape without weather setup (no place)
    # (fresh server below tests failure/no-cache; also compare HTML with no weather)
    worker.stop(); worker = None
    dj.stop(); dj = None
finally:
    if worker: worker.stop()
    if dj: dj.stop()

# failure with no cached value: empty div, 200, one upstream try cached for 5 minutes
fake.mode = "down"
worker = dj = None
try:
    worker = Server(port=8790, fake_port=8795, seed_sql=SEED)
    dj = DjangoServer(8870, 8795)
    dk1, _ = django_seed(dj)
    wc_f = Client(worker); wc_f.jar[("127.0.0.1:8790", "/", "sessionid")] = TOKEN
    dc_f = DjangoClient(dj); dc_f.jar[("localhost:8870", "/", "sessionid")] = dk1
    fake.requests.clear()
    fake.requests.clear()
    diffs = compare(dj.base, worker.main, [{"name": "weather down", "path": "/hub/weather", "old_headers": headers(dc_f.cookie_header()), "new_headers": headers(wc_f.cookie_header())}])
    rw = wc_f.get("/hub/weather")
    ok("weather down: empty partial 200 same as Django", not diffs and rw.status == 200 and "wx-icon" not in rw.body, (diffs, rw.status, rw.body))
    n = len(fake.requests)
    rw2 = wc_f.get("/hub/weather")
    ok("weather down: failure cached (no second upstream call)", rw2.status == 200 and len(fake.requests) == n and "wx-icon" not in rw2.body, (n, len(fake.requests)))
finally:
    if worker: worker.stop()
    if dj: dj.stop()
    fake.close()

if failed:
    print(f"\n{len(failed)} FAILED: {failed}")
    sys.exit(1)
print("\nALL S4 CHECKS PASSED")
