"""M14: vHub comes back from the backup alone. A family moves in, uses the app, a nightly export is backed up (encrypted),
then the database and the bucket are lost, and move/restore.py puts everything into a new, empty D1 and bucket. Everything with
development OFF, as in production, except the one check of the photos, which needs a stand-in for vUpload."""
import glob, http.server, json, os, re, shutil, sqlite3, subprocess, sys, tempfile, threading, time, urllib.parse, uuid
from pathlib import Path
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); APP = os.path.dirname(ROOT)
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(os.path.dirname(APP), "vSuite-blood/common/backup"))
from local import Server, Client
from oidc import Provider
from move_tools import run, login, form, seed_program, postgres_bin
import rehearsal

PYTHON = os.path.join(APP, ".venv/bin/python")
D1 = "00000000-0000-4000-8000-000000000000"
PG_PORT = int(os.environ.get("VHUB_RESTORE_PG_PORT", "55451")); W_PORT = int(os.environ.get("VHUB_RESTORE_PORT", "8965"))
NOT_IN_EXPORT = {"vhub_export_job", "vhub_load_steps", "vhub_move_expected", "vhub_move_tables", "vhub_move_verified", "vhub_export_snapshot_rows", "schema_migrations"}
failed = []

def ok(name, cond, more=""):
    if cond: print("PASS", name, flush=True)
    else: failed.append(name); print("FAIL", name, str(more)[:1500], flush=True)

class VUpload(http.server.BaseHTTPRequestHandler):
    files = {}
    def log_message(self, *a): pass
    def do_GET(self):
        f = self.files.get(self.path.rsplit("/", 1)[-1]); body = json.dumps(f or {}).encode()
        self.send_response(200 if f else 404); self.send_header("content-length", str(len(body))); self.end_headers(); self.wfile.write(body)

work = tempfile.mkdtemp(prefix="vhub-restore-", dir="/tmp/opencode")
pb = postgres_bin(); pgdata = f"{work}/data"; pg_started = False
worker = idp = fake = None

def start(state, dev="0", **more):
    return Server(port=W_PORT, issuer=idp.issuer, state=state, loader_token="loadtok", ops_key="opskey", hub_source="live", vtodo_url="http://127.0.0.1:9", vtodo_token="t", vjournal_url="http://127.0.0.1:9", vjournal_token="t", extra={"dev": dev}, **more)

def db(state, write=None):
    f = next(x for x in glob.glob(f"{state}/d1/**/*.sqlite", recursive=True) if "metadata" not in x)
    c = sqlite3.connect(f, timeout=20)
    if write: c.execute(write); c.commit(); c.close()
    return c

def everything(state):
    c = db(state)
    try:
        names = [n for n, in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'") if not n.startswith(("_cf_", "sqlite_")) and n not in NOT_IN_EXPORT]
        out = {t: sorted(map(repr, c.execute(f'SELECT * FROM "{t}"'))) for t in names}
        out["sequences"] = sorted((n, s) for n, s in c.execute("SELECT name, seq FROM sqlite_sequence") if s)
        return out
    finally: c.close()

def manifests(state):
    """How many whole exports are in the bucket."""
    f = next(x for x in glob.glob(f"{state}/r2/**/*.sqlite", recursive=True) if "metadata" not in x); c = sqlite3.connect(f, timeout=20)
    try: return c.execute("SELECT COUNT(*) FROM _mf_objects WHERE key LIKE 'exports/%/manifest.json'").fetchone()[0]
    finally: c.close()

def seen(page): return re.sub(r"Last seen \d+ minutes? ago", "Last seen then", page.body)

def empty(name):
    """What the operator makes first: a new D1 with the migrations, a new bucket, the app on it."""
    there = f"{work}/{name}"; os.makedirs(f"{there}/v3")
    w = start(f"{there}/v3"); shut = w.get("/login/").status; w.stop()
    return there, shut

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
    tok = {"LOADER_TOKEN": "loadtok", "DATABASE_URL": dburl, "VHUB_OPS_KEY": "opskey"}
    def tool(name, *args): return run([PYTHON, f"move/{name}.py", "--url", worker.main, *args], env=tok)
    def ops(*args): return run([PYTHON, "ops/vhub-ops.py", "--url", worker.main, *args], env=tok)

    # --- the family moves in and uses it ---
    idp = Provider(W_PORT + 1, client="vhub", secret="dev-secret")
    first = f"{work}/first/v3"; os.makedirs(first); worker = start(first)
    Path(work, "map.json").write_text(json.dumps({"issuer": idp.issuer, "accounts": [{"account_id": 100, "sub": "sub-admin"}, {"account_id": 101, "sub": "sub-member"}, {"account_id": 102, "unlinked": True}, {"account_id": 103, "unlinked": True}]}))
    r = run([PYTHON, "move/export.py", "--out", f"{work}/dump"], env=tok)
    r = tool("load", "--dump", f"{work}/dump", "--mapping", f"{work}/map.json", "--run", "one", "--confirm-old-fault", "400,401")
    if r.returncode: raise RuntimeError(r.stdout + r.stderr)
    kitchen = {"cookie": "vhub_device=legacy-pair-token-abc", "content-type": "application/x-www-form-urlencoded", "origin": worker.main, "sec-fetch-site": "same-origin"}
    def draw(points):
        page = worker.get("/hub/board/", headers={"cookie": "vhub_device=legacy-pair-token-abc"})
        found = re.search(r'data-csrf="([^"]+)"', page.body)
        if not found: return page
        h = {**kitchen, "cookie": f"{kitchen['cookie']}; csrftoken={found[1]}", "x-csrftoken": found[1]}
        return worker.post("/hub/board/strokes", body=urllib.parse.urlencode({"stroke": json.dumps({"id": str(uuid.uuid4()), "p": points, "c": "ink", "w": "pen"})}), headers=h)
    admin = Client(worker); r = login(worker, admin, {"sub": "sub-admin", "preferred_username": "admin", "email": "admin@example.com", "email_verified": True}, idp)
    drawn = draw([10, 10, 200, 120])
    invited = form(admin, "/household/", {"op": "invite", "name": "It's\u2028Zoë", "email": "zoe@example.com", "role": "member"})
    ok("a family uses the moved app: signed in, a drawing, an invite", r.status == 302 and drawn.status == 200 and invited.status == 302, (r, drawn, invited))

    # --- the night, and what happens after it ---
    T = int(time.time())
    night = worker.get("/cdn-cgi/local/scheduled?" + urllib.parse.urlencode({"cron": "0 3 * * *", "time": str(T * 1000), "format": "json"}))
    lost = everything(first)
    page_before = admin.get("/household/")
    late = draw([1, 1, 2, 2])
    gone = ops("revoke-device", "500")
    ok("after the export: one more drawing, and the kitchen screen is unpaired", late.status == 200 and gone.returncode == 0 and worker.get("/hub/board/", headers={"cookie": kitchen["cookie"]}).status != 200, (late, gone.stdout))
    worker.stop(); worker = None
    R = rehearsal.Rehearsal(f"{work}/backup", "vhub", "vhub-files"); print("with the real age" if R.real_age else "with a stand-in for age")
    with rehearsal.s3(ROOT, first, "vhub-files") as endpoint: said = R.backup(endpoint, T + 3600)
    ok("an encrypted backup of the night", night.json.get("outcome") == "ok" and "backup ok" in said and len(lost["boards_stroke"]) == 3, (night, said))

    # --- everything is lost: database, bucket, and the local copy of the backup ---
    shutil.rmtree(f"{work}/first"); shutil.rmtree(R.state)
    script = f"{ROOT}/move/restore.py"
    target = lambda there: f"d1={D1},bucket=vhub-files,local={there}"
    there, shut = empty("second")
    ok("the new, empty app answers 503", shut == 503, shut)
    db(f"{there}/v3", "INSERT INTO pair_failures (user_id, failures, expires_at) VALUES (1, 1, '2026-01-01T00:00:00+00:00')")
    before = everything(f"{there}/v3")
    with rehearsal.s3(ROOT, f"{there}/v3", "vhub-files") as endpoint:
        r = R.restore(script, target(there), endpoint)
        ok("refused for a database with one row, and nothing is written", r.returncode == 1 and "pair_failures has 1 rows" in r.stderr and everything(f"{there}/v3") == before, (r.returncode, r.stdout, r.stderr))
        db(f"{there}/v3", "DELETE FROM pair_failures")
        rehearsal.put(rehearsal.client(endpoint), "vhub-files", "exports/latest.json", b"{}")
        r = R.restore(script, target(there), endpoint)
        ok("refused for a bucket with one object", r.returncode == 1 and "bucket vhub-files has objects" in r.stderr and not everything(f"{there}/v3")["users_user"], (r.returncode, r.stdout, r.stderr))
    there, _ = empty("third")
    with rehearsal.s3(ROOT, f"{there}/v3", "vhub-files") as endpoint:
        t0 = time.time(); r = R.restore(script, target(there), endpoint); print(r.stdout + f"({time.time() - t0:.1f} s)")
        ok("restored from the off-site copy alone, nothing left on this computer", r.returncode == 0 and "RESTORED vhub" in r.stdout and not R.left_behind(), (r.returncode, r.stdout, r.stderr, R.left_behind()))
        again = R.restore(script, target(there), endpoint)
        ok("a second time is refused", again.returncode == 1 and "isn't empty" in again.stderr, (again.returncode, again.stderr))
    now = everything(f"{there}/v3")
    ok("every table has every row, and every sequence its number", now == lost and len(lost) == 24, [(t, [x for x in lost[t] if x not in now[t]][:2], [x for x in now[t] if x not in lost[t]][:2]) for t in lost if lost[t] != now.get(t)][:4] or sorted(lost))

    # --- people come back ---
    worker = start(f"{there}/v3"); admin.s = worker
    page = admin.get("/household/")
    ok("who was signed in still is, and sees the same page", page.status == 200 and seen(page) == seen(page_before), (page, page_before))
    fresh = Client(worker); r = login(worker, fresh, {"sub": "sub-member", "preferred_username": "member", "email": "member@example.com", "email_verified": True}, idp)
    ok("somebody else signs in and is in the family", r.status == 302 and r.header("location") == "/" and fresh.get("/household/").status == 200, r)
    r = draw([3, 3, 4, 4]); c = db(f"{there}/v3"); top = c.execute("SELECT MAX(id) FROM boards_stroke").fetchone()[0]; c.close()
    ok("DANGER, as port/RESTORE.md says: a screen unpaired after the export works again; its new drawing gets the next number", r.status == 200 and top == dict(lost["sequences"])["boards_stroke"] + 1, (r, top))
    r = ops("revoke-device", "500")
    ok("and the runbook's step unpairs it once more", r.returncode == 0 and worker.get("/hub/board/", headers={"cookie": kitchen["cookie"]}).status != 200, r.stdout)
    r = tool("back", "--apply")
    ok("going back to Django is refused: what was moved in isn't known any more", r.returncode == 1 and "came back from a backup" in r.stderr and "back plan" not in r.stdout, (r.returncode, r.stdout, r.stderr))
    r = tool("reopen"); ok("and the app opens again after that", r.returncode == 0 and admin.get("/household/").status == 200, r.stdout + r.stderr)
    r = worker.get("/cdn-cgi/local/scheduled?" + urllib.parse.urlencode({"cron": "0 3 * * *", "time": str((T + 86400) * 1000), "format": "json"}))
    ok("the restored app makes its own nightly export", r.status == 200 and r.json.get("outcome") == "ok", r)
    was = manifests(f"{there}/v3")
    db(f"{there}/v3", "INSERT INTO pair_failures (user_id, failures, expires_at) VALUES (100, 1, '2026-01-01T00:00:00+00:00')")
    db(f"{there}/v3", "CREATE TRIGGER jam BEFORE DELETE ON pair_failures BEGIN SELECT RAISE(ABORT, 'jammed'); END")
    r = worker.get("/cdn-cgi/local/scheduled?" + urllib.parse.urlencode({"cron": "0 3 * * *", "time": str((T + 2 * 86400) * 1000), "format": "json"}))
    ok("a small job that fails is reported, and doesn't cost the night its export", r.json.get("outcome") == "exception" and manifests(f"{there}/v3") == was + 1, (r, was))
    worker.stop(); worker = None

    # --- the photos: their bytes are vUpload's, from a backup of another moment ---
    ids = {r[0]: r[1] for r in db(f"{there}/v3").execute("SELECT id, file_id FROM photos_slideshowphoto")}
    fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), VUpload); threading.Thread(target=fake.serve_forever, daemon=True).start()
    VUpload.files = {ids[400]: {"id": ids[400], "status": "ready", "owner": "household:200"}}
    worker = start(f"{there}/v3", dev="1", vupload_fake=f"http://127.0.0.1:{fake.server_address[1]}")
    r = ops("check-photos")
    ok("check-photos names the photo whose file vUpload hasn't got", r.returncode == 1 and '"photo_id": 401' in r.stdout and '"photo_id": 400' not in r.stdout, r.stdout + r.stderr)
    VUpload.files[ids[401]] = {"id": ids[401], "status": "ready", "owner": "household:200"}
    r = ops("check-photos"); ok("and is satisfied when all are there", r.returncode == 0 and '"photos": 2' in r.stdout, r.stdout + r.stderr)
finally:
    if worker: worker.stop()
    if idp: idp.close()
    if fake: fake.shutdown()
    if pg_started: run([f"{pb}/pg_ctl", "-D", pgdata, "stop", "-m", "immediate"], cwd=work)
    shutil.rmtree(work, ignore_errors=True)

if failed: print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nALL RESTORE CHECKS PASSED")
