"""vHub closed check inside D1 writes: one atomic batch of guard triggers (list from sqlite_master)
on close, dropped on reopen; held requests between the Worker check and their write answer 503
with Retry-After and change no table; close under 20 concurrent writers freezes state; retries after
reopen succeed once; R2/triggers/back notes."""
import glob, hashlib, json, os, re, shutil, signal, sqlite3, subprocess, sys, threading, time, urllib.parse, uuid
HERE = os.path.dirname(os.path.abspath(__file__)); WORKER = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from check_support import Server, Client, wait_memory, R

PYTHON = sys.executable
TOKEN = "E" * 43
failed = []
def ok(name, cond, more=""):
    if cond: print("PASS " + name, flush=True)
    else: failed.append(name); print("FAIL " + name + ": " + str(more)[:1800], flush=True)

SEED = f"""
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES
 (1, '', 'aaron', 'aaron@example.com', 'Aaron', '', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at, fahrenheit) VALUES
 (1, 'CPU', 'cpu', 'America/Denver', 4, '[]', '2026-01-01T00:00:00+00:00', 1);
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, sort_order) VALUES
 (1, 1, 1, 'Aaron', '#0F766E', 'admin', 0);
INSERT INTO django_session (session_key, session_data, expire_date) VALUES
 ('{hashlib.sha256(TOKEN.encode()).hexdigest()}', '{{"user_id":1}}', '2099-01-01T00:00:00+00:00');
INSERT INTO boards_board (id, household_id, title, revision, updated_at, sort_order) VALUES
 (1, 1, 'Board', 0, '2026-01-01T00:00:00+00:00', 0);
INSERT INTO pair_failures (user_id, failures, expires_at) VALUES (1, 1, '2026-01-01T00:00:00+00:00');
INSERT INTO vhub_move_state (id, status, run, manifest_hash, tables_json, detail, updated_at) VALUES (1, 'open', 'test', '', '[]', '', '2026-01-01T00:00:00+00:00');
"""

def stroke(sid=None):
    return {"id": str(sid or uuid.uuid4()), "p": [10, 10, 200, 120, 400, 300], "c": "ink", "w": "pen"}

def main():
    wait_memory()
    port = int(os.environ.get("VHUB_CLOSE_LOCK_PORT", "8886"))
    worker = Server(port=port, seed_sql=SEED, hold=True, loader_token="loadtok")
    try:
        dfile = [f for f in glob.glob(os.path.join(worker.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f][0]
        def db(sql, params=()):
            c = sqlite3.connect(dfile, timeout=30)
            try: c.execute(sql, params); c.commit()
            finally: c.close()
        def rows(sql, params=()):
            c = sqlite3.connect(dfile, timeout=30); c.row_factory = sqlite3.Row
            try: return [dict(r) for r in c.execute(sql, params).fetchall()]
            finally: c.close()
        def one(sql, params=()):
            r = rows(sql, params); return list(r[0].values())[0] if r else None
        def snapshot():
            c = sqlite3.connect(dfile, timeout=30); c.row_factory = sqlite3.Row
            try:
                tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_cf_%' AND name NOT LIKE 'd1_%' ORDER BY name")]
                out = {}
                for t in tables:
                    rs = c.execute('SELECT * FROM "' + t + '"').fetchall()
                    out[t] = sorted(json.dumps({k: r[k] for k in r.keys()}, sort_keys=True, default=str) for r in rs)
                trigs = sorted(r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' ORDER BY name"))
                return json.dumps({"tables": out, "triggers": trigs}, sort_keys=True)
            finally: c.close()
        def triggers(): return [r["name"] for r in rows("SELECT name FROM sqlite_master WHERE type='trigger' ORDER BY name")]
        def guard_triggers(): return [r["name"] for r in rows("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE '_vhub_closed_%' ORDER BY name")]
        def close():
            return subprocess.run([PYTHON, "move/close.py", "--url", worker.main], cwd=WORKER,
                                  env={**os.environ, "LOADER_TOKEN": "loadtok"}, capture_output=True, text=True, timeout=60)
        def reopen():
            return subprocess.run([PYTHON, "move/reopen.py", "--url", worker.main], cwd=WORKER,
                                  env={**os.environ, "LOADER_TOKEN": "loadtok"}, capture_output=True, text=True, timeout=60)
        def control(path, **params):
            q = ("?" + urllib.parse.urlencode(params)) if params else ""
            r = worker.request("POST", path + q)
            if r.status != 200: raise AssertionError(("control", path, r.status, r.body))
            return r
        def arm(pattern, all_=False):
            control("/__test/hold", pattern=pattern, **( {"all": "1"} if all_ else {} ))
        def hold_status():
            return worker.request("GET", "/__test/hold/status").json
        def wait_arrived(n=1, timeout=20):
            end = time.time() + timeout
            while time.time() < end:
                if hold_status().get("arrived", 0) >= n: return True
                time.sleep(0.02)
            return False
        def release(): control("/__test/hold/release")
        def thread(fn):
            box = {}
            def run():
                try: box["r"] = fn()
                except Exception as e: box["err"] = repr(e)
            t = threading.Thread(target=run, daemon=True); t.start(); return t, box
        def closed_response(r):
            return r is not None and r.status == 503 and (r.header("retry-after") or "").isdigit() and "vHub is being moved" in r.body
        admin = Client(worker); admin.jar[(f"127.0.0.1:{port}", "/", "sessionid")] = TOKEN
        page = admin.get("/hub/board/")
        assert page.status == 200, (page.status, page.body[:200])
        csrf = admin.csrf(); cookie = admin.cookie_header()
        def stroke_post(st):
            body = urllib.parse.urlencode({"stroke": json.dumps(st), "csrfmiddlewaretoken": csrf})
            return worker.request("POST", "/hub/board/strokes", body=body, headers={
                "content-type": "application/x-www-form-urlencoded", "origin": worker.main,
                "sec-fetch-site": "same-origin", "x-csrftoken": csrf, "cookie": cookie,
            })
        def activate_post(code, name="Kitchen"):
            body = urllib.parse.urlencode({"code": code, "name": name, "op": "approve", "csrfmiddlewaretoken": csrf})
            return worker.request("POST", "/activate/", body=body, headers={
                "content-type": "application/x-www-form-urlencoded", "origin": worker.main,
                "sec-fetch-site": "same-origin", "x-csrftoken": csrf, "cookie": cookie,
            })
        def scheduled():
            return worker.request("POST", "/_dev/scheduled", body="{}", headers={"content-type": "application/json"})

        # Atomic close/reopen triggers, including a table added later.
        base_triggers = triggers()
        db("CREATE TABLE later_added (id INTEGER PRIMARY KEY, note TEXT)")
        rc = close()
        closed_status = rows("SELECT status FROM vhub_move_state WHERE id=1")[0]["status"]
        tables = [r["name"] for r in rows("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_cf_%' AND name NOT LIKE 'd1_%' AND name <> 'vhub_move_state'")]
        ours = guard_triggers()
        ok("close succeeds and guards every table including later_added in one batch", rc.returncode == 0 and "closed: status=closed" in rc.stdout and closed_status == "closed" and len(ours) == 3 * len(tables) and any(t.endswith("_later_added") for t in ours), (rc.returncode, rc.stdout, rc.stderr, len(ours), len(tables)))
        ok("existing triggers remain after close", set(base_triggers).issubset(set(triggers())), (len(base_triggers), len(triggers())))
        blocked = []
        for stmt in ["INSERT INTO later_added (note) VALUES ('x')", "UPDATE boards_board SET revision=99", "DELETE FROM pair_failures"]:
            try: db(stmt); blocked.append(False)
            except sqlite3.IntegrityError as e: blocked.append("app is closed" in str(e))
            except Exception: blocked.append(False)
        ok("BEFORE INSERT/UPDATE/DELETE triggers abort with 'app is closed'", blocked == [True, True, True], blocked)
        rc2 = close()
        ok("repeating close after a lost answer is harmless and keeps markers/triggers", rc2.returncode == 0 and "already closed" in rc2.stdout and rows("SELECT status FROM vhub_move_state")[0]["status"] == "closed" and len(guard_triggers()) == 3 * len(tables), (rc2.returncode, rc2.stdout, rc2.stderr))
        ro = reopen()
        ok("reopen clears only guard triggers and opens the app", ro.returncode == 0 and "reopened: status=open" in ro.stdout and triggers() == base_triggers and rows("SELECT status FROM vhub_move_state")[0]["status"] == "open", (ro.returncode, ro.stdout, ro.stderr, triggers(), base_triggers))
        ro2 = reopen()
        ok("repeating reopen after a lost answer is harmless", ro2.returncode == 0 and "already open" in ro2.stdout and triggers() == base_triggers, (ro2.returncode, ro2.stdout, ro2.stderr))
        db("DROP TABLE later_added")

        # 1. Normal save (board stroke) held after Worker check, close, release -> 503, no row.
        st1 = stroke()
        arm("INSERT INTO boards_stroke")
        t, box = thread(lambda: stroke_post(st1))
        ok("board stroke paused after check before insert", wait_arrived(1), hold_status())
        c = close(); ok("close while board stroke held succeeds", c.returncode == 0 and "closed: status=closed" in c.stdout, c.stdout + c.stderr)
        frozen = snapshot()
        release(); t.join(15)
        r = box.get("r")
        ok("held board stroke answers 503 closed with Retry-After", closed_response(r), (r and r.status, r and r.header("retry-after"), r and r.body[:160]))
        ok("held board stroke changed no table or trigger after close", snapshot() == frozen)
        ok("held board stroke wrote no stroke row", not rows("SELECT 1 FROM boards_stroke WHERE client_id=?", (st1["id"],)))
        ro = reopen(); ok("reopen after held stroke succeeds", ro.returncode == 0 and not guard_triggers(), ro.stdout + ro.stderr)
        r2 = stroke_post(st1)
        ok("board stroke retry after reopen succeeds once", r2.status == 200 and r2.json == {"rev": 1} and len(rows("SELECT 1 FROM boards_stroke WHERE client_id=?", (st1["id"],))) == 1, (r2.status, r2.body[:160]))

        # 2. Token write (pairing approval inserts device + token hash) held, close, release -> 503, no device.
        shell = Client(worker); pr = shell.get("/pair/")
        m = re.search(r'class="pair-code"[^>]*>([A-Z0-9-]{9})</p>', pr.body)
        assert pr.status == 200 and m, (pr.status, pr.body[:300])
        code = m.group(1)
        assert len(rows("SELECT 1 FROM devices_pairingrequest WHERE user_code=?", (code,))) == 1
        arm("INSERT INTO devices_hubdevice")
        t, box = thread(lambda: activate_post(code, "Kitchen Locked"))
        ok("pairing approval paused after check before device write", wait_arrived(1), hold_status())
        c = close(); ok("close while pairing approval held succeeds", c.returncode == 0 and "closed: status=closed" in c.stdout, c.stdout + c.stderr)
        frozen = snapshot()
        release(); t.join(15)
        r = box.get("r")
        ok("held pairing approval answers 503 closed with Retry-After", closed_response(r), (r and r.status, r and r.header("retry-after"), r and r.body[:160]))
        ok("held pairing approval changed no table or trigger after close", snapshot() == frozen)
        ok("held pairing approval created no device and left request pending", not rows("SELECT 1 FROM devices_hubdevice") and rows("SELECT status FROM devices_pairingrequest WHERE user_code=?", (code,)) == [{"status": "pending"}])
        ro = reopen(); ok("reopen after held pairing approval succeeds", ro.returncode == 0 and not guard_triggers(), ro.stdout + ro.stderr)
        r2 = activate_post(code, "Kitchen Locked")
        ok("pairing approval retry after reopen succeeds once", r2.status == 302 and len(rows("SELECT 1 FROM devices_hubdevice WHERE name='Kitchen Locked'")) == 1 and rows("SELECT status FROM devices_pairingrequest WHERE user_code=?", (code,))[0]["status"] == "approved", (r2.status, r2.body[:200], rows("SELECT * FROM devices_hubdevice")))

        # 3. Scheduled job held inside tidy (batch delete of expired pair_failures), close, release -> fails.
        assert rows("SELECT 1 FROM pair_failures WHERE expires_at <= '2026-01-02'"), rows("SELECT * FROM pair_failures")
        arm("DELETE FROM pair_failures WHERE expires_at")
        t, box = thread(scheduled)
        ok("scheduled tidy paused after check before its batch delete", wait_arrived(1), hold_status())
        c = close(); ok("close while scheduled tidy held succeeds", c.returncode == 0 and "closed: status=closed" in c.stdout, c.stdout + c.stderr)
        frozen = snapshot()
        release(); t.join(20)
        r = box.get("r")
        ok("held scheduled tidy fails rather than reporting success", r is not None and r.status != 200, r and (r.status, r.body[:160]))
        ok("held scheduled tidy changed no table or trigger after close", snapshot() == frozen)
        ok("held scheduled tidy did not delete the expired row", rows("SELECT 1 FROM pair_failures WHERE expires_at <= '2026-01-02'"))
        ro = reopen(); ok("reopen after held scheduled tidy succeeds", ro.returncode == 0 and not guard_triggers(), ro.stdout + ro.stderr)
        r2 = scheduled()
        ok("scheduled tidy after reopen succeeds and deletes the expired row", r2.status == 200 and not rows("SELECT 1 FROM pair_failures WHERE expires_at <= '2026-01-02'"), (r2.status, r2.body[:200], rows("SELECT * FROM pair_failures")))

        # 4. Close under load: 20 writers completed a first wave, a second 20 are held in flight.
        N = 20
        base_strokes = len(rows("SELECT 1 FROM boards_stroke"))
        first = [stroke() for _ in range(N)]
        th1 = [thread(lambda s=s: stroke_post(s)) for s in first]
        for t, b in th1: t.join(15)
        ok("first wave of 20 board writers all succeeded", all(b.get("r") and b.get("r").status == 200 for t, b in th1) and len(rows("SELECT 1 FROM boards_stroke")) == base_strokes + N, [(t.is_alive(), b.get("r") and b.get("r").status, b.get("err")) for t, b in th1])
        arm("INSERT INTO boards_stroke", all_=True)
        second = [stroke() for _ in range(N)]
        th2 = [thread(lambda s=s: stroke_post(s)) for s in second]
        ok("second wave of 20 writers paused after check before write", wait_arrived(N, 25), hold_status())
        c = close(); ok("close during 20-writer load succeeds", c.returncode == 0 and "closed: status=closed" in c.stdout, c.stdout + c.stderr)
        frozen = snapshot()
        release()
        for t, b in th2: t.join(20)
        ok("close under load: all 20 blocked writers answer 503 closed with Retry-After", all(closed_response(b.get("r")) for t, b in th2) and all(not t.is_alive() for t, b in th2), ([(b.get("r") and b.get("r").status) for t, b in th2], [b.get("err") for t, b in th2 if b.get("err")]))
        ok("close under load: state after all writers finished is byte for byte the same", snapshot() == frozen)
        ok("close under load: every successful write is in the closed state and no blocked write is",
           all(len(rows("SELECT 1 FROM boards_stroke WHERE client_id=?", (s["id"],))) == 1 for s in first) and all(not rows("SELECT 1 FROM boards_stroke WHERE client_id=?", (s["id"],)) for s in second))
        ro = reopen(); ok("reopen after load succeeds", ro.returncode == 0 and not guard_triggers(), ro.stdout + ro.stderr)
        retries = [stroke_post(s) for s in second]
        ok("all 20 blocked writes retried cleanly once after reopen, no duplicates",
           all(r.status == 200 for r in retries) and all(len(rows("SELECT 1 FROM boards_stroke WHERE client_id=?", (s["id"],))) == 1 for s in first + second) and len(rows("SELECT 1 FROM boards_stroke")) == base_strokes + 2 * N,
           ([r.status for r in retries], len(rows("SELECT 1 FROM boards_stroke"))))
    finally:
        worker.stop(); shutil.rmtree(worker.state, ignore_errors=True)
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print("\nALL VHUB CLOSE LOCK CHECKS PASSED")

if __name__ == "__main__":
    main()
