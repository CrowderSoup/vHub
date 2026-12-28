"""How long vHub is closed during a move, with a real family's size: 5 years by default (STROKES, PHOTOS), and D1 as slow as at
Cloudflare (D1_MS, 35 by default; the trial of 2026-12-27 saw some tens) and the laptop as far away (LAPTOP_MS). Counts D1 calls: they are the time, and the simulator
hides them. Also that verify names a missing, an extra and a changed row."""
import glob, http.server, json, os, re, shutil, sqlite3, sys, tempfile, threading, time
from pathlib import Path
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); APP = os.path.dirname(ROOT); sys.path.insert(0, HERE)
from local import Server
from move_tools import run, seed_program, postgres_bin
STROKES, PHOTOS, D1_MS, LAPTOP_MS = (int(os.environ.get(k, v)) for k, v in (("STROKES", 3000), ("PHOTOS", 300), ("D1_MS", 35), ("LAPTOP_MS", 180)))
PYTHON = os.path.join(APP, ".venv/bin/python"); PG, PORT = int(os.environ.get("VHUB_CLOSED_PG_PORT", 55453)), int(os.environ.get("VHUB_CLOSED_PORT", 8970))
failed = []
def ok(name, good, more=""):
    if good: print("PASS", name, flush=True)
    else: failed.append(name); print("FAIL", name, str(more)[:1200], flush=True)

class VUpload(http.server.BaseHTTPRequestHandler):
    owner = {}
    def log_message(self, *a): pass
    def do_GET(self):
        time.sleep(0.06); id = self.path.rsplit("/", 1)[-1]; body = json.dumps({"id": id, "status": "ready", "owner": self.owner.get(id, "")}).encode()
        self.send_response(200); self.send_header("content-length", str(len(body))); self.end_headers(); self.wfile.write(body)

work = tempfile.mkdtemp(prefix="vhub-closed-", dir="/tmp/opencode"); pb = postgres_bin(); data = f"{work}/data"; worker = None; started = False
fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), VUpload); threading.Thread(target=fake.serve_forever, daemon=True).start()
try:
    url = f"postgresql://postgres@127.0.0.1:{PG}/vhubtest"
    for cmd in ([f"{pb}/initdb", "-D", data, "-A", "trust", "-U", "postgres", "--no-locale", "-E", "UTF8"], [f"{pb}/pg_ctl", "-D", data, "-l", f"{work}/pg.log", "-w", "-o", f"-p {PG} -k {work}", "start"], [f"{pb}/createdb", "-h", work, "-p", str(PG), "-U", "postgres", "vhubtest"]):
        r = run(cmd, cwd=work); assert r.returncode == 0, r.stderr; started = started or "start" in cmd
    env = {"DATABASE_URL": url, "DJANGO_SETTINGS_MODULE": "config.settings", "LOADER_TOKEN": "loadtok"}
    r = run([PYTHON, "manage.py", "migrate", "--noinput"], env=env, cwd=APP); assert r.returncode == 0, r.stderr
    Path(work, "seed.py").write_text(seed_program()); r = run([PYTHON, f"{work}/seed.py"], env=env); assert r.returncode == 0, r.stderr
    more = f"""
        INSERT INTO boards_stroke SELECT (json_populate_record(s, json_build_object('id', 100000 + n, 'client_id', gen_random_uuid(), 'rev', 100 + n,
            'points', (SELECT json_agg(((n * 7 + i * 13) % 1900)) FROM generate_series(1, 80) i)))).* FROM boards_stroke s, generate_series(1, {STROKES}) n WHERE s.id = (SELECT MIN(id) FROM boards_stroke);
        INSERT INTO photos_slideshowphoto SELECT (json_populate_record(p, json_build_object('id', 100000 + n, 'file_id', gen_random_uuid()))).* FROM photos_slideshowphoto p, generate_series(1, {PHOTOS}) n WHERE p.id = (SELECT MIN(id) FROM photos_slideshowphoto);
        UPDATE boards_board SET revision = 200000;
        SELECT setval('boards_stroke_id_seq', 200000), setval('photos_slideshowphoto_id_seq', 200000);"""
    r = run([f"{pb}/psql", "-h", work, "-p", str(PG), "-U", "postgres", "vhubtest", "-v", "ON_ERROR_STOP=1", "-c", more]); assert r.returncode == 0, r.stderr
    worker = Server(port=PORT, state=f"{work}/state" if not os.makedirs(f"{work}/state") else "", loader_token="loadtok", vupload_fake=f"http://127.0.0.1:{fake.server_address[1]}", extra={"d1-delay": str(D1_MS), "answer-delay": str(LAPTOP_MS)})
    Path(work, "map.json").write_text(json.dumps({"issuer": "https://id.example", "accounts": [{"account_id": 100, "sub": "a"}, {"account_id": 101, "sub": "b"}, {"account_id": 102, "unlinked": True}, {"account_id": 103, "unlinked": True}]}))
    took, asked = {}, {}
    def closed(name, *cmd):
        worker.get("/__d1"); t = time.time(); r = run([PYTHON, f"move/{name}.py", *cmd], env=env); took[name] = time.time() - t; asked[name] = worker.get("/__d1").json; return r
    tool = ["--url", worker.main, "--dump", f"{work}/dump", "--run", "one"]
    r = closed("export", "--out", f"{work}/dump"); assert r.returncode == 0, r.stderr
    total = json.loads(Path(work, "dump/manifest.json").read_text()); total = sum(t["count"] for t in total["tables"])
    r = closed("load", *tool, "--mapping", f"{work}/map.json", "--no-verify"); assert r.returncode == 0, r.stdout + r.stderr
    ok(f"loading {total} rows asks D1 at most 4 times for each step of 250 rows", asked["load"] <= total / 250 * 4 + 120, asked)

    db = sqlite3.connect(next(f for f in glob.glob(f"{work}/state/d1/**/*.sqlite", recursive=True) if "metadata" not in f), timeout=20, isolation_level=None)
    board = db.execute("SELECT revision, updated_at, id FROM boards_board").fetchone()
    def broken(sql, back):
        db.execute(sql); r = run([PYTHON, "move/verify.py", *tool, "--no-open"], env=env); db.execute(back); db.execute("UPDATE boards_board SET revision = ?, updated_at = ? WHERE id = ?", board); return r.stderr  # a trigger counts changed strokes
    keep = "CREATE TABLE IF NOT EXISTS zz_keep AS SELECT * FROM boards_stroke WHERE id IN (100007, 100008)"
    db.execute(keep)
    x = broken("DELETE FROM boards_stroke WHERE id = 100007", "INSERT INTO boards_stroke SELECT * FROM zz_keep WHERE id = 100007"); ok("a missing row is found and named", '"missing": ["100007"]' in x, x)
    x = broken("INSERT INTO boards_stroke (id, board_id, client_id, points, color, width, rev, deleted_rev, deleted_at, clear_batch, created_at, member_id, device_id) SELECT 999999, board_id, 'other', points, color, width, 999999, deleted_rev, deleted_at, clear_batch, created_at, member_id, device_id FROM zz_keep WHERE id = 100007", "DELETE FROM boards_stroke WHERE id = 999999"); ok("an extra row is found and named", '"extra": ["999999"]' in x, x)
    x = broken("UPDATE boards_stroke SET color = 'danger' WHERE id = 100008", "UPDATE boards_stroke SET color = (SELECT color FROM zz_keep WHERE id = 100008) WHERE id = 100008"); ok("a changed row is found and named", '"changed": ["100008"]' in x, x)
    x = broken("UPDATE boards_stroke SET id = 999999 WHERE id = 100007", "UPDATE boards_stroke SET id = 100007 WHERE id = 999999"); ok("and one missing with one extra, so that the counts are the same", '"missing": ["100007"]' in x and '"extra": ["999999"]' in x, x)
    db.execute("DROP TABLE zz_keep"); VUpload.owner = {f: f"household:{h}" for f, h in db.execute("SELECT file_id, household_id FROM photos_slideshowphoto")}; db.close()

    r = closed("verify", *tool); ok("verify and open succeed", r.returncode == 0 and "opened" in r.stdout, r.stdout + r.stderr)
    ok(f"verify and open ask D1 at most once for each 200 rows, and 15 times a table", asked["verify"] <= total / 200 + 15 * 14, asked)
    # The rest of port/CUTOVER.md, in its order: the export of step 6, and the way back.
    out = list(took); door = ["--url", worker.main]
    s3 = {"R2_ENDPOINT": f"{worker.main}/cdn-cgi/local/r2/s3", "R2_ACCESS_KEY_ID": "test-access", "R2_SECRET_ACCESS_KEY": "test-secret"}; env.update(s3)
    timer = threading.Timer(4, lambda: worker.request("POST", "/_dev/scheduled", body={"cron": "* * * * *"})); timer.start()
    r = closed("export_now", *door, "--bucket", "vhub-files"); timer.join(); ok("step 6: an export right after opening", r.returncode == 0 and "export ok: vhub" in r.stdout, r.stdout + r.stderr)
    for name, args, says in (("close", [], "closed: status=closed"), ("back", [], ""), ("back", ["--apply"], ""), ("reopen", [], "")):
        r = closed(name, *door, *args); took[" ".join([name, *args])] = took[name]; ok(f"the way back: {name} {' '.join(args)}", r.returncode == 0 and says in r.stdout, r.stdout[-500:] + r.stderr)
    print("outside the closed part: " + ", ".join(f"{k} {v:.1f} s" for k, v in took.items() if k not in out)); took = {k: took[k] for k in out}
    print(f"{total} rows, {PHOTOS + 2} photos, D1 at {D1_MS} ms: CLOSED {sum(took.values()):.1f} s: " + ", ".join(f"{k} {v:.1f} s ({asked[k]} D1 calls)" for k, v in took.items()))
finally:
    if worker: worker.stop()
    fake.shutdown()
    if started: run([f"{pb}/pg_ctl", "-D", data, "stop", "-m", "immediate"], cwd=work)
    shutil.rmtree(work, ignore_errors=True)
if failed: print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nCLOSED TIME CHECKS PASSED")
