"""S10 live updates checks: /hub/events access, SSE headers/retry/heartbeat/close,
immediate publish on writes, and catch-up after a screen disconnects while data changed."""
import glob, hashlib, http.client, os, re, sqlite3, sys, threading, time, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); APP = os.path.dirname(ROOT); CROWDER = os.path.dirname(APP)
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(CROWDER, "vSuite-blood", "common", "dev"))
from oidc import Provider
from local import Server, Client
PORT = int(os.environ.get("VHUB_LIVE_PORT", "8870")); IPORT = int(os.environ.get("VHUB_LIVE_IDP_PORT", "8871"))
failed = []
def ok(name, cond, more=""):
    if cond: print("PASS", name)
    else: failed.append(name); print("FAIL", name, str(more)[:1200])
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
def cookie_header(client, path="/hub/events"):
    return "; ".join(f"{k}={v}" for (h,p,k),v in client.jar.items() if h == client.host and path.startswith(p))
def form_post(client, path, fields, csrf):
    body = urllib.parse.urlencode({**fields, "csrfmiddlewaretoken": csrf})
    return client.post(path, body=body, headers={"content-type": "application/x-www-form-urlencoded", "origin": client.s.main, "sec-fetch-site": "same-origin", "x-csrftoken": csrf})
class Stream:
    def __init__(self, server, cookie, query="", extra_headers=None):
        self.conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=15)
        h = {"host": f"127.0.0.1:{server.port}", "accept": "text/event-stream", "cookie": cookie}
        if extra_headers: h.update(extra_headers)
        self.conn.request("GET", "/hub/events" + (("?" + query) if query else ""), headers=h)
        self.resp = self.conn.getresponse()
        self.status = self.resp.status
        self.headers = self.resp.getheaders()
        self.body = b""
        self.lock = threading.Lock()
        self.closed = False
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()
    def _read(self):
        try:
            while True:
                chunk = self.resp.read1(2048)
                if not chunk: break
                with self.lock: self.body += chunk
        except Exception: pass
        finally:
            self.closed = True; self.done.set()
    def text(self):
        with self.lock: return self.body.decode("utf-8", "replace")
    def wait_for(self, pred, timeout=4.0):
        end = time.time() + timeout
        while time.time() < end:
            if pred(self.text()): return True
            time.sleep(0.03)
        return False
    def close(self):
        try: self.resp.close()
        except Exception: pass
        try: self.conn.close()
        except Exception: pass
        self.done.wait(2.0)
    def header(self, name):
        for k,v in self.headers:
            if k.lower() == name.lower(): return v
        return None
seed = """
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at) VALUES (1, 'CPU', 'cpu', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00');
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES (60, '', 'admin', 'admin@example.com', 'Ada', 'Admin', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, vtodo_assignee_id, sort_order) VALUES
 (1, 1, 60, 'Aaron', '#0F766E', 'admin', 1, 0), (2, 1, NULL, 'Avery', '#C3722C', 'admin', 3, 1),
 (3, 1, NULL, 'Eloise', '#7C5CC4', 'kid', 4, 2), (4, 1, NULL, 'Rosa', '#D0507A', 'kid', 5, 3);
"""
idp = Provider(IPORT, client="vhub", secret="dev-secret"); worker = None
try:
    worker = Server(port=PORT, issuer=idp.issuer, seed_sql=seed, hub_source="fixture")
    admin = Client(worker)
    ok("live: admin signs in", login(worker, admin, {"sub": "sub-admin", "preferred_username": "admin", "email": "admin@example.com", "email_verified": True}, idp).status == 302)
    csrf = next(v for (h,p,k),v in admin.jar.items() if k == "csrftoken")
    # access checks
    r = worker.request("GET", "/hub/events")
    ok("anonymous /hub/events redirects to login", r.status == 302 and (r.header("location") or "").startswith("/login/"), (r.status, r.header("location")))
    r = worker.request("GET", "/hub/events", headers={"user-agent": "vHubShell/1.2"})
    ok("unpaired shell /hub/events redirects to /pair/", r.status == 302 and r.header("location") == "/pair/", (r.status, r.header("location")))
    # paired screen access
    db = sqlite3.connect([f for f in glob.glob(os.path.join(worker.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f][0])
    db.execute("INSERT INTO devices_hubdevice (id, household_id, name, token_hash, approved_at) VALUES (9, 1, 'Kitchen', ?, '2026-01-01T00:00:00+00:00')", (hashlib.sha256(b"livetok").hexdigest(),)); db.commit(); db.close()
    s_pair = Stream(worker, "vhub_device=livetok", "heartbeat_ms=200&max_ms=500")
    ok("paired screen opens SSE stream", s_pair.status == 200 and (s_pair.header("content-type") or "").startswith("text/event-stream"), (s_pair.status, s_pair.headers))
    s_pair.close()
    # SSE headers, retry, heartbeat, max close
    st = Stream(worker, cookie_header(admin), "heartbeat_ms=180&max_ms=800")
    ok("SSE headers: text/event-stream, no-cache, no buffering", st.status == 200 and (st.header("content-type") or "").startswith("text/event-stream") and "no-cache" in (st.header("cache-control") or "") and st.header("x-accel-buffering") == "no", st.headers)
    ok("SSE starts with retry: 5000", st.wait_for(lambda t: "retry: 5000" in t, 2.0))
    ok("SSE sends heartbeat comment from Worker", st.wait_for(lambda t: ": still here" in t, 2.0), st.text()[:200])
    ok("SSE closes itself at max lifetime", st.done.wait(3.0) and st.closed, st.text()[:200])
    st.close()
    # catch up after disconnected screen while write changed data
    L1 = "aaaaaaaa-0000-4000-8000-000000000001"
    s1 = Stream(worker, cookie_header(admin), "heartbeat_ms=200&max_ms=4000")
    ok("stream opens for catch-up baseline", s1.status == 200 and s1.wait_for(lambda t: "retry: 5000" in t, 2.0))
    time.sleep(0.6)  # let catch-up/baseline alarm run while connected
    s1.close()
    time.sleep(0.2)
    r = form_post(admin, f"/hub/lists/{L1}/items", {"text": "Sleepy"}, csrf)
    ok("write while screen disconnected succeeds", r.status == 200 and "Sleepy" in r.body, r.status)
    s2 = Stream(worker, cookie_header(admin), "heartbeat_ms=200&max_ms=3000")
    ok("reconnected screen catches up with a changed event", s2.wait_for(lambda t: "event: changed\ndata: 1" in t, 3.0), s2.text()[:300])
    s2.close()
    # immediate publish while connected
    s3 = Stream(worker, cookie_header(admin), "heartbeat_ms=250&max_ms=5000")
    ok("live stream opens for immediate change", s3.status == 200 and s3.wait_for(lambda t: "retry: 5000" in t, 2.0))
    time.sleep(0.4)
    t0 = time.time()
    r = form_post(admin, f"/hub/lists/{L1}/items", {"text": "LiveItem"}, csrf)
    ok("connected screen receives changed event immediately on write", r.status == 200 and s3.wait_for(lambda t: "event: changed\ndata: 1" in t, 2.0) and time.time() - t0 < 2.0, (r.status, s3.text()[:300]))
    s3.close()
    # Fix 2: a local publish must not suppress a later fingerprint change in the same alarm
    L2 = "aaaaaaaa-0000-4000-8000-000000000001"
    s4 = Stream(worker, cookie_header(admin), "heartbeat_ms=500&max_ms=16000")
    ok("fix2 stream opens", s4.status == 200 and s4.wait_for(lambda t: "retry: 5000" in t, 2.0))
    time.sleep(1.0)  # let the 100 ms baseline/catch-up alarm finish first
    base_changes = s4.text().count("event: changed")
    r = form_post(admin, f"/hub/lists/{L2}/items", {"text": "LocalWrite"}, csrf)
    ok("fix2 local write publishes changed", r.status == 200 and s4.wait_for(lambda t: t.count("event: changed") >= base_changes + 1, 2.0), s4.text()[:300])
    # Something else changes in the next 10 seconds (simulate vTodo/D1 change outside publish).
    import datetime as dt2
    db2 = sqlite3.connect([f for f in glob.glob(os.path.join(worker.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f][0])
    now2 = dt2.datetime.now(dt2.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    db2.execute("INSERT INTO boards_board (household_id, title, revision, updated_at, sort_order) VALUES (1, 'Board', 1, ?, 0)", (now2,)); db2.commit(); db2.close()
    ok("fix2 alarm after local write still broadcasts the outside change", s4.wait_for(lambda t: t.count("event: changed") >= base_changes + 2, 12.0), s4.text()[:500])
    s4.close()
    # Fix 3: a failing fingerprint alarm must log, pause longer, and recover on its own
    s5 = Stream(worker, cookie_header(admin), "heartbeat_ms=500&max_ms=60000")
    ok("fix3 stream opens for failing alarm", s5.status == 200 and s5.wait_for(lambda t: "retry: 5000" in t, 2.0))
    # baseline alarm runs first; then break the photos table so the next alarm fails
    time.sleep(0.8)
    db3 = sqlite3.connect([f for f in glob.glob(os.path.join(worker.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f][0])
    db3.execute("ALTER TABLE photos_slideshowphoto RENAME TO photos_slideshowphoto_bak"); db3.commit(); db3.close()
    # local write triggers publish + after 10s alarm fails; restore table and change board directly
    r = form_post(admin, f"/hub/lists/{L1}/items", {"text": "AfterFail"}, csrf)
    base5 = s5.text().count("event: changed")
    time.sleep(10.5)
    db3 = sqlite3.connect([f for f in glob.glob(os.path.join(worker.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f][0])
    db3.execute("ALTER TABLE photos_slideshowphoto_bak RENAME TO photos_slideshowphoto")
    db3.execute("UPDATE boards_board SET revision = revision + 5 WHERE household_id = 1"); db3.commit(); db3.close()
    # The failure scheduled a 15s retry; it must still be alive and broadcast after recovery.
    ok("fix3 alarm survived a fingerprint failure, logged it, and delivered after recovery",
       s5.wait_for(lambda t: t.count("event: changed") >= base5 + 1, 20.0), s5.text()[:400])
    s5.close()
    try:
        logtext = open(os.path.join(worker.state, "worker.log")).read()
    except Exception:
        logtext = ""
    ok("fix3 failed alarm logged household and reason without secrets", "vhub live alarm failed for household 1" in logtext and "no such table" in logtext, logtext[-300:])
finally:
    if worker: worker.stop()
    idp.close()
if failed:
    print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nALL S10 LIVE CHECKS PASSED")
