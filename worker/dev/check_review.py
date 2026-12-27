"""Faults from vSuite-blood/reviews/2026-12-27.md, shown through the real app: throwaway Postgres ->
export -> load -> open -> people using the pages -> close -> back. The Worker runs with
development OFF, as in production. No row is written by hand into the new app's tables.
Covers S4, M5, M10, M13, M15, M18 and M19."""
import ast, glob, http.client, json, os, re, resource, shutil, signal, sqlite3, stat, subprocess, sys, tempfile, time, urllib.parse, uuid
from pathlib import Path
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); APP = os.path.dirname(ROOT)
sys.path.insert(0, HERE)
from local import Server, Client
from oidc import Provider

PYTHON = os.path.join(APP, ".venv/bin/python")
PG_PORT = int(os.environ.get("VHUB_REVIEW_PG_PORT", "55447"))
W_PORT = int(os.environ.get("VHUB_REVIEW_PORT", "8960"))
I_PORT = W_PORT + 1
ODD = "Milk\u2028Eggs\u0085Bread\u2029Tea"
failed = []

def ok(name, cond, more=""):
    if cond: print("PASS", name, flush=True)
    else: failed.append(name); print("FAIL", name, str(more)[:1500], flush=True)

def run(cmd, env=None, cwd=ROOT, timeout=120):
    return subprocess.run(cmd, env={**os.environ, **(env or {})}, cwd=cwd, capture_output=True, text=True, timeout=timeout)

def seed_program():
    """The made-up family that check_end.py uses, read from that file without running it."""
    for node in ast.parse(Path(HERE, "check_end.py").read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "SEED":
            return ast.literal_eval(node.value)
    raise RuntimeError("SEED not found in check_end.py")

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

def form(client, path, fields):
    csrf = next(v for (_h, _p, k), v in client.jar.items() if k == "csrftoken")
    return client.post(path, body=urllib.parse.urlencode({"csrfmiddlewaretoken": csrf, **fields}),
                       headers={"content-type": "application/x-www-form-urlencoded", "origin": client.s.main, "sec-fetch-site": "same-origin", "x-csrftoken": csrf})

work = tempfile.mkdtemp(prefix="vhub-review-", dir="/tmp/opencode")
worker = idp = None
bins = [os.path.dirname(p) for pat in ("~/.local/share/mise/installs/postgres/*/bin/initdb", "/usr/lib/postgresql/*/bin/initdb") for p in sorted(glob.glob(os.path.expanduser(pat)))]
pb = bins[-1]
pgdata = os.path.join(work, "data")
pg_started = False
try:
    for cmd in ([f"{pb}/initdb", "-D", pgdata, "-A", "trust", "-U", "postgres", "--no-locale", "-E", "UTF8"],
                [f"{pb}/pg_ctl", "-D", pgdata, "-l", f"{work}/pg.log", "-w", "-o", f"-p {PG_PORT} -k {work}", "start"],
                [f"{pb}/createdb", "-h", work, "-p", str(PG_PORT), "-U", "postgres", "vhubtest"]):
        r = run(cmd, cwd=work)
        if r.returncode: raise RuntimeError(r.stderr[-1500:])
        if "start" in cmd: pg_started = True
    dburl = f"postgresql://postgres@127.0.0.1:{PG_PORT}/vhubtest"
    r = run([PYTHON, "manage.py", "migrate", "--noinput"], env={"DATABASE_URL": dburl, "DJANGO_SETTINGS_MODULE": "config.settings"}, cwd=APP)
    if r.returncode: raise RuntimeError(r.stderr[-1500:])
    Path(work, "seed.py").write_text(seed_program(), encoding="utf-8")
    r = run([PYTHON, f"{work}/seed.py"], env={"DATABASE_URL": dburl})
    if r.returncode: raise RuntimeError(r.stderr[-1500:])

    def pg(sql):
        r = run([f"{pb}/psql", dburl, "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql])
        if r.returncode: raise RuntimeError(r.stderr)
        return r.stdout.strip()
    pg("DELETE FROM photos_slideshowphoto")  # no vUpload in this check
    pg(f"UPDATE households_householdlist SET title_override = '{ODD}' WHERE id = 320")

    idp = Provider(I_PORT, client="vhub", secret="dev-secret")
    worker = Server(port=W_PORT, issuer=idp.issuer, loader_token="loadtok", hub_source="live", vtodo_url="http://127.0.0.1:9", vtodo_token="t", vjournal_url="http://127.0.0.1:9", vjournal_token="t", extra={"dev": "0"})

    def d1(sql, params=()):
        f = [x for x in glob.glob(os.path.join(worker.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in x][0]
        c = sqlite3.connect(f"file:{f}?mode=ro", uri=True, timeout=20); c.row_factory = sqlite3.Row
        try: return [dict(x) for x in c.execute(sql, params).fetchall()]
        finally: c.close()
    tok = {"LOADER_TOKEN": "loadtok", "DATABASE_URL": dburl}
    def tool(name, *args): return run([PYTHON, f"move/{name}.py", "--url", worker.main, *args], env=tok)
    def api(path, body): return worker.request("POST", path, body=body, headers={"x-loader-token": "loadtok"})
    def export(name):
        r = run([PYTHON, "move/export.py", "--out", f"{work}/{name}"], env=tok)
        if r.returncode: raise RuntimeError(r.stderr)
        return f"{work}/{name}"

    # --- S4: a visit to an app nobody has loaded ---
    r = worker.get("/login/")
    ok("S4: an app without a load answers 503 to a visit", r.status == 503 and (r.header("retry-after") or "").isdigit(), r)
    ok("S4: the visit did not open the app", d1("SELECT * FROM vhub_move_state") == [], d1("SELECT * FROM vhub_move_state"))

    # --- M15: line separators inside a title; M13: a newer export replaces a started load ---
    mapping = f"{work}/map.json"
    Path(mapping).write_text(json.dumps({"issuer": idp.issuer, "accounts": [{"account_id": 100, "sub": "sub-admin"}, {"account_id": 101, "sub": "sub-member"}, {"account_id": 102, "unlinked": True}, {"account_id": 103, "unlinked": True}]}))
    first = export("first")
    r = tool("load", "--dump", first, "--mapping", mapping, "--run", "first", "--no-open")
    ok("M15: a title with U+2028, U+2029 and U+0085 loads and verifies", r.returncode == 0 and "verified; open skipped" in r.stdout, r.stdout[-300:] + r.stderr[-500:])
    pg("UPDATE households_household SET name = 'Newer Name' WHERE id = 200")
    second = export("second")
    r = tool("load", "--dump", second, "--mapping", mapping, "--run", "second")
    ok("M13: a newer export is still refused without an explicit reset", r.returncode != 0 and "begin refused" in r.stderr, r.stdout[-300:] + r.stderr[-300:])
    r = tool("reset", "--run", "wrong")
    ok("M13: reset refuses another run's name", r.returncode != 0 and "run does not match" in r.stderr, r.stderr[-300:])
    r = tool("reset", "--run", "first")
    ok("M13: reset gives up the started load, app stays closed", r.returncode == 0 and worker.get("/login/").status == 503, r.stdout + r.stderr[-300:])
    # --- M19: the old database in plain text: only in a private folder, never left behind ---
    def written(folder):
        return sorted(os.path.join(b, f) for b, _d, fs in os.walk(folder) for f in fs) if os.path.isdir(folder) else []
    def modes(folder):
        return {oct(stat.S_IMODE(os.stat(x).st_mode)) for x in [folder, *(os.path.join(b, y) for b, d, fs in os.walk(folder) for y in d + fs)]}
    def shared():
        """Everything of ours in the shared temp folders."""
        return {x for d in {"/tmp", "/tmp/opencode", tempfile.gettempdir()} for x in glob.glob(f"{d}/vhub-*") + glob.glob(f"{d}/.vhub-*") if x != work}
    def stopped(cmd, how):
        """Start a tool, hold it halfway through reading the old database, then stop it."""
        lock = subprocess.Popen([f"{pb}/psql", dburl, "-X", "-q", "-c", "BEGIN; LOCK TABLE photos_slideshowphoto IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(60)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        proc = None
        waits = lambda: pg("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'") != "0"
        try:
            for _ in range(100):
                if pg("SELECT count(*) FROM pg_locks WHERE mode = 'AccessExclusiveLock' AND granted AND relation = 'photos_slideshowphoto'::regclass") != "0": break
                time.sleep(0.05)
            proc = subprocess.Popen(cmd, env={**os.environ, **tok}, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            for _ in range(400):
                if waits() or proc.poll() is not None: break
                time.sleep(0.05)
            held = waits() and proc.poll() is None
            if how == signal.SIGINT: os.killpg(proc.pid, how)  # Ctrl-C reaches the whole group
            else: proc.send_signal(how)
            if how != signal.SIGKILL:
                time.sleep(0.3)  # a tool may only notice once the database answers
            return held
        finally:
            lock.kill(); lock.wait()
            pg("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE pid <> pg_backend_pid() AND query LIKE '%pg_sleep%'")
            if proc:
                proc.wait(timeout=60)
                time.sleep(1)  # a child that outlives a killed tool finishes its writing here
    ok("M19: the export is readable by its owner only", modes(second) <= {"0o700", "0o600"}, modes(second))
    for how in (signal.SIGTERM, signal.SIGINT, signal.SIGKILL):
        half = f"{work}/half-{how.name}"
        held = stopped([PYTHON, "move/export.py", "--out", half], how)
        ok(f"M19: an export stopped halfway by {how.name} leaves no rows behind", held and written(half) == [] and not glob.glob(f"{work}/.half-*"), (held, written(half), glob.glob(f"{work}/.half-*")))
    r = subprocess.run([PYTHON, "move/export.py", "--out", f"{work}/full-disk"], env={**os.environ, **tok}, cwd=ROOT, capture_output=True, text=True, preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (900, 900)))
    ok("M19: an export that fails while writing leaves no rows behind", r.returncode != 0 and written(f"{work}/full-disk") == [] and not glob.glob(f"{work}/.full-disk*"), (r.returncode, written(f"{work}/full-disk"), glob.glob(f"{work}/.full-disk*"), r.stderr[-200:]))
    r = tool("load", "--dump", second, "--mapping", mapping, "--run", "second", "--no-open")
    before = shared()
    for how in (signal.SIGTERM, signal.SIGINT, signal.SIGKILL):
        held = stopped([PYTHON, "move/verify.py", "--url", worker.main, "--dump", second, "--run", "second"], how)
        ok(f"M19: the check before opening, stopped by {how.name}, leaves nothing in a temp folder", held and shared() == before, (held, shared() - before))
    pg("UPDATE households_household SET name = 'Changed after the export' WHERE id = 200")
    r = tool("verify", "--dump", second, "--run", "second")
    ok("M19: a refused opening leaves nothing in a temp folder", r.returncode != 0 and "changed since the dump" in r.stderr and shared() == before, (r.stderr[-300:], shared() - before))
    pg("UPDATE households_household SET name = 'Newer Name' WHERE id = 200")
    r = tool("verify", "--dump", second, "--run", "second")
    ok("M13: the newer export loads, verifies and opens", r.returncode == 0 and "opened: linked=" in r.stdout and d1("SELECT name FROM households_household") == [{"name": "Newer Name"}], r.stdout[-300:] + r.stderr[-500:])
    ok("M15: the title arrived unchanged", d1("SELECT title_override FROM households_householdlist WHERE id = 320") == [{"title_override": ODD}])
    ok("M19: a successful opening leaves nothing in a temp folder", shared() == before, shared() - before)
    r = tool("reset", "--run", "second")
    ok("M13: reset is refused once the app is open", r.returncode != 0 and "opened" in r.stderr and d1("SELECT status FROM vhub_move_state") == [{"status": "open"}], r.stderr[-300:])

    # --- M5: someone draws on the kitchen screen ---
    screen = {"cookie": "vhub_device=legacy-pair-token-abc", "content-type": "application/x-www-form-urlencoded", "origin": worker.main, "sec-fetch-site": "same-origin"}
    page = worker.get("/hub/board/", headers={"cookie": screen["cookie"]})
    sid = str(uuid.uuid4())
    csrf = re.search(r'data-csrf="([^"]+)"', page.body).group(1)  # what board.js sends
    screen["cookie"] += f"; csrftoken={csrf}"; screen["x-csrftoken"] = csrf
    r = worker.post("/hub/board/strokes", body=urllib.parse.urlencode({"stroke": json.dumps({"id": sid, "p": [10, 10, 200, 120], "c": "ink", "w": "pen"})}), headers=screen)
    ok("M5: the paired screen saves a drawing", r.status == 200 and "rev" in r.body, r)

    # --- M10: a member is removed and invited again ---
    admin = Client(worker); member = Client(worker)
    r = login(worker, admin, {"sub": "sub-admin", "preferred_username": "admin", "email": "admin@example.com", "email_verified": True}, idp)
    ok("M10: admin signs in", r.status == 302 and r.header("location") == "/", r)
    r = form(admin, "/household/settings/", {"op": "remove_member", "member": "301", "id": "301", "member_id": "301"})
    ok("M10: admin removes the member", d1("SELECT id FROM households_householdmember WHERE id = 301") == [], (r, r.body[:300]))
    r = form(admin, "/household/", {"op": "invite", "name": "Mia", "email": "member@example.com", "role": "member"})
    ok("M10: admin invites them again", r.status == 302 and len(d1("SELECT id FROM households_householdinvite WHERE email = 'member@example.com'")) == 1, r)
    r = login(worker, member, {"sub": "sub-member", "preferred_username": "member", "email": "member@example.com", "email_verified": True}, idp)
    back_in = d1("SELECT id FROM households_householdmember WHERE user_id = 101")
    ok("M10: they join again as a new member row", len(back_in) == 1 and back_in[0]["id"] != 301, (r, back_in))

    # --- M18: a closed app is not a failed load ---
    r = tool("close")
    ok("the app closes", r.returncode == 0, r.stdout + r.stderr)
    before = d1("SELECT (SELECT COUNT(*) FROM users_user) AS users, (SELECT COUNT(*) FROM boards_stroke) AS strokes, (SELECT status || run FROM vhub_move_state) AS state")
    r = api("/_load/begin", {"run": "third", "manifest_hash": "a" * 64, "tables": ["users_user"]})
    ok("M18: a new load on a closed app is refused by its state, not by the triggers", r.status == 409 and "has been opened" in r.body, r)
    r = tool("reset", "--run", "second")
    ok("M13: reset is refused while closed after use", r.returncode != 0 and "opened" in r.stderr, r.stderr[-300:])
    ok("M18: nothing changed", before == d1("SELECT (SELECT COUNT(*) FROM users_user) AS users, (SELECT COUNT(*) FROM boards_stroke) AS strokes, (SELECT status || run FROM vhub_move_state) AS state"))

    # --- M5 and M10: the way back ---
    r = tool("back", "--apply")
    ok("M5, M10: going back succeeds and verifies", r.returncode == 0 and "back applied and verified" in r.stdout, r.stdout[-200:] + r.stderr[-900:])
    ok("M5: the drawing is in the old database", pg(f"SELECT points FROM boards_stroke WHERE client_id = '{sid}'") == "[10, 10, 200, 120]")
    ok("M10: the old database has the new membership only", pg("SELECT id FROM households_householdmember WHERE user_id = 101") == str(back_in[0]["id"]) if back_in else False)
    r = tool("back")
    ok("M5: a second run finds nothing left to change", r.returncode == 0 and "add 0 rows, update 0, delete 0; conflicts 0" in r.stdout, r.stdout[:300] + r.stderr[-300:])
finally:
    if worker: worker.stop()
    if idp: idp.close()
    if pg_started: run([f"{pb}/pg_ctl", "-D", pgdata, "stop", "-m", "immediate"], cwd=work)
    shutil.rmtree(work, ignore_errors=True)

if failed:
    print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nALL REVIEW CHECKS PASSED")
