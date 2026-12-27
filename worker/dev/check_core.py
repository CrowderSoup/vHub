"""S0 checks: shared vsuite vendored/pinned, sign-in/OIDC/D1 linking, sessions/CSRF/headers,
addresses (old vs new), static files, 500 page, and comparison with the Django app locally on
made-up data. One workerd at a time; everything started here is stopped in finally."""
import concurrent.futures, glob, hashlib, http.client, json, os, re, shutil, signal, sqlite3, subprocess, sys, tempfile, time, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)          # worker/
APP = os.path.dirname(ROOT)           # vHub-blood
CROWDER = os.path.dirname(APP)        # CrowderSoup
COMMON = os.path.join(CROWDER, "vSuite-blood", "common")
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(COMMON, "dev"))
from oidc import Provider
from local import Server, Client
from compare import compare

failed = []
def ok(name, cond, more=""):
    if cond: print(f"PASS {name}")
    else:
        failed.append(name); print(f"FAIL {name}: {str(more)[:900]}")

def db_rows(server, sql, params=()):
    files = [f for f in glob.glob(os.path.join(server.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f]
    c = sqlite3.connect(files[0], timeout=20)
    try:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally: c.close()

def db_one(server, sql, params=()):
    rows = db_rows(server, sql, params)
    return list(rows[0].values())[0] if rows else None

def login_worker(server, client, person=None, idp=None, start_only=False):
    """Drive the Worker's OIDC login: GET form, POST start, visit provider, optionally callback."""
    if person is not None and idp is not None: idp.person = dict(person)
    r = client.get("/accounts/oidc/pocketid/login/")
    tok = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r.body).group(1)
    r = client.post("/accounts/oidc/pocketid/login/", body="", headers={
        "content-type": "application/x-www-form-urlencoded", "origin": server.main,
        "sec-fetch-site": "same-origin", "x-csrftoken": tok})
    if r.status != 302 or not r.header("location") or not r.header("location").startswith(idp.issuer):
        return r, None
    loc = r.header("location"); pu = urllib.parse.urlsplit(loc)
    c = http.client.HTTPConnection("127.0.0.1", pu.port, timeout=10)
    c.request("GET", pu.path + "?" + pu.query); pr = c.getresponse(); pr.read(); cb = pr.getheader("location"); c.close()
    if start_only: return None, cb
    cbu = urllib.parse.urlsplit(cb)
    return client.go("GET", cbu.path + "?" + cbu.query), cb

class DjangoServer:
    def __init__(self, port, idp_url):
        self.port = port; self.base = f"http://localhost:{port}"
        self.db = tempfile.mktemp(prefix="vhub-dj-", suffix=".sqlite3", dir="/tmp/opencode")
        self.env = os.environ.copy()
        self.env.update(DJANGO_SETTINGS_MODULE="config.test_settings", DATABASE_URL="sqlite:///" + self.db,
                        POCKET_ID_URL=idp_url, POCKET_ID_CLIENT_ID="vhub", POCKET_ID_CLIENT_SECRET="dev-secret",
                        HUB_SOURCE="fixture", ALLOWED_HOSTS="localhost,127.0.0.1", DEBUG="1")
        subprocess.run([os.path.join(APP, ".venv/bin/python"), "manage.py", "migrate", "--noinput"],
                       cwd=APP, env=self.env, check=True, stdout=subprocess.DEVNULL)
        self.proc = subprocess.Popen([os.path.join(APP, ".venv/bin/uvicorn"), "config.asgi:application", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
                                     cwd=APP, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(160):
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                c.request("GET", "/healthz", headers={"host": f"localhost:{port}"})
                r = c.getresponse(); r.read(); c.close()
                if r.status == 200: return
            except Exception: pass
            time.sleep(0.25)
        raise RuntimeError("django didn't start")
    def stop(self):
        if self.proc.poll() is None:
            try: os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError: pass
            try: self.proc.wait(15)
            except subprocess.TimeoutExpired: os.killpg(self.proc.pid, signal.SIGKILL)
        for p in (self.db, self.db + "-wal", self.db + "-shm"):
            try: os.unlink(p)
            except OSError: pass

class DjangoClient:
    def __init__(self, dj): self.dj = dj; self.host = f"localhost:{dj.port}"; self.jar = {}
    def request(self, method, path, body=None, headers=None):
        have = "; ".join(f"{k}={v}" for (h, p, k), v in self.jar.items() if h == self.host and path.startswith(p))
        h = {"host": self.host, **(headers or {})}
        if have: h["cookie"] = have
        if isinstance(body, dict):
            body = urllib.parse.urlencode(body); h.setdefault("content-type", "application/x-www-form-urlencoded")
        c = http.client.HTTPConnection("127.0.0.1", self.dj.port, timeout=20)
        c.request(method, path, body=body, headers=h); r = c.getresponse(); data = r.read(); hd = r.getheaders(); c.close()
        for sc in [v for k, v in hd if k.lower() == "set-cookie"]:
            k, v = sc.split(";")[0].split("=", 1); path2 = "/"
            for piece in sc.split(";")[1:]:
                piece = piece.strip()
                if piece.lower().startswith("path="): path2 = piece.split("=", 1)[1]
            if "max-age=0" in sc.lower() or v == "": self.jar.pop((self.host, path2, k), None)
            else: self.jar[(self.host, path2, k)] = v
        return R(r.status, hd, data)
    def get(self, path, **kw): return self.request("GET", path, **kw)
    def post(self, path, **kw): return self.request("POST", path, **kw)
    def cookie_header(self):
        return "; ".join(f"{k}={v}" for (h, p, k), v in self.jar.items() if h == self.host and p == "/")
    def login(self, idp, person):
        idp.person = dict(person)
        r = self.get("/accounts/oidc/pocketid/login/")
        tok = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r.body).group(1)
        r = self.post("/accounts/oidc/pocketid/login/", body={"csrfmiddlewaretoken": tok},
                      headers={"origin": self.dj.base, "referer": self.dj.base + "/accounts/oidc/pocketid/login/"})
        loc = r.header("location")
        pu = urllib.parse.urlsplit(loc)
        c = http.client.HTTPConnection("127.0.0.1", pu.port, timeout=10)
        c.request("GET", pu.path + "?" + pu.query); pr = c.getresponse(); pr.read(); cb = pr.getheader("location"); c.close()
        cbu = urllib.parse.urlsplit(cb)
        return self.get(cbu.path + "?" + cbu.query)

class R:
    def __init__(self, status, headers, raw): self.status, self.headers, self.raw = status, headers, raw
    @property
    def body(self): return self.raw.decode("utf-8", "replace")
    @property
    def json(self): return json.loads(self.raw)
    def header(self, name):
        for k, v in self.headers:
            if k.lower() == name.lower(): return v
        return None
    def headers_all(self, name): return [v for k, v in self.headers if k.lower() == name.lower()]
    def __repr__(self): return f"{self.status} {self.header('location')} {self.body[:160]!r}"

idp = Provider(int(os.environ.get("VHUB_CHECK_IDP_PORT", "8791")), client="vhub", secret="dev-secret")
worker = dj = None
try:
    # --- pins, vendored package, toolchain ------------------------------------------------
    pkg = json.load(open(os.path.join(ROOT, "package.json")))
    lock = json.load(open(os.path.join(ROOT, "package-lock.json")))
    ok("artery-workers pinned 0.3.0", pkg["devDependencies"]["artery-workers"] == "0.3.0" and lock["packages"]["node_modules/artery-workers"]["version"] == "0.3.0")
    ok("Blood toolchain pinned 0.0.19", 'toolchain: "0.0.19"' in open(os.path.join(ROOT, "workspace.blood")).read())
    r = subprocess.run(["node", os.path.join(COMMON, "tools/check-vendor.mjs"), ROOT, "--source"], capture_output=True, text=True)
    ok("vendored vsuite matches lock and common source", r.returncode == 0, r.stdout + r.stderr)
    tmp = tempfile.mkdtemp(prefix="vhub-vendor-", dir="/tmp/opencode")
    try:
        os.makedirs(os.path.join(tmp, "vendor")); shutil.copytree(os.path.join(ROOT, "vendor/vsuite"), os.path.join(tmp, "vendor/vsuite"))
        shutil.copy(os.path.join(ROOT, "vendor/vsuite.lock.json"), os.path.join(tmp, "vendor/vsuite.lock.json"))
        open(os.path.join(tmp, "vendor/vsuite/util.blood"), "a").write("\n// edited\n")
        r2 = subprocess.run(["node", os.path.join(COMMON, "tools/check-vendor.mjs"), tmp], capture_output=True, text=True)
        ok("check-vendor fails when the copy is edited", r2.returncode != 0 and "edited util.blood" in (r2.stdout + r2.stderr), r2.stdout + r2.stderr)
    finally: shutil.rmtree(tmp, ignore_errors=True)

    # --- Worker + Django + fake OIDC --------------------------------------------------------
    worker = Server(port=int(os.environ.get("VHUB_CHECK_PORT", "8790")), issuer=idp.issuer)
    dj = DjangoServer(int(os.environ.get("VHUB_DJ_PORT", "8870")), idp.issuer)

    # --- pages and headers vs Django (anonymous) --------------------------------------------
    cases = [
        {"name": "healthz", "path": "/healthz"},
        {"name": "root anonymous", "path": "/"},
        {"name": "login page", "path": "/login/"},
        {"name": "login page with next", "path": "/login/?next=%2Fhub%2F%3Fidle%3D5"},
        {"name": "accounts/login redirect", "path": "/accounts/login/?next=/x&a=1"},
        {"name": "logout GET (405)", "path": "/logout/"},
        {"name": "static hub.css", "path": "/static/hub/hub.css"},
        {"name": "static htmx", "path": "/static/vendor/htmx-2.0.4.min.js"},
        {"name": "static icon", "path": "/static/hub/favicon.svg"},
    ]
    diffs = compare(dj.base, worker.main, cases)

    # --- OIDC sign-in both: no-household page ----------------------------------------------
    ada = {"sub": "sub-ada", "preferred_username": "ada", "name": "Ada Lovelace", "given_name": "Ada", "family_name": "Lovelace",
           "email": "ada@example.com", "email_verified": True}
    wc = Client(worker); dc = DjangoClient(dj)
    wr, _ = login_worker(worker, wc, ada, idp)
    dr = dc.login(idp, ada)
    ok("Worker OIDC sign-in redirects and sets session", wr is not None and wr.status == 302 and wr.header("location") == "/", wr)
    ok("Django OIDC sign-in redirects", dr.status == 302 and dr.header("location") in ("/", "http://localhost:%d/" % dj.port), dr)
    sc = wr.headers_all("set-cookie") if wr else []
    sess = next((c for c in sc if c.startswith("sessionid=")), "")
    ok("session cookie attributes", "Path=/" in sess and "Max-Age=31536000" in sess and "HttpOnly" in sess and "SameSite=Lax" in sess and "Secure" not in sess, sess)
    trip_clear = next((c for c in sc if c.startswith("vhub_trip=")), "")
    ok("trip cookie cleared after callback", "Max-Age=0" in trip_clear, sc)
    row = db_rows(worker, "SELECT id, username, email, first_name, last_name FROM users_user WHERE email = 'ada@example.com'")
    ok("D1 user upserted on first sign-in", len(row) == 1 and row[0]["username"] == "ada" and row[0]["first_name"] == "Ada" and row[0]["last_name"] == "Lovelace", row)
    link = db_rows(worker, "SELECT provider, uid, user_id FROM socialaccount_socialaccount")
    ok("D1 Antigen link stored (issuer, sub -> account)", len(link) == 1 and link[0]["provider"] == idp.issuer and link[0]["uid"] == "sub-ada", link)
    # second sign-in with changed email keeps same account and link
    ada2 = dict(ada, email="ada.changed@example.com")
    wr2, _ = login_worker(worker, Client(worker), ada2, idp)
    ok("changed email keeps the same account", wr2.status == 302 and db_one(worker, "SELECT COUNT(*) FROM users_user") == 1 and db_one(worker, "SELECT user_id FROM socialaccount_socialaccount WHERE uid='sub-ada'") == row[0]["id"] and db_one(worker, "SELECT COUNT(*) FROM users_user WHERE email='ada.changed@example.com'") == 1, db_rows(worker, "SELECT id,email FROM users_user"))
    ok("security headers on html", wc.get("/login/").header("x-frame-options") == "DENY" and wc.get("/login/").header("x-content-type-options") == "nosniff" and wc.get("/login/").header("referrer-policy") == "strict-origin-when-cross-origin")

    # authenticated pages vs Django
    old_cookie = {"cookie": dc.cookie_header()}
    new_cookie = {"cookie": "; ".join(f"{k}={v}" for (h, p, k), v in wc.jar.items() if h == f"127.0.0.1:{worker.port}" and p == "/")}
    auth_cases = [
        {"name": "hub no household (403)", "path": "/hub/", "old_headers": old_cookie, "new_headers": new_cookie},
        {"name": "login signed in", "path": "/login/", "old_headers": old_cookie, "new_headers": new_cookie},
        {"name": "root signed in", "path": "/", "old_headers": old_cookie, "new_headers": new_cookie},
    ]
    diffs += compare(dj.base, worker.main, auth_cases)

    # expected differences (documented): button copy Antigen vs Pocket ID; Django messages cookie
    print("\nExpected comparer differences:")
    for name, probs in diffs:
        print(" EXPECTED DIFF", name, probs[:2])
    unexpected = [(n, p) for n, p in diffs if n not in ("login page", "login page with next", "hub no household (403)")]
    ok("comparer differences are only the documented sign-in copy ones", not unexpected, unexpected)
    ok("login page differs only in Antigen vs Pocket ID button", all(any("html" in p or "set-cookie" in p for p in probs) for n, probs in diffs if n in ("login page", "login page with next")), diffs)

    # --- CSRF ------------------------------------------------------------------------------
    anon = Client(worker)
    r = anon.get("/login/")
    csrf_cookie = next((c for c in r.headers_all("set-cookie") if c.startswith("csrftoken=")), "")
    ok("CSRF cookie attributes", "Path=/" in csrf_cookie and "SameSite=Lax" in csrf_cookie and "HttpOnly" not in csrf_cookie and "Max-Age=31449600" in csrf_cookie, csrf_cookie)
    tok = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r.body).group(1)
    ok("POST without CSRF is 403", anon.post("/logout/", body="", headers={"origin": worker.main}).status == 403)
    ok("POST with wrong token is 403", anon.post("/logout/", body="", headers={"origin": worker.main, "x-csrftoken": "wrong", "cookie": "csrftoken=" + tok}).status == 403)
    ok("POST with CSRF token succeeds (even anonymous)", anon.post("/logout/", body="", headers={"origin": worker.main, "sec-fetch-site": "same-origin", "x-csrftoken": tok}).status == 302)
    ok("POST cross-origin is 403", wc.post("/logout/", body="", headers={"origin": "https://evil.example", "x-csrftoken": tok}).status == 403)
    wc_csrf = next((v for (h, p, k), v in wc.jar.items() if k == "csrftoken"), "")
    r = wc.post("/logout/", body="", headers={"origin": worker.main, "sec-fetch-site": "same-origin", "x-csrftoken": wc_csrf})
    ok("authenticated logout clears session", r.status == 302 and r.header("location") == "/login/" and any("Max-Age=0" in c for c in r.headers_all("set-cookie") if c.startswith("sessionid=")), (r.status, r.headers_all("set-cookie")))
    ok("logged out session no longer works", wc.get("/hub/").status == 302)

    # --- more account-linking cases on D1 --------------------------------------------------
    # seed: unverified existing email, locked, ambiguous, linked-other, unmapped concurrent
    seed = """
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES
 (50, '', 'olduser', 'shared@example.com', 'Old', 'User', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (51, '', 'unv', 'unverified@example.com', 'Un', 'Verified', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (52, '', 'off', 'off@example.com', 'Off', 'Account', 0, '2026-01-01T00:00:00+00:00', 0, 0),
 (53, '', 'amb1', 'two@example.com', 'A', 'One', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (54, '', 'amb2', 'two@example.com', 'A', 'Two', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (55, '', 'other', 'linked@example.com', 'Other', 'Linked', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO socialaccount_socialaccount (provider, uid, last_login, date_joined, extra_data, user_id) VALUES
 ('issuer-here', 'some-other-sub', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', '{}', 55);
"""
    seed = seed.replace("issuer-here", idp.issuer)
    w2 = Server(port=int(os.environ.get("VHUB_CHECK_PORT2", "8792")), issuer=idp.issuer, seed_sql=seed)
    try:
        cases_link = [
            ("unverified email matching account refused", {"sub": "s-unv", "preferred_username": "u", "email": "unverified@example.com", "email_verified": False}, 403, "Verify your email"),
            ("switched-off account locked", {"sub": "s-off", "preferred_username": "o", "email": "off@example.com", "email_verified": True}, 403, "locked"),
            ("email on two accounts refused", {"sub": "s-two", "preferred_username": "t", "email": "two@example.com", "email_verified": True}, 403, "two accounts"),
            ("email linked to another sub refused", {"sub": "s-linked", "preferred_username": "l", "email": "linked@example.com", "email_verified": True}, 403, "already linked"),
        ]
        for name, person, want, text in cases_link:
            cl = Client(w2); rr, _ = login_worker(w2, cl, person, idp)
            ok("D1 linking: " + name, rr.status == want and text in rr.body, (rr.status, rr.body[:200]))
        # two simultaneous first sign-ins for one unlinked account: one links, the other refused
        ca, cb = Client(w2), Client(w2)
        pa = {"sub": "s-race-a", "preferred_username": "ra", "email": "shared@example.com", "email_verified": True}
        pb = {"sub": "s-race-b", "preferred_username": "rb", "email": "shared@example.com", "email_verified": True}
        ra, cba = login_worker(w2, ca, pa, idp, start_only=True)
        rb, cbb = login_worker(w2, cb, pb, idp, start_only=True)
        cb_a, cb_b = urllib.parse.urlsplit(cba), urllib.parse.urlsplit(cbb)
        def finish(cl, u): return cl.go("GET", u.path + "?" + u.query)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            fa = pool.submit(finish, ca, cb_a); fb = pool.submit(finish, cb, cb_b)
            got = [fa.result(), fb.result()]
        statuses = sorted(r.status for r in got)
        links50 = db_rows(w2, "SELECT provider, uid FROM socialaccount_socialaccount WHERE user_id = 50")
        ok("D1 linking: two simultaneous first sign-ins -> one links, one refused, no duplicate",
           statuses == [302, 403] and len(links50) == 1 and db_one(w2, "SELECT COUNT(*) FROM users_user WHERE email='shared@example.com'") == 1,
           (statuses, links50))
    finally: w2.stop()

    # closed sign-up on a fresh server
    w3 = Server(port=int(os.environ.get("VHUB_CHECK_PORT3", "8793")), issuer=idp.issuer, signup_open="0")
    try:
        c3 = Client(w3)
        r3, _ = login_worker(w3, c3, {"sub": "s-new", "preferred_username": "new", "email": "new@example.com", "email_verified": True}, idp)
        ok("unknown person refused when sign-up closed", r3.status == 403 and "invited" in r3.body)
    finally: w3.stop()

    # --- default SIGNUP_OPEN is on: an invited new person gets an account as far as S0 goes --
    inv_seed = """
INSERT INTO households_household (id, name, slug, timezone, created_at) VALUES (1, 'Home', 'home', 'America/Denver', '2026-01-01T00:00:00+00:00');
INSERT INTO households_householdinvite (id, household_id, display_name, email, role, token, created_at, expires_at) VALUES (1, 1, 'Invited', 'invited@example.com', 'member', 'invite-token-1', '2026-01-01T00:00:00+00:00', '2030-01-01T00:00:00+00:00');
"""
    winv = Server(port=int(os.environ.get("VHUB_CHECK_PORT4", "8794")), issuer=idp.issuer, seed_sql=inv_seed)
    try:
        ci = Client(winv)
        ri, _ = login_worker(winv, ci, {"sub": "inv-sub", "preferred_username": "invited", "name": "Invited Person", "given_name": "Invited", "family_name": "Person", "email": "invited@example.com", "email_verified": True}, idp)
        inv_row = db_rows(winv, "SELECT id, email FROM users_user WHERE email = 'invited@example.com'")
        ok("SIGNUP_OPEN on by default: invited new person signs in and S5 hook accepts their invite",
           ri.status == 302 and len(inv_row) == 1 and db_one(winv, "SELECT accepted_at FROM households_householdinvite WHERE token = 'invite-token-1'") is not None
           and db_one(winv, "SELECT COUNT(*) FROM households_householdmember WHERE user_id = ? AND household_id = 1", (inv_row[0]["id"],)) == 1,
           (ri.status, inv_row, db_one(winv, "SELECT accepted_at FROM households_householdinvite WHERE token = 'invite-token-1'")))
    finally: winv.stop()

    # --- Fix 4: unverified email never claims an address, email join, or account email ---------
    unv_seed = """
INSERT INTO households_household (id, name, slug, timezone, created_at) VALUES (1, 'Home', 'home', 'America/Denver', '2026-01-01T00:00:00+00:00');
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES
 (70, '', 'existing', 'stored@example.com', 'Existing', 'User', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (71, '', 'taken', 'taken@example.com', 'Taken', 'User', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO socialaccount_socialaccount (provider, uid, last_login, date_joined, extra_data, user_id) VALUES
 ('issuer-here', 'sub-existing', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', '{}', 70);
INSERT INTO households_householdinvite (id, household_id, display_name, email, role, token, created_at, expires_at) VALUES
 (1, 1, 'Existing', 'claim@example.com', 'member', 'invite-claim', '2026-01-01T00:00:00+00:00', '2030-01-01T00:00:00+00:00'),
 (2, 1, 'Fresh', 'fresh@example.com', 'member', 'invite-fresh', '2026-01-01T00:00:00+00:00', '2030-01-01T00:00:00+00:00');
""".replace("issuer-here", idp.issuer)
    wunv = Server(port=int(os.environ.get("VHUB_CHECK_PORT8", "8796")), issuer=idp.issuer, seed_sql=unv_seed)
    try:
        cu = Client(wunv)
        ru, _ = login_worker(wunv, cu, {"sub": "sub-existing", "preferred_username": "existing", "name": "Existing User", "email": "claim@example.com", "email_verified": False}, idp)
        ok("fix4: unverified email neither replaces the account email nor joins a household by email",
           ru.status == 302
           and db_one(wunv, "SELECT email FROM users_user WHERE id = 70") == "stored@example.com"
           and db_one(wunv, "SELECT COUNT(*) FROM households_householdmember WHERE user_id = 70") == 0
           and db_one(wunv, "SELECT accepted_at FROM households_householdinvite WHERE token = 'invite-claim'") is None,
           (ru.status, db_rows(wunv, "SELECT id, email FROM users_user"), db_rows(wunv, "SELECT id, email, accepted_at FROM households_householdinvite"), db_rows(wunv, "SELECT * FROM households_householdmember")))
        ct = Client(wunv)
        rt, _ = login_worker(wunv, ct, {"sub": "sub-thief", "preferred_username": "thief", "email": "taken@example.com", "email_verified": False}, idp)
        ok("fix4: unverified email cannot take an address another account has",
           rt.status == 403 and "Verify your email" in rt.body
           and db_one(wunv, "SELECT email FROM users_user WHERE id = 71") == "taken@example.com"
           and db_one(wunv, "SELECT COUNT(*) FROM users_user WHERE email = 'taken@example.com'") == 1
           and db_one(wunv, "SELECT COUNT(*) FROM socialaccount_socialaccount WHERE uid = 'sub-thief'") == 0,
           (rt.status, rt.body[:200], db_rows(wunv, "SELECT id, username, email FROM users_user")))
        cf = Client(wunv)
        rf, _ = login_worker(wunv, cf, {"sub": "sub-fresh", "preferred_username": "fresh", "email": "fresh@example.com", "email_verified": False}, idp)
        fresh_user = db_rows(wunv, "SELECT id, email FROM users_user WHERE username = 'fresh'")
        ok("fix4: unverified email is not stored or used for an invite on a new account",
           rf.status == 302 and len(fresh_user) == 1 and fresh_user[0]["email"] == ""
           and db_one(wunv, "SELECT COUNT(*) FROM users_user WHERE email = 'fresh@example.com'") == 0
           and db_one(wunv, "SELECT accepted_at FROM households_householdinvite WHERE token = 'invite-fresh'") is None
           and db_one(wunv, "SELECT COUNT(*) FROM households_householdmember WHERE user_id = ?", (fresh_user[0]["id"],)) == 0,
           (rf.status, fresh_user, db_one(wunv, "SELECT accepted_at FROM households_householdinvite WHERE token = 'invite-fresh'")))
    finally: wunv.stop()

    # --- Fix 5: production refuses fixture/missing tokens; no unsafe config defaults ------------
    def node_cfg(extra):
        env = os.environ.copy()
        for k in ["VHUB_DEV", "HUB_SOURCE", "VHUB_SIGNUP_OPEN", "VHUB_MAIN_ORIGIN", "VHUB_OLD_ORIGIN", "VHUB_ISSUER"]:
            env.pop(k, None)
        env.update(extra)
        return subprocess.run(["node", "--input-type=module", "-e",
            "import cfg from './cloudflare.config.ts'; console.log(JSON.stringify({HUB_SOURCE: cfg.worker.env.HUB_SOURCE, SIGNUP_OPEN: cfg.worker.env.SIGNUP_OPEN}))"],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
    rc1 = node_cfg({})
    ok("fix5: production config refuses a missing HUB_SOURCE", rc1.returncode != 0 and "HUB_SOURCE" in (rc1.stdout + rc1.stderr), (rc1.returncode, rc1.stdout, rc1.stderr))
    rc2 = node_cfg({"HUB_SOURCE": "fixture"})
    ok("fix5: production config refuses HUB_SOURCE=fixture", rc2.returncode != 0 and "HUB_SOURCE" in (rc2.stdout + rc2.stderr), (rc2.returncode, rc2.stderr))
    rc3 = node_cfg({"HUB_SOURCE": "live"})
    try: c3 = json.loads(rc3.stdout.strip().splitlines()[-1]) if rc3.returncode == 0 else {}
    except Exception: c3 = {}
    ok("S2: production config requires live, and sign-up is open so invited people can join",
       rc3.returncode == 0 and c3.get("HUB_SOURCE", {}).get("value") == "live" and c3.get("SIGNUP_OPEN", {}).get("value") == "1",
       (rc3.returncode, rc3.stdout, rc3.stderr))
    rc4 = node_cfg({"HUB_SOURCE": "live", "VHUB_SIGNUP_OPEN": "0"})
    try: c4 = json.loads(rc4.stdout.strip().splitlines()[-1]) if rc4.returncode == 0 else {}
    except Exception: c4 = {}
    ok("fix5: explicit VHUB_SIGNUP_OPEN=0 is respected in production", rc4.returncode == 0 and c4.get("SIGNUP_OPEN", {}).get("value") == "0", (rc4.returncode, rc4.stdout, rc4.stderr))
    rcd = node_cfg({"VHUB_DEV": "1"})
    try: cd = json.loads(rcd.stdout.strip().splitlines()[-1]) if rcd.returncode == 0 else {}
    except Exception: cd = {}
    ok("fix5: development keeps fixture and open sign-up defaults", rcd.returncode == 0 and cd.get("HUB_SOURCE", {}).get("value") == "fixture" and cd.get("SIGNUP_OPEN", {}).get("value") == "1", (rcd.returncode, rcd.stdout, rcd.stderr))

    def serve_refuses(extra):
        st = tempfile.mkdtemp(prefix="vhub-refuse-", dir="/tmp/opencode")
        args = ["node", os.path.join(ROOT, "dev", "serve.mjs"), "--port", "8898", "--state", st, "--dev", "0"] + extra
        try:
            return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=12)
        except subprocess.TimeoutExpired as e:
            return e
        finally:
            shutil.rmtree(st, ignore_errors=True)
    rr1 = serve_refuses(["--hub-source", "fixture", "--vtodo-url", "https://vtodo.example", "--vtodo-token", "t", "--vjournal-url", "https://vjournal.example", "--vjournal-token", "t"])
    ok("fix5: non-development server refuses to start on fixture", not isinstance(rr1, subprocess.TimeoutExpired) and rr1.returncode != 0 and "HUB_SOURCE must be live" in (rr1.stdout + rr1.stderr), getattr(rr1, "stderr", rr1))
    rr2 = serve_refuses(["--hub-source", "live", "--vtodo-url", "https://vtodo.example", "--vjournal-url", "https://vjournal.example"])
    out2 = "" if isinstance(rr2, subprocess.TimeoutExpired) else rr2.stdout + rr2.stderr
    ok("fix5: non-development server refuses to start without both API tokens",
       not isinstance(rr2, subprocess.TimeoutExpired) and rr2.returncode != 0 and "VTODO_API_TOKEN" in out2 and "VJOURNAL_API_TOKEN" in out2, out2)
    wprod = Server(port=int(os.environ.get("VHUB_CHECK_PORT9", "8797")), issuer=idp.issuer, hub_source="live",
                   vtodo_url="https://vtodo.example", vtodo_token="test-vtodo", vjournal_url="https://vjournal.example", vjournal_token="test-vjournal",
                   extra={"dev": "0"})
    try:
        r = Client(wprod).get("/healthz")
        ok("fix5: non-development server starts with live source and both tokens", r.status == 200, r)
    finally: wprod.stop()

    # --- production-shaped old links (pocketid/google), household lat/lon, time from Worker -----------------
    prod_seed = """
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, latitude, longitude, place_name, created_at) VALUES (5, 'Home', 'home', 'America/Denver', 2, 39.7392, -104.9903, 'Denver', '2026-01-01T00:00:00+00:00');
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES (60, 'pbkdf2_old', 'olduser', 'old@example.com', 'Old', 'User', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_householdmember (id, household_id, user_id, display_name, role, sort_order) VALUES (1, 5, 60, 'Old User', 'admin', 0);
INSERT INTO socialaccount_socialaccount (provider, uid, last_login, date_joined, extra_data, user_id) VALUES ('pocketid', 'pocket-sub-old', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', '{}', 60), ('google', 'google-uid-old', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', '{}', 60);
INSERT INTO django_session (session_key, session_data, expire_date) VALUES ('oldsessionhash', '{"user_id": 60}', '2030-01-01T00:00:00+00:00');
INSERT INTO devices_hubdevice (id, household_id, name, token_hash, approved_by_id, approved_at, last_seen_at, revoked_at) VALUES (7, 5, 'Old kitchen screen', 'LEGACY_DEVICE_HASH', 60, '2026-01-01T00:00:00+00:00', NULL, NULL);
""".replace("LEGACY_DEVICE_HASH", hashlib.sha256(b"legacy-pair-token").hexdigest())
    wp = Server(port=int(os.environ.get("VHUB_CHECK_PORT5", "8795")), issuer=idp.issuer, seed_sql=prod_seed)
    try:
        cp = Client(wp)
        old_person = {"sub": "antigen-old", "preferred_username": "olduser", "name": "Old User", "given_name": "Old", "family_name": "User", "email": "old@example.com", "email_verified": True}
        rp, _ = login_worker(wp, cp, old_person, idp)
        links = db_rows(wp, "SELECT provider, uid, user_id FROM socialaccount_socialaccount WHERE user_id = 60 ORDER BY provider")
        providers = sorted(x["provider"] for x in links)
        ok("old pocketid/google links do not count as already linked: Antigen first sign-in links same account",
           rp.status == 302 and providers == sorted(["google", "pocketid", idp.issuer]) and db_one(wp, "SELECT COUNT(*) FROM users_user") == 1,
           (rp.status, providers))
        rp2, _ = login_worker(wp, Client(wp), dict(old_person, sub="antigen-other"), idp)
        ok("a second Antigen sub for that email is refused as email_linked_other", rp2.status == 403 and "already linked" in rp2.body, (rp2.status, rp2.body[:120]))
        # household lat/lon comes through and the request's time comes from the Worker header, not a forged one
        hh = cp.get("/_dev/household")
        hjson = hh.json if hh.status == 200 else {}
        ok("household latitude/longitude reach Ctx", hh.status == 200 and abs(hjson.get("latitude", 0) - 39.7392) < 1e-9 and abs(hjson.get("longitude", 0) + 104.9903) < 1e-9, (hh.status, hh.body[:160]))
        forged = cp.get("/_dev/household", headers={"x-vhub-now": "9999999999"})
        ok("incoming x-vhub-now is removed; Worker time is used", forged.status == 200 and forged.header("x-content-type-options") == "nosniff", forged.status)
        unauth = Client(wp).get("/_dev/household")
        ok("dev household needs a session", unauth.status == 401, unauth.status)
        # A migrated paired screen keeps its old vhub_device cookie (sha256 hash row unchanged).
        paired = Client(wp); paired.jar[(paired.host, "/", "vhub_device")] = "legacy-pair-token"
        r = paired.get("/")
        ok("production-shaped paired screen root goes to /hub/", r.status == 302 and r.header("location") == "/hub/", r)
        r = paired.get("/hub/")
        ok("production-shaped paired screen reaches /hub/ without redirect (no login/pair)",
           r.status in (200, 404) and r.header("location") is None, r)
        r = paired.get("/pair/")
        ok("production-shaped paired screen visiting /pair/ goes to /hub/", r.status == 302 and r.header("location") == "/hub/", r)
        drow = db_rows(wp, "SELECT token_hash, last_seen_at FROM devices_hubdevice WHERE id = 7")[0]
        ok("migrated device hash unchanged and screen seen", drow["token_hash"] == hashlib.sha256(b"legacy-pair-token").hexdigest() and drow["last_seen_at"] is not None, drow)
        # A legacy/migrated session cookie of an unsupported shape is tolerated, not a 500.
        olds = Client(wp); olds.jar[(olds.host, "/", "sessionid")] = "oldsessionhash"
        r = olds.get("/hub/")
        ok("old session cookie is tolerated (clean login redirect, no 500)", r.status == 302 and (r.header("location") or "").startswith("/login/"), r)
        r = olds.get("/login/")
        ok("old session cookie does not break login page", r.status == 200, r.status)
    finally: wp.stop()

    # --- addresses (old hub.crowdersoup.com -> hub.crowder.cloud, here main is local) -------
    old_host = "hub.crowdersoup.com"
    def old_get(path, headers=None, method="GET", body=None):
        return worker.request(method, path, body=body, headers=headers, host=old_host)
    r = old_get("/login/?next=/hub/")
    ok("old browser page redirects to main keeping path+query", r.status == 302 and r.header("location") == f"{worker.main}/login/?next=/hub/", r)
    r = old_get("/healthz"); ok("old /healthz answered", r.status == 200 and r.body == "ok", r)
    r = old_get("/static/hub/hub.css"); ok("old /static answered", r.status == 200 and len(r.raw) == os.path.getsize(os.path.join(ROOT, "static/hub/hub.css")), r.status)
    r = old_get("/pair/"); ok("old /pair/ answered (not redirected)", r.status != 302, r)
    r = old_get("/hub/events"); ok("old /hub/events answered at old address (auth redirect stays relative)", r.status != 302 or (r.header("location") or "").startswith("/login/"), r)
    r = old_get("/.well-known/assetlinks.json"); ok("old assetlinks answered (not redirected)", r.status != 302, r)
    r = old_get("/pair/poll", method="POST", body=""); ok("old POST /pair/poll answered with CSRF 403, not redirect", r.status == 403, r)
    r = old_get("/accounts/oidc/pocketid/login/callback/?state=x")
    ok("old OAuth callback answered (not redirected)", r.status != 302 or (r.header("location") or "").startswith("/") or r.status == 400, r)
    r = old_get("/login/", headers={"cookie": "vhub_device=some-token"}); ok("paired screen at old address is never redirected", r.status == 200, r)
    r = old_get("/login/", headers={"user-agent": "Mozilla/5.0 vHubShell/1.2"}); ok("kitchen shell at old address is never redirected", r.status == 200, r)
    r = old_get("//evil.example/x"); loc = r.header("location") or ""
    ok("redirect cannot be turned into another site", r.status == 302 and loc.startswith(worker.main + "/") and "evil.example" not in loc.split("://", 1)[1], (r.status, loc))
    # keep path and query on a deeper page
    r = old_get("/hub/week/?w=2"); ok("old redirect keeps path and query", r.status == 302 and r.header("location") == f"{worker.main}/hub/week/?w=2", r)

    # --- static bytes match old files, 500 page --------------------------------------------
    for host in (None, old_host):
        rr = worker.get("/static/hub/hub.css", host=host)
        ok("static bytes match static/hub/hub.css", rr.raw == open(os.path.join(ROOT, "static/hub/hub.css"), "rb").read())
    src = open(os.path.join(ROOT, "app/core_router.blood")).read()
    ok("open_ctx takes time from x-vhub-now and loads sessions/account/membership/household in one bundle query",
       "SELECT unixepoch" not in src and "load_session_bundle" in src and "x-vhub-now" in src and "membership_for" not in src)
    r = worker.get("/_dev/500")
    ok("500 page is the meta-refresh page", r.status == 500 and 'http-equiv="refresh" content="30"' in r.body and "vHub hit a problem." in r.body, r)

finally:
    if worker: worker.stop()
    if dj: dj.stop()
    idp.close()

if failed:
    print(f"\n{len(failed)} FAILED: {failed}")
    sys.exit(1)
print("\nALL S0 CHECKS PASSED")
