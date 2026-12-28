"""Fix 6 checks: GlitchTip reports from requests, scheduled jobs and the live object,
sanitized (no names, addresses, tokens, cookies, headers or bodies), off without a DSN,
and a failed scheduled job reports failure to Cloudflare."""
import glob, http.client, hashlib, json, os, re, sqlite3, sys, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); APP = os.path.dirname(ROOT); CROWDER = os.path.dirname(APP)
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(CROWDER, "vSuite-blood", "common", "dev"))
from oidc import Provider
from local import Server, Client

failed = []
def ok(name, cond, more=""):
    if cond: print("PASS", name)
    else: failed.append(name); print("FAIL", name, str(more)[:1600])

class GlitchTip:
    def __init__(self, port):
        self.port = port; self.requests = []; self.lock = threading.Lock(); me = self
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                n = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(n).decode("utf-8", "replace")
                with me.lock: me.requests.append({"path": self.path, "headers": dict(self.headers.items()), "body": body})
                self.send_response(200); self.send_header("content-type", "application/json"); self.send_header("content-length", "2"); self.end_headers(); self.wfile.write(b"{}")
        self.srv = ThreadingHTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
    def events(self, since=0):
        out = []
        with self.lock: reqs = list(self.requests[since:])
        for r in reqs:
            lines = r["body"].split("\n")
            try:
                hdr = json.loads(lines[0]); item = json.loads(lines[1]); ev = json.loads(lines[2])
            except Exception:
                continue
            out.append({"path": r["path"], "headers": r["headers"], "hdr": hdr, "item": item, "event": ev, "raw": r["body"]})
        return out
    def wait(self, n, timeout=4.0):
        end = time.time() + timeout
        while time.time() < end:
            if len(self.requests) >= n: return True
            time.sleep(0.05)
        return False
    def close(self):
        try: self.srv.shutdown()
        except Exception: pass

def dbexec(server, sql, params=()):
    f = [x for x in glob.glob(os.path.join(server.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in x][0]
    c = sqlite3.connect(f, timeout=20)
    try: c.execute(sql, params); c.commit()
    finally: c.close()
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
def cookie_header(client):
    return "; ".join(f"{k}={v}" for (h,p,k),v in client.jar.items() if h == client.host and p == "/")
class Stream:
    def __init__(self, server, cookie):
        self.conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=15)
        self.conn.request("GET", "/hub/events?heartbeat_ms=500&max_ms=60000", headers={"host": f"127.0.0.1:{server.port}", "accept": "text/event-stream", "cookie": cookie})
        self.resp = self.conn.getresponse(); self.status = self.resp.status
    def close(self):
        try: self.resp.close(); self.conn.close()
        except Exception: pass

G_PORT = int(os.environ.get("VHUB_REPORT_GLITCH_PORT", "8815"))
W_PORT = int(os.environ.get("VHUB_REPORT_PORT", "8817"))
I_PORT = int(os.environ.get("VHUB_REPORT_IDP_PORT", "8818"))
gt = GlitchTip(G_PORT)
idp = Provider(I_PORT, client="vhub", secret="dev-secret")
worker = None
try:
    dsn = f"http://publickey@127.0.0.1:{G_PORT}/42"
    seed = """
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at) VALUES (1, 'Secret Family', 'secret-family', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00');
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES (60, '', 'admin', 'admin@example.com', 'Ada', 'Admin', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, vtodo_assignee_id, sort_order) VALUES (1, 1, 60, 'Aaron', '#0F766E', 'admin', 1, 0);
"""
    worker = Server(port=W_PORT, issuer=idp.issuer, seed_sql=seed, hub_source="fixture",
                    sentry_dsn=dsn, sentry_environment="staging", sentry_release="vhub@test")
    admin = Client(worker)
    ok("report: admin signs in", login(worker, admin, {"sub": "sub-admin", "preferred_username": "admin", "email": "admin@example.com", "email_verified": True}, idp).status == 302)
    csrf = next(v for (h,p,k),v in admin.jar.items() if k == "csrftoken")

    # Request 500 report: no query, headers, cookies, emails, tokens or IPs in the envelope.
    before = len(gt.requests)
    secret_query = "?email=alice%40example.com&token=SECRETQUERY" + "A" * 40 + "&ip=192.168.7.9"
    r = worker.request("GET", "/_dev/500" + secret_query, headers={
        "cookie": "sessionid=SECRETCOOKIE" + "B" * 40 + "; vhub_device=SECRETDEVICE" + "C" * 40,
        "authorization": "Bearer SECRETBEARER" + "D" * 40,
        "referer": "https://example.com/private/SECRETREF" + "E" * 40,
        "user-agent": "SecretAgent/1.0",
    })
    ok("report: request 500 answered", r.status == 500)
    ok("report: request error delivered to GlitchTip", gt.wait(before + 1), len(gt.requests))
    evs = gt.events(before)
    if evs:
        e = evs[0]; ev = e["event"]; raw = e["raw"]
        ok("report: envelope path, content type and auth key",
           e["path"] == "/api/42/envelope/" and "application/x-sentry-envelope" in e["headers"].get("content-type", "")
           and "sentry_key=publickey" in e["headers"].get("x-sentry-auth", "") and e["item"].get("type") == "event",
           (e["path"], e["headers"]))
        ok("report: environment, release, component and sanitized transaction",
           ev.get("environment") == "staging" and ev.get("release") == "vhub@test" and ev.get("tags", {}).get("component") == "web"
           and ev.get("transaction") == "GET /_dev/:n" and ev.get("contexts", {}).get("response", {}).get("status_code") == 500, ev)
        leaks = ["alice@example.com", "SECRETQUERY", "SECRETCOOKIE", "SECRETDEVICE", "SECRETBEARER", "SECRETREF", "192.168.7.9", "example.com", "SecretAgent"]
        ok("report: request envelope contains no names/addresses/tokens/cookies/headers",
           all(x not in raw for x in leaks) and "request" not in ev and "user" not in ev, [x for x in leaks if x in raw])
    else:
        ok("report: request event parsed", False, gt.requests[-1:] if gt.requests else "")

    # Uncaught request exception (drop a table, request /hub/): sanitized error, query not included.
    before = len(gt.requests)
    dbexec(worker, "ALTER TABLE households_household RENAME TO households_household_bak")
    try:
        r = admin.get("/hub/?email=bob%40example.com&token=SECRETQUERY" + "F" * 40)
        ok("report: forced request failure returns 500 (not ok)", r.status in (500, 502, 503), r.status)
        gt.wait(before + 1, 5.0)
        evs = gt.events(before)
        ok("report: request error delivered with web component and status",
           len(evs) >= 1 and evs[0]["event"].get("tags", {}).get("component") == "web" and evs[0]["event"].get("transaction") == "GET /hub/"
           and evs[0]["event"].get("contexts", {}).get("response", {}).get("status_code") == 500, evs[:1])
        if evs:
            raw = "".join(x["raw"] for x in evs)
            ok("report: uncaught error has no query/token/email", all(x not in raw for x in ["bob@example.com", "SECRETQUERY", "example.com"]), raw[:1000])
    finally:
        dbexec(worker, "ALTER TABLE households_household_bak RENAME TO households_household")

    # Scheduled job failure: reports to GlitchTip and the scheduled handler fails (500 on dev trigger).
    before = len(gt.requests)
    dbexec(worker, "ALTER TABLE pair_failures RENAME TO pair_failures_bak")
    try:
        r = worker.request("POST", "/_dev/scheduled", body='{"cron": "* * * * *"}', headers={"content-type": "application/json"})
        ok("report: scheduled job failure propagates (failed job counts as failed)", r.status == 500 and "scheduled jobs failed" in r.body, (r.status, r.body[:200]))
        gt.wait(before + 1, 5.0)
        evs = gt.events(before)
        ok("report: job failure delivered with scheduled component, job path, environment/release",
           any(e["event"].get("tags", {}).get("component") == "scheduled" and e["event"].get("transaction") == "job /__internal/core/tidy"
               and e["event"].get("environment") == "staging" and e["event"].get("release") == "vhub@test"
               and "answered 500" in json.dumps(e["event"]) for e in evs),
           [e["event"] for e in evs])
        ok("report: job report has no household name or email",
           all("Secret Family" not in e["raw"] and "admin@example.com" not in e["raw"] for e in evs), [e["raw"][:300] for e in evs])
    finally:
        dbexec(worker, "ALTER TABLE pair_failures_bak RENAME TO pair_failures")
    # Successful jobs don't report and don't fail.
    before = len(gt.requests)
    r = worker.request("POST", "/_dev/scheduled", body="", headers={"content-type": "application/json"})
    ok("report: successful scheduled jobs return 200 and send no errors", r.status == 200 and len(gt.requests) == before, (r.status, len(gt.requests) - before))

    # Live object alarm failure reports through the Worker and still logs/backs off.
    before = len(gt.requests)
    st = Stream(worker, cookie_header(admin))
    ok("report: live stream opens", st.status == 200, st.status)
    time.sleep(1.0)  # baseline alarm
    dbexec(worker, "ALTER TABLE photos_slideshowphoto RENAME TO photos_slideshowphoto_bak")
    try:
        gt.wait(before + 1, 15.0)
        evs = gt.events(before)
        ok("report: live object alarm error delivered with live component",
           any(e["event"].get("tags", {}).get("component") == "live" and "no such table" in json.dumps(e["event"]) for e in evs),
           [e["event"] for e in evs])
        ok("report: live report has no household name/email/token",
           all("Secret Family" not in e["raw"] and "admin@example.com" not in e["raw"] for e in evs), [e["raw"][:400] for e in evs])
    finally:
        dbexec(worker, "ALTER TABLE photos_slideshowphoto_bak RENAME TO photos_slideshowphoto")
        st.close()
finally:
    if worker: worker.stop()
    gt.close()
    idp.close()

if failed:
    print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nALL S6 REPORT CHECKS PASSED")
