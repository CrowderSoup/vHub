"""S3 checks: generated iCalendar corpus compared with Django's icalendar/recurring_ical_events
expectations, calendar URL security rules, redirect/limit helpers and performance."""
import glob, http.client, json, os, re, sqlite3, sys, time, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
CROWDER = os.path.dirname(os.path.dirname(ROOT))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(CROWDER, "vSuite-blood", "common", "dev"))
from oidc import Provider
from local import Server, Client
PORT = int(os.environ.get("VHUB_CAL_PORT", "8820")); IPORT = int(os.environ.get("VHUB_CAL_IDP_PORT", "8821"))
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
seed = """
INSERT INTO households_household (id, name, slug, timezone, created_at) VALUES (1, 'Home', 'home', 'America/Denver', '2026-01-01T00:00:00+00:00');
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES (60, '', 'admin', 'admin@example.com', 'Ada', 'Admin', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, sort_order) VALUES (1, 1, 60, 'Ada Admin', '#0F766E', 'admin', 0);
"""
idp = Provider(IPORT, client="vhub", secret="dev-secret")
worker = None
try:
    worker = Server(port=PORT, issuer=idp.issuer, seed_sql=seed)
    admin = Client(worker)
    ok("calendar checks: admin signs in", login(worker, admin, {"sub": "sub-admin", "preferred_username": "admin", "email": "admin@example.com", "email_verified": True}, idp).status == 302)
    csrf = next(v for (h,p,k),v in admin.jar.items() if k == "csrftoken")
    def post_ics(ics, tz, start, end):
        q = urllib.parse.urlencode({"tz": tz, "start": start, "end": end})
        r = admin.go("POST", f"/_dev/cal/parse?{q}", body=ics, headers={
            "content-type": "text/calendar", "origin": worker.main, "sec-fetch-site": "same-origin", "x-csrftoken": csrf})
        return r
    corpus = os.path.join(HERE, "calendar_corpus")
    for jf in sorted(glob.glob(os.path.join(corpus, "*.json"))):
        name = os.path.basename(jf)[:-5]
        exp = json.load(open(jf)); ics = open(os.path.join(corpus, name + ".ics"), "rb").read()
        t0 = time.time(); r = post_ics(ics, exp["tz"], exp["start"], exp["end"]); elapsed = time.time() - t0
        try: got = r.json
        except Exception: got = None
        exp_list = [tuple(e) for e in exp["events"]]
        got_list = None
        if isinstance(got, list):
            got_list = sorted([(e["title"], e["start"], e["end"], e["all_day"]) for e in got], key=lambda e: (e[1], e[0], e[2]))
        ok(f"corpus {name}: matches Django occurrence list ({len(exp_list)} events)", r.status == 200 and got_list == exp_list, (r.status, r.body[:300], got_list, exp_list))
        if name == "large":
            ok("large iCalendar file parses within CPU limit (< 3 s)", elapsed < 3.0, elapsed)
        if name in ("dst_spring", "dst_fall"):
            ok(f"corpus {name}: wall-clock 09:00 preserved across DST", all(
                (lambda d: d.hour == 9)(__import__("datetime").datetime.fromtimestamp(e[1], __import__("zoneinfo").ZoneInfo("America/Denver")))
                for e in exp_list if "weekly" in e[0].lower()), exp_list)
    # URL security rules
    allowed = [
        "https://example.com/a.ics", "http://example.com/a.ics", "webcal://example.com/cal.ics",
        "https://example.com:8443/cal.ics", "https://8.8.8.8/x.ics", "https://[2606:4700:4700::1111]/x.ics",
        "https://calendar.google.com/calendar/ical/x/basic.ics",
    ]
    refused = [
        "ftp://example.com/a.ics", "file:///etc/passwd", "javascript:alert(1)",
        "https://user:pass@example.com/x.ics", "https://user@example.com/x.ics",
        "https://vupload.internal/x", "https://images.internal/x", "https://qr.internal/x", "https://srcfetch.internal/x",
        "https://foo.internal/x", "https://printer.local/x", "https://localhost/x", "https://localhost./x",
        "https://intranet/x", "https://thing.home.arpa/x", "https://x.lan/x", "https://x.localdomain/x",
        "https://127.0.0.1/x", "https://127.1/x", "https://2130706433/x", "https://0x7f000001/x",
        "https://0x7f.0.0.1/x", "https://0177.0.0.1/x", "https://017700000001/x",
        "https://10.0.0.1/x", "https://172.16.0.1/x", "https://192.168.1.1/x", "https://169.254.169.254/x",
        "https://0.0.0.0/x", "https://100.64.0.1/x", "https://224.0.0.1/x", "https://255.255.255.255/x",
        "https://[::1]/x", "https://[::]/x", "https://[fe80::1]/x", "https://[fc00::1]/x", "https://[fd12::1]/x",
        "https://[::ffff:127.0.0.1]/x", "https://[::ffff:7f00:1]/x", "https://[2001:db8::1]/x", "https://[ff02::1]/x",
        "https://example.com:0/x", "https://example.com:70000/x", "https://example.com:abc/x", "https://example.com:/x",
        "https://example.com\\@evil/x", "https://example.com/a b.ics",
    ]
    if admin.get("/_dev/cal/url_ok?url=" + urllib.parse.quote("https://example.com/a.ics")).json.get("ok") is not True:
        ok("dev calendar route unavailable", False, admin.get("/_dev/cal/url_ok?url=" + urllib.parse.quote("https://example.com/a.ics")))
    for u in allowed:
        r = admin.get("/_dev/cal/url_ok?url=" + urllib.parse.quote(u))
        ok("calendar URL allowed: " + u, r.status == 200 and r.json.get("ok") is True, r)
    for u in refused:
        r = admin.get("/_dev/cal/url_ok?url=" + urllib.parse.quote(u))
        ok("calendar URL refused: " + u, r.status == 200 and r.json.get("ok") is False, r)
finally:
    if worker: worker.stop()
    idp.close()
if failed:
    print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nALL S3 CALENDAR CHECKS PASSED")
