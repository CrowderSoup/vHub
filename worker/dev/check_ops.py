"""S11 F checks: laptop commands replacing Django admin daily work."""
import glob, hashlib, http.client, json, os, re, sqlite3, subprocess, sys, tempfile, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); APP = os.path.dirname(ROOT); CROWDER = os.path.dirname(APP)
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(CROWDER, "vSuite-blood", "common", "dev"))
from oidc import Provider
from local import Server, Client
PORT = int(os.environ.get("VHUB_OPS_PORT", "8875")); IPORT = int(os.environ.get("VHUB_OPS_IDP_PORT", "8876"))
failed = []
def ok(name, cond, more=""):
    if cond: print("PASS", name)
    else: failed.append(name); print("FAIL", name, str(more)[:1200])
def rows(server, sql, params=()):
    f = [x for x in glob.glob(os.path.join(server.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in x][0]
    c = sqlite3.connect(f, timeout=20); c.row_factory = sqlite3.Row
    try: return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally: c.close()
def login(server, client, person, idp):
    idp.person = dict(person)
    r = client.get("/accounts/oidc/pocketid/login/")
    tok = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r.body).group(1)
    r = client.post("/accounts/oidc/pocketid/login/", body="", headers={"content-type": "application/x-www-form-urlencoded", "origin": server.main, "x-csrftoken": tok})
    if r.status != 302: return r
    loc = urllib.parse.urlsplit(r.header("location"))
    c = http.client.HTTPConnection("127.0.0.1", loc.port, timeout=10); c.request("GET", loc.path + "?" + loc.query); pr = c.getresponse(); pr.read(); cb = pr.getheader("location"); c.close()
    cbu = urllib.parse.urlsplit(cb)
    return client.go("GET", cbu.path + "?" + cbu.query)
pairhash = hashlib.sha256(b"opspairtoken").hexdigest()
idp = Provider(IPORT, client="vhub", secret="dev-secret")
seed = f"""
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at) VALUES (1, 'Home', 'home', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00');
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES
 (60, '', 'admin', 'admin@example.com', '', '', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (61, '', 'member', 'member@example.com', '', '', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (62, '', 'noemail', '', '', '', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO socialaccount_socialaccount (id, provider, uid, last_login, date_joined, extra_data, user_id) VALUES (1, '{idp.issuer}', 'sub-admin', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', '{{}}', 60);
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, sort_order) VALUES (1, 1, 60, 'Admin', '#0F766E', 'admin', 0);
INSERT INTO devices_hubdevice (id, household_id, name, token_hash, approved_at) VALUES (1, 1, 'Kitchen', '{pairhash}', '2026-01-01T00:00:00+00:00');
INSERT INTO households_householdinvite (id, household_id, display_name, email, role, token, invited_by_id, created_at, expires_at) VALUES (1, 1, 'Guest', 'guest@example.com', 'member', 'invite-token-ops', 60, '2026-01-01T00:00:00+00:00', '2030-01-01T00:00:00+00:00');
"""
worker = None
try:
    worker = Server(port=PORT, issuer=idp.issuer, seed_sql=seed, ops_key="opskey")
    kf = tempfile.mktemp(prefix="vhub-opskey-", dir="/tmp/opencode"); open(kf, "w").write("opskey\n")
    def cli(*args):
        r = subprocess.run([sys.executable, "ops/vhub-ops.py", "--url", worker.main, "--key-file", kf, *args], capture_output=True, text=True, timeout=30)
        try: j = json.loads(r.stdout) if r.stdout.strip() else {}
        except Exception: j = {"_raw": r.stdout}
        return r, j
    r, j = cli("list-users")
    ok("F: list-users shows accounts and links", r.returncode == 0 and any(u.get("uid") == "sub-admin" and u.get("id") == 60 for u in j.get("users", [])), j)
    r, j = cli("list-households")
    ok("F: list-households shows counts", r.returncode == 0 and j.get("households", [{}])[0].get("members") == 1 and j["households"][0].get("devices") == 1 and j["households"][0].get("open_invites") == 1, j)
    r, j = cli("list-members", "1")
    ok("F: list-members shows member", r.returncode == 0 and j.get("members", [{}])[0].get("display_name") == "Admin", j)
    r, j = cli("list-devices", "1")
    ok("F: list-devices shows device", r.returncode == 0 and j.get("devices", [{}])[0].get("name") == "Kitchen", j)
    r, j = cli("list-invites", "1")
    ok("F: list-invites shows open invite without token", r.returncode == 0 and j.get("invites", [{}])[0].get("email") == "guest@example.com" and "token" not in j["invites"][0], j)
    # link no-email account by hand, then sign-in with that sub works (no email required)
    r, j = cli("link-account", "62", "sub-noemail")
    ok("F: link-account links an account with no email", r.returncode == 0 and j.get("ok") is True and rows(worker, "SELECT provider, uid FROM socialaccount_socialaccount WHERE user_id = 62") == [{"provider": idp.issuer, "uid": "sub-noemail"}], j)
    c = Client(worker)
    r = login(worker, c, {"sub": "sub-noemail", "preferred_username": "noemail", "email": "", "email_verified": False}, idp)
    ok("F: hand-linked no-email account signs in with Antigen sub", r.status == 302, r.status)
    r, j = cli("link-account", "60", "sub-other")
    ok("F: link-account refuses a second link for an already linked account", r.returncode != 0 and r.returncode == 1, (r.returncode, j))
    r, j = cli("link-account", "999", "sub-x")
    ok("F: link-account refuses unknown user", r.returncode != 0 and "no such user" in str(j), j)
    r, j = cli("revoke-device", "1")
    ok("F: revoke-device unpairs screen", r.returncode == 0 and rows(worker, "SELECT revoked_at FROM devices_hubdevice WHERE id = 1")[0]["revoked_at"] is not None, j)
    paired = Client(worker); paired.jar[(paired.host, "/", "vhub_device")] = "opspairtoken"
    r = paired.get("/hub/")
    ok("F: revoked screen loses access", r.status == 302 and "/login/" in (r.header("location") or ""), (r.status, r.header("location")))
    r, j = cli("revoke-invite", "1")
    ok("F: revoke-invite removes open invite", r.returncode == 0 and rows(worker, "SELECT COUNT(*) AS n FROM households_householdinvite")[0]["n"] == 0, j)
    r, j = cli("unlink-account", "62")
    ok("F: unlink-account removes the hand link", r.returncode == 0 and rows(worker, "SELECT COUNT(*) AS n FROM socialaccount_socialaccount WHERE user_id = 62")[0]["n"] == 0, j)
    # no key / wrong key -> 404
    req = worker.request("POST", "/_ops/action", body=json.dumps({"op": "list-users"}), headers={"x-ops-key": "wrong", "content-type": "application/json"})
    ok("F: ops route answers 404 without the right key", req.status == 404, req.status)
    worker.stop(); worker = None
    worker = Server(port=PORT, issuer=idp.issuer, seed_sql=seed)
    req = worker.request("POST", "/_ops/action", body=json.dumps({"op": "list-users"}), headers={"x-ops-key": "", "content-type": "application/json"})
    ok("F: ops route 404 when OPS_KEY is empty", req.status == 404, req.status)
    # Cloudflare answers 403 (error 1010) to programs that call themselves Python, seen in the trial of 2026-12-27.
    import http.server, threading
    names = []
    class Edge(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self): names.append(self.headers.get("user-agent") or ""); self.send_response(403); self.send_header("content-length", "0"); self.end_headers()
        do_GET = do_POST
    edge = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Edge); threading.Thread(target=edge.serve_forever, daemon=True).start()
    for tool in (["ops/vhub-ops.py", "--url", "URL", "list-users"], ["move/close.py", "--url", "URL"], ["move/reset.py", "--url", "URL", "--run", "x"]):
        subprocess.run([sys.executable, *(x.replace("URL", f"http://127.0.0.1:{edge.server_port}") for x in tool)], cwd=ROOT, env={**os.environ, "VHUB_OPS_KEY": "k", "LOADER_TOKEN": "t"}, capture_output=True, timeout=30)
    edge.shutdown()
    ok("every tool says its own name", len(names) >= 3 and all(n.startswith("vhub-") for n in names), names)
finally:
    if worker: worker.stop()
    idp.close()
if failed:
    print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nALL S11 OPS CHECKS PASSED")
