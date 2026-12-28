"""F: the operator has the nightly export made right after opening (move/export_now.py), and nobody else can."""
import glob, json, os, sqlite3, subprocess, sys, tempfile, threading, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path.insert(0, HERE)
from local import Server
failed = []
def ok(name, good, more=""):
    if good: print("PASS", name, flush=True)
    else: failed.append(name); print("FAIL", name, str(more)[:900], flush=True)

worker = Server(port=int(os.environ.get("VHUB_EXPORT_NOW_PORT", 8974)), loader_token="loadtok", export_pause="1500")
ticking = threading.Event(); stop = threading.Event()
def tick():
    while not stop.is_set():
        if ticking.is_set(): timer("* * * * *")
        time.sleep(0.3)
try:
    worker.get("/healthz"); worker.get("/login/")  # development opens itself
    db = sqlite3.connect(next(f for f in glob.glob(f"{worker.state}/d1/**/*.sqlite", recursive=True) if "metadata" not in f), timeout=20, isolation_level=None)
    s3 = f"{worker.main}/cdn-cgi/local/r2/s3"
    env = {**os.environ, "R2_ENDPOINT": s3, "R2_ACCESS_KEY_ID": "test-access", "R2_SECRET_ACCESS_KEY": "test-secret", "LOADER_TOKEN": "loadtok"}
    def timer(cron): return worker.request("POST", "/_dev/scheduled", body={"cron": cron})
    def call(action="ask", key="loadtok", method="POST"): return worker.request(method, "/_load/export_now", body={"action": action} if method == "POST" else None, headers={"x-loader-token": key} if key is not None else {})
    def job(): return db.execute("SELECT asked, state FROM vhub_export_job").fetchone()
    def command(**more): return subprocess.run([sys.executable, "move/export_now.py", "--url", worker.main, "--bucket", "vhub-files"], cwd=ROOT, env={**env, **more}, capture_output=True, text=True, timeout=120)
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(ROOT)), "vSuite-blood/common/backup"))
    from s3 import ReadOnlyS3
    def runs(): return {o["key"].split("/")[1] for o in ReadOnlyS3(s3, "test-access", "test-secret").list_all("vhub-files", "exports/") if o["key"].endswith("manifest.json")}
    threading.Thread(target=tick, daemon=True).start()

    x = [call(key=None), call(key=""), call(key="wrong"), call("state", key="wrong")]
    ok("without the key and with a wrong one: 404, and nothing is asked", all(r.status == 404 for r in x) and job() is None, [r.status for r in x])
    x = call(method="GET"); ok("only POST", x.status == 405, x.status)
    x = command(LOADER_TOKEN="wrong"); ok("the command says so with a wrong key", x.returncode != 0 and "HTTP 404" in x.stderr, x.stderr)
    timer("* * * * *"); ok("the minute timer makes none by itself", not runs())
    db.execute("UPDATE vhub_move_state SET status = 'loaded'"); x = call(); ok("refused while the app isn't open", x.status == 409 and "isn't open" in x.body and job() is None, x.body)
    db.execute("UPDATE vhub_move_state SET status = 'open'")

    t = time.time(); x = call(); ok("with the key it answers at once, and only that it was asked", x.status == 202 and x.json == {"ok": True, "state": "asked", "error": ""} and time.time() - t < 1, x.body)
    asked = threading.Thread(target=timer, args=("* * * * *",)); asked.start()
    while job()[1] != "running": time.sleep(0.02)
    x = call(); ok("while one is running: 409", x.status == 409 and "running" in x.body and call("state").json["state"] == "running", x.body)
    nightly = timer("0 3 * * *"); busy = job()[1]; asked.join()
    ok("and the night's timer doesn't start a second one beside it", nightly.status == 200 and busy == "running" and len(runs()) == 1 and call("state").json["state"] == "done", (nightly.status, busy, runs()))

    db.execute("ALTER TABLE vhub_export_snapshot_rows RENAME TO away"); ticking.set()
    x = command(); ok("the command tells of an export that fails", x.returncode != 0 and "the export failed" in x.stderr and job() == (0, "failed") and len(runs()) == 1, (x.stdout, x.stderr))
    db.execute("ALTER TABLE away RENAME TO vhub_export_snapshot_rows")
    x = command(); ok("after a failed one the next works, is published and passes check_export.py", x.returncode == 0 and "export ok: vhub run=" in x.stdout and len(runs()) == 2, (x.stdout, x.stderr))
    ticking.clear(); time.sleep(0.5)
    db.execute("UPDATE vhub_export_job SET state = 'running', started_ms = ?", (int(time.time() * 1000) - 17 * 60000,))
    ok("one that was cut off is taken over after 16 minutes", call().status == 202 and timer("* * * * *").status == 200 and job() == (0, "done") and len(runs()) == 3, job())
finally: stop.set(); worker.stop()
if failed: print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nEXPORT NOW CHECKS PASSED")
