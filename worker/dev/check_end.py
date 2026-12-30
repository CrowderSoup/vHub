"""S11 A/B checks: reuse the made-up Postgres rehearsal fixture, export, load into D1 in
repeatable steps, verify row-by-row, open the gate, paired screen at old address, mapping
coverage, corruption refusal, interrupted resume, and nightly backup restoration."""
import datetime as dt, glob, hashlib, hmac, http.client, json, os, shutil, signal, sqlite3, subprocess, sys, tempfile, time, urllib.parse, uuid
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); APP = os.path.dirname(ROOT); CROWDER = os.path.dirname(APP)
COMMON_CHECK = os.path.join(CROWDER, "vSuite-blood", "common", "backup", "check_export.py")
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(CROWDER, "vSuite-blood", "common", "dev"))
from local import Server, Client
PYTHON = os.path.join(APP, ".venv/bin/python")
failed = []
def ok(name, cond, more=""):
    if cond: print("PASS", name)
    else: failed.append(name); print("FAIL", name, str(more)[:1600])

def pgb():
    for pat in [os.path.expanduser("~/.local/share/mise/installs/postgres/*/bin/initdb"), "/usr/lib/postgresql/*/bin/initdb"]:
        hits = sorted(glob.glob(pat))
        if hits: return os.path.dirname(hits[-1])
    return None

PG_PORT = int(os.environ.get("VHUB_END_PG_PORT", "55433"))
VUP_PORT = int(os.environ.get("VHUB_END_VUP_PORT", "8843"))
FID1 = "11111111-2222-4333-8444-555555555555"
FID2 = "deadbeefdeadbeefdeadbeefdeadbeef"
VUP_FILES = {}
VUP_GETS = []
W_PORT = int(os.environ.get("VHUB_END_PORT", "8840"))
I_PORT = int(os.environ.get("VHUB_END_IDP_PORT", "8841"))
WORK = tempfile.mkdtemp(prefix="vhub-end-", dir="/tmp/opencode")
pgdata = os.path.join(WORK, "pg")
dump = os.path.join(WORK, "dump")
backup = os.path.join(WORK, "backup")
tokfile = os.path.join(WORK, "loader.token")
exptokfile = os.path.join(WORK, "export.token")
Path(tokfile).write_text("loadtok\n")
Path(exptokfile).write_text("exptok\n")
pg_started = False
worker = None
idp = None

def run(cmd, env=None, cwd=APP, timeout=180):
    return subprocess.run(cmd, env={**os.environ, **(env or {})}, cwd=cwd, capture_output=True, text=True, timeout=timeout)

def psql_run(sql, dburl, pb):
    r = run([os.path.join(pb, "psql"), dburl, "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql], timeout=60)
    if r.returncode != 0: raise RuntimeError("psql failed: " + (r.stderr or r.stdout))
    return (r.stdout or "").strip()

def db_rows(server, sql, params=()):
    f = [x for x in glob.glob(os.path.join(server.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in x][0]
    c = sqlite3.connect(f, timeout=20); c.row_factory = sqlite3.Row
    try: return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally: c.close()

def db_exec(server, sql, params=()):
    f = [x for x in glob.glob(os.path.join(server.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in x][0]
    c = sqlite3.connect(f, timeout=20)
    try: c.execute(sql, params); c.commit()
    finally: c.close()

SEED = '''import os, psycopg, datetime as dt, uuid, hashlib, json
pg=psycopg.connect(os.environ["DATABASE_URL"]); cur=pg.cursor()
cur.execute("TRUNCATE users_user, socialaccount_socialaccount, account_emailaddress, django_session, households_household, households_householdmember, households_householdlist, households_householdinvite, photos_slideshowconfig, photos_slideshowphoto, devices_hubdevice, devices_pairingrequest, boards_board, boards_stroke, calendars_calendarsource RESTART IDENTITY CASCADE")
cur.execute("""INSERT INTO users_user (id,password,last_login,is_superuser,username,first_name,last_name,email,is_staff,is_active,date_joined) VALUES
 (100,'pbkdf2_sha256$old','2026-12-01T10:00:00.123456+00:00',true,'admin','Ada','Admin','admin@example.com',true,true,'2025-01-02T03:04:05.000006+00:00'),
 (101,'!unusable','2026-12-02T10:00:00+00:00',false,'member','Mia','Member','member@example.com',false,true,'2025-01-03T03:04:05+00:00'),
 (102,'!unusable',NULL,false,'kid','Kai','Kid\u2028Two\u0085Three','kid@example.com',false,true,'2025-01-04T03:04:05+00:00'),
 (103,'!unusable',NULL,false,'outsider','Owen','Outsider','outsider@example.com',false,true,'2025-01-05T03:04:05+00:00')""")
cur.execute("INSERT INTO users_user (password,is_superuser,username,first_name,last_name,email,is_staff,is_active,date_joined) VALUES ('x',false,'tmp-deleted','Tmp','Deleted','tmp@example.com',false,true,now()) RETURNING id")
cur.execute("DELETE FROM users_user WHERE username='tmp-deleted'")
cur.execute("INSERT INTO socialaccount_socialaccount (id,provider,uid,last_login,date_joined,extra_data,user_id) VALUES (20,'pocketid','pocket-old-admin','2026-01-01T00:00:00+00:00','2025-01-01T00:00:00+00:00','{\\"userinfo\\": {\\"email\\": \\"admin@example.com\\"}}',100)")
cur.execute("INSERT INTO account_emailaddress (email,verified,\\"primary\\",user_id) VALUES ('admin@example.com',true,true,100) RETURNING id")
cur.execute("DELETE FROM account_emailaddress")
cur.execute("INSERT INTO django_session (session_key,session_data,expire_date) VALUES ('oldsessionkey123','eyJ1c2VyX2lkIjoxMDB9','2030-01-01T00:00:00+00:00')")
cur.execute("""INSERT INTO households_household (id,name,slug,timezone,vtodo_workspace_id,vtodo_chore_project_ids,created_at,fahrenheit,latitude,longitude,place_name) VALUES
 (200,'Secret Family','secret-family','America/Denver',4,'[1, 2]'::jsonb,'2025-02-01T12:00:00.500000+00:00',false,39.7392,-104.9903,'Denver')""")
cur.execute("""INSERT INTO households_householdmember (id,household_id,user_id,display_name,color,role,vtodo_assignee_id,sort_order) VALUES
 (300,200,100,'Ada','#0F766E','admin',1,0),(301,200,101,'Mia','#C3722C','member',3,1),(302,200,102,'Kai','#7C5CC4','kid',4,2)""")
cur.execute("INSERT INTO households_householdmember (household_id,user_id,display_name,color,role,sort_order) VALUES (200,NULL,'Temp High','#000000','kid',9) RETURNING id")
cur.execute("DELETE FROM households_householdmember WHERE id=%s", (cur.fetchone()[0],))
uid1=str(uuid.uuid4()); uid2=str(uuid.uuid4())
cur.execute("INSERT INTO households_householdlist (id,household_id,vjournal_list_id,title_override,sort_order,is_hidden) VALUES (320,200,%s,'Groceries',0,false),(321,200,%s,'Hidden List',1,true)", (uid1, uid2))
cur.execute("""INSERT INTO households_householdinvite (id,household_id,member_id,display_name,email,role,token,invited_by_id,created_at,expires_at,emailed_at,accepted_at,accepted_by_id) VALUES
 (330,200,301,'Mia','mia@example.com','member','invite-token-abc','100','2026-12-01T00:00:00.000001+00:00','2030-01-01T00:00:00+00:00','2026-12-01T00:01:00+00:00',NULL,NULL),
 (331,200,NULL,'Old','old@example.com','member','invite-token-old',100,'2025-01-01T00:00:00+00:00','2025-01-15T00:00:00+00:00',NULL,'2025-01-02T00:00:00+00:00',101)""")
cur.execute("INSERT INTO photos_slideshowconfig (household_id,idle_after_seconds,photo_interval_seconds,night_start,night_end) VALUES (200,300,15,'21:30:00','06:15:00')")
fid1='11111111-2222-4333-8444-555555555555'; fid2='deadbeefdeadbeefdeadbeefdeadbeef'
cur.execute("""INSERT INTO photos_slideshowphoto (id,household_id,uploaded_by_id,file_id,width,height,size,is_hidden,created_at) VALUES
 (400,200,100,%s,1920,1080,123456,false,'2026-03-01T01:02:03.004005+00:00'),(401,200,101,%s,640,480,5000,true,'2026-03-02T01:02:03+00:00')""",(fid1,fid2))
rawtok='legacy-pair-token-abc'; th=hashlib.sha256(rawtok.encode()).hexdigest()
cur.execute("INSERT INTO devices_hubdevice (id,household_id,name,token_hash,approved_by_id,approved_at,last_seen_at,revoked_at) VALUES (500,200,'Kitchen',%s,100,'2025-05-01T00:00:00+00:00',NULL,NULL)", (th,))
cur.execute("INSERT INTO boards_board (id,household_id,title,revision,updated_at,sort_order) VALUES (600,200,'Board',5,'2026-04-01T00:00:00.000123+00:00',0)")
c1,c2,c3=[str(uuid.uuid4()) for _ in range(3)]
cur.execute("""INSERT INTO boards_stroke (id,board_id,client_id,points,color,width,rev,deleted_rev,deleted_at,clear_batch,created_at,member_id,device_id) VALUES
 (700,600,%s,'[10, 20, 30, 40]'::jsonb,'ink','pen',1,NULL,NULL,NULL,'2026-04-01T01:00:00+00:00',300,NULL),
 (701,600,%s,'[50,60,70,80]'::jsonb,'teal','marker',2,NULL,NULL,NULL,'2026-04-01T02:00:00+00:00',NULL,500),
 (702,600,%s,'[90,100,110,120]'::jsonb,'danger','pen',3,3,'2026-04-02T00:00:00+00:00',%s,'2026-04-01T03:00:00+00:00',300,NULL)""",(c1,c2,c3,str(uuid.uuid4())))
cur.execute("INSERT INTO calendars_calendarsource (id,household_id,name,url,member_id,created_at) VALUES (800,200,'Family','https://example.invalid/secret/feed.ics',300,'2026-05-01T00:00:00+00:00')")
for table, val in [("users_user",150),("socialaccount_socialaccount",20),("account_emailaddress",77),("households_household",200),("households_householdmember",303),("households_householdlist",321),("households_householdinvite",331),("photos_slideshowphoto",401),("devices_hubdevice",500),("boards_board",600),("boards_stroke",702),("calendars_calendarsource",800)]:
    cur.execute("SELECT setval(pg_get_serial_sequence(%s, 'id'), %s, true)", (table, val))
pg.commit()
'''

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class VupHandler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        from urllib.parse import urlsplit
        p = urlsplit(self.path).path
        if not p.startswith("/v1/files/"):
            b = b'{"error":{"code":"not_found","message":"no such endpoint"}}'
            self.send_response(404); self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b); return
        fid = p.split("/v1/files/", 1)[1]
        VUP_GETS.append((fid, self.headers.get("Authorization", "")))
        if self.headers.get("Authorization") != "Bearer dev-vupload-key":
            b = b'{"error":{"code":"unauthorized","message":"unknown app key"}}'
            self.send_response(401); self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b); return
        if fid.lower() not in VUP_FILES:
            b = b'{"error":{"code":"not_found","message":"no such file"}}'
            self.send_response(404); self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b); return
        f = dict(VUP_FILES[fid.lower()]); f.setdefault("id", fid.lower()); f.setdefault("owner", "household:200"); f.setdefault("status", "ready")
        b = json.dumps(f).encode()
        self.send_response(200); self.send_header("content-type", "application/json"); self.send_header("cache-control", "no-store"); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)

def reset_vup_good():
    VUP_FILES.clear()
    VUP_FILES[FID1] = {"id": FID1, "owner": "household:200", "status": "ready"}
    VUP_FILES[FID2.lower()] = {"id": FID2.lower(), "owner": "household:200", "status": "ready"}
    VUP_GETS.clear()

import threading
class SSEStream:
    def __init__(self, server, cookie):
        self.conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=20)
        self.conn.request("GET", "/hub/events?heartbeat_ms=200&max_ms=30000", headers={"host": f"127.0.0.1:{server.port}", "accept": "text/event-stream", "cookie": cookie})
        self.resp = self.conn.getresponse(); self.status = self.resp.status
        self.body = b""; self.lock = threading.Lock()
        self.t = threading.Thread(target=self._read, daemon=True); self.t.start()
    def _read(self):
        try:
            while True:
                c = self.resp.read1(2048)
                if not c: break
                with self.lock: self.body += c
        except Exception: pass
    def text(self):
        with self.lock: return self.body.decode("utf-8", "replace")
    def wait_for(self, pred, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            if pred(self.text()): return True
            time.sleep(0.05)
        return False
    def close(self):
        try: self.resp.close(); self.conn.close()
        except Exception: pass

class S3Client:
    def __init__(self, endpoint, bucket, access="test-access", secret="test-secret", region="auto"):
        self.endpoint = endpoint.rstrip("/"); self.bucket = bucket
        self.access, self.secret, self.region = access, secret, region
    def _enc(self, v): return urllib.parse.quote(str(v), safe="-_.~")
    def _request(self, method, key=None, body=b"", ctype=None, query=None):
        query = query or {}
        base = urllib.parse.urlsplit(self.endpoint)
        path = base.path.rstrip("/") + "/" + self._enc(self.bucket) + (("/" + "/".join(self._enc(x) for x in key.split("/"))) if key is not None else "")
        now = time.gmtime(); amz_date = time.strftime("%Y%m%dT%H%M%SZ", now); date = amz_date[:8]
        ph = hashlib.sha256(body).hexdigest()
        hdrs = {"host": base.netloc, "x-amz-content-sha256": ph, "x-amz-date": amz_date}
        if ctype: hdrs["content-type"] = ctype
        names = sorted(hdrs)
        canon_headers = "".join(f"{k}:{hdrs[k].strip()}\n" for k in names)
        pairs = sorted((self._enc(k), self._enc(v)) for k, v in query.items())
        canon_query = "&".join(f"{k}={v}" for k, v in pairs)
        signed = ";".join(names)
        canon = "\n".join([method, path, canon_query, canon_headers, signed, ph])
        scope = f"{date}/{self.region}/s3/aws4_request"
        sts = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canon.encode()).hexdigest()])
        k = hmac.new(("AWS4" + self.secret).encode(), date.encode(), hashlib.sha256).digest()
        for part in (self.region, "s3", "aws4_request"): k = hmac.new(k, part.encode(), hashlib.sha256).digest()
        sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
        hdrs["Authorization"] = f"AWS4-HMAC-SHA256 Credential={self.access}/{scope}, SignedHeaders={signed}, Signature={sig}"
        if method == "HEAD": hdrs["Content-Length"] = "0"
        target = path + (("?" + "&".join(f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}" for k, v in pairs)) if canon_query else "")
        c = http.client.HTTPConnection(base.hostname, base.port or (443 if base.scheme == "https" else 80), timeout=30)
        c.request(method, target, body=body if method not in ("GET", "HEAD") else None, headers=hdrs)
        r = c.getresponse(); raw = r.read() if method != "HEAD" else b""; st = r.status; hs = r.getheaders(); c.close()
        return S3Resp(st, hs, raw)
    def put(self, key, data, ctype="application/octet-stream"): return self._request("PUT", key, data, ctype)
    def get(self, key): return self._request("GET", key)
    def head(self, key): return self._request("HEAD", key)
    def delete(self, key): return self._request("DELETE", key)
    def list(self):
        keys = []; token = None
        while True:
            q = {"list-type": "2"}
            if token: q["continuation-token"] = token
            r = self._request("GET", None, query=q)
            if r.status != 200: raise RuntimeError(f"list {self.bucket}: {r.status} {r.body[:200]}")
            import re
            keys += [k.replace("&amp;", "&") for k in re.findall(r"<Key>(.*?)</Key>", r.body)]
            if "<IsTruncated>true</IsTruncated>" not in r.body: break
            m = re.search(r"<NextContinuationToken>(.*?)</NextContinuationToken>", r.body)
            token = m.group(1) if m else None
            if not token: break
        return keys

class S3Resp:
    def __init__(self, status, headers, raw): self.status, self.headers, self.raw = status, headers, raw
    @property
    def body(self): return self.raw.decode("utf-8", "replace")

def s3_for(server):
    return S3Client(f"http://127.0.0.1:{server.port}/cdn-cgi/local/r2/s3", "vhub-files")

def r2_env(server):
    return {"BACKUP_S3_ENDPOINT": f"http://127.0.0.1:{server.port}/cdn-cgi/local/r2/s3",
            "BACKUP_S3_REGION": "auto", "BACKUP_S3_ACCESS_KEY_ID": "test-access", "BACKUP_S3_SECRET_ACCESS_KEY": "test-secret"}

def fetch_export_root(s3, root):
    if os.path.isdir(root): shutil.rmtree(root)
    for k in s3.list():
        if not k.startswith("exports/"): continue
        dest = os.path.join(root, *k.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f: f.write(s3.get(k).raw)
    return root

def export_manifest(root):
    latest = json.load(open(os.path.join(root, "exports/latest.json")))
    manifest = json.load(open(os.path.join(root, latest["manifest"])))
    return latest, manifest

def export_table_rows(root, manifest, table):
    t = next(t for t in manifest["tables"] if t["table"] == table)
    rows = []
    for p in t["pieces"]:
        for line in open(os.path.join(root, *p["key"].split("/")), encoding="utf-8").read().split("\n"):
            if line.strip(): rows.append(json.loads(line))
    return rows

def write_mapping(path, entries, issuer="https://id.crowder.cloud"):
    Path(path).write_text(json.dumps({"issuer": issuer, "accounts": entries}, indent=2))

vup_srv = ThreadingHTTPServer(("127.0.0.1", VUP_PORT), VupHandler)
import threading as _vthr
_vthr.Thread(target=vup_srv.serve_forever, daemon=True).start()
reset_vup_good()
try:
    pb = pgb()
    if not pb: raise RuntimeError("initdb not found")
    os.makedirs(pgdata)
    r = run([os.path.join(pb, "initdb"), "-D", os.path.join(pgdata, "data"), "-A", "trust", "-U", "postgres", "--no-locale", "-E", "UTF8"], cwd=WORK, timeout=60)
    if r.returncode: raise RuntimeError(r.stderr[-1000:])
    r = run([os.path.join(pb, "pg_ctl"), "-D", os.path.join(pgdata, "data"), "-l", os.path.join(pgdata, "pg.log"), "-o", f"-p {PG_PORT} -k {pgdata}", "start"], cwd=WORK, timeout=30)
    if r.returncode: raise RuntimeError(r.stderr[-1000:])
    pg_started = True
    r = run([os.path.join(pb, "createdb"), "-h", pgdata, "-p", str(PG_PORT), "-U", "postgres", "vhubtest"], cwd=WORK, timeout=30)
    if r.returncode: raise RuntimeError(r.stderr[-1000:])
    dburl = f"postgresql://postgres@127.0.0.1:{PG_PORT}/vhubtest"
    r = run([PYTHON, "manage.py", "migrate", "--noinput"], env={"DATABASE_URL": dburl, "DJANGO_SETTINGS_MODULE": "config.settings"}, timeout=120)
    if r.returncode: raise RuntimeError(r.stderr[-2000:])
    seed_path = os.path.join(WORK, "seed.py"); open(seed_path, "w").write(SEED)
    r = run([PYTHON, seed_path], env={"DATABASE_URL": dburl}, cwd=WORK, timeout=60)
    if r.returncode: raise RuntimeError(r.stderr[-2000:])
    # Fix 2: an extra source table not on the reason list stops export; standard extra tables are allowed.
    pb_bin = pgb()
    psql_run("CREATE TABLE surprise_source (id integer PRIMARY KEY)", dburl, pb_bin)
    r = run([PYTHON, "worker/move/export.py", "--out", dump + "-bad"], env={"DATABASE_URL": dburl}, timeout=60)
    ok("2: extra source table not on the allowlist stops export", r.returncode != 0 and "unexpected tables" in (r.stdout + r.stderr) and "surprise_source" in (r.stdout + r.stderr), r.stdout + r.stderr)
    psql_run("DROP TABLE surprise_source", dburl, pb_bin)
    r = run([PYTHON, "worker/move/export.py", "--out", dump], env={"DATABASE_URL": dburl}, timeout=60)
    ok("A: Postgres export from throwaway DB succeeds", r.returncode == 0 and os.path.exists(os.path.join(dump, "manifest.json")), r.stdout + r.stderr)
    ok("2: export runs in one REPEATABLE READ snapshot and allowlists standard Django tables",
       "source snapshot isolation=repeatable read" in r.stdout and "export:" in r.stdout, r.stdout[-500:])
    man = json.loads(open(os.path.join(dump, "manifest.json")).read())
    seqs = {t["name"]: t["sequence"] for t in man["tables"]}
    ok("A: export captures sequences beyond MAX(id): highest users deleted, empty account_emailaddress",
       seqs["users_user"]["last_value"] == "150" and seqs["users_user"]["is_called"] and seqs["account_emailaddress"]["last_value"] == "77"
       and next(t for t in man["tables"] if t["name"] == "users_user")["count"] == 4
       and next(t for t in man["tables"] if t["name"] == "account_emailaddress")["count"] == 0,
       (seqs["users_user"], seqs["account_emailaddress"]))
    full_map = [
        {"account_id": 100, "sub": "sub-admin"}, {"account_id": 101, "sub": "sub-member"},
        {"account_id": 102, "unlinked": True}, {"account_id": 103, "unlinked": True},
    ]
    map_full = os.path.join(WORK, "map_full.json"); write_mapping(map_full, full_map)
    map_missing = os.path.join(WORK, "map_missing.json"); write_mapping(map_missing, full_map[:3])

    # --- Fix 1: load must identify a real closed vHub Worker before sending anything ---
    old_requests = []
    class OldHandler(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def answer(self):
            old_requests.append((self.command, self.path))
            body = b"<!doctype html><html><body>Page not found at /_load/status</body></html>"
            self.send_response(404); self.send_header("content-type", "text/html; charset=utf-8"); self.send_header("content-length", str(len(body))); self.end_headers(); self.wfile.write(body)
        def do_GET(self): self.answer()
        def do_POST(self): self.answer()
    old_srv = ThreadingHTTPServer(("127.0.0.1", 8842), OldHandler)
    import threading as _thr
    _thr.Thread(target=old_srv.serve_forever, daemon=True).start()
    r = run([PYTHON, "worker/move/load.py", "--url", "http://127.0.0.1:8842", "--dump", dump, "--mapping", map_full, "--run", "old", "--token-file", tokfile], timeout=30)
    old_srv.shutdown(); old_srv.server_close()
    ok("1: load refuses an old Django-like server before sending begin/step data",
       r.returncode != 0 and "not the new vHub Worker" in (r.stdout + r.stderr) and all(p != "/_load/begin" and not p.startswith("/_load/step") for _m, p in old_requests), (r.stderr[-500:], old_requests))
    # even if an old/impostor server answers 200 HTML, identity marker is required
    class ImpostorHandler(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            old_requests.append(("GET", self.path)); b = b"<html>old server</html>"
            self.send_response(200); self.send_header("content-type", "text/html"); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)
        def do_POST(self):
            old_requests.append(("POST", self.path)); self.send_response(404); self.end_headers()
    old_requests.clear()
    imp = ThreadingHTTPServer(("127.0.0.1", 8842), ImpostorHandler)
    _thr.Thread(target=imp.serve_forever, daemon=True).start()
    r = run([PYTHON, "worker/move/load.py", "--url", "http://127.0.0.1:8842", "--dump", dump, "--mapping", map_full, "--run", "old2", "--token-file", tokfile], timeout=30)
    imp.shutdown(); imp.server_close()
    ok("1: load refuses a 200 HTML impostor before sending begin/step data",
       r.returncode != 0 and not any(m == "POST" for m, _p in old_requests), (r.stderr[-500:], old_requests))

    # --- Fix 6: loader/export tokens are never command-line arguments ---
    for script, extra in [("worker/move/load.py", ["--url", "http://127.0.0.1:9", "--dump", dump, "--mapping", map_full, "--run", "tok"]),
                          ("worker/move/verify.py", ["--url", "http://127.0.0.1:9", "--dump", dump, "--run", "run1", "--database-url", dburl]),
                          ("worker/move/nightly.py", ["--out", backup])]:
        r = run([PYTHON, script, *extra, "--token", "should-reject"], timeout=20)
        ok(f"6: {Path(script).name} rejects --token on the command line",
           r.returncode != 0 and "unrecognized arguments: --token" in (r.stderr + r.stdout), (r.returncode, r.stderr[-300:]))
    r = run([PYTHON, "worker/move/load.py", "--url", "http://127.0.0.1:9", "--dump", dump, "--mapping", map_full, "--run", "notok"],
            env={"LOADER_TOKEN": "", "LOADER_TOKEN_FILE": ""}, timeout=20)
    ok("6: load refuses with no --token-file and no LOADER_TOKEN", r.returncode != 0 and "loader token is required" in (r.stderr + r.stdout), r.stderr[-300:])

    # --- missing mapping stops the load; app gates closed; fixing and rerunning resets cleanly ---
    worker = Server(port=W_PORT, issuer="https://id.crowder.cloud", loader_token="loadtok", export_token="exptok", vupload_fake=f"http://127.0.0.1:{VUP_PORT}")
    st0 = worker.request("GET", "/_load/status", headers={"x-loader-token": "loadtok"})
    ok("1: Worker status identifies itself and the closed state", st0.status == 200 and st0.json.get("service") == "vhub-worker" and st0.json.get("open") is False, st0.body[:200])
    reset_vup_good()
    def load_cmd(mapping=map_full, extra=()):
        return run([PYTHON, "worker/move/load.py", "--url", worker.main, "--dump", dump, "--mapping", mapping, "--run", "run1", "--token-file", tokfile, "--database-url", dburl, *extra], timeout=180)
    r = load_cmd(map_missing)
    failed_json = r.stderr + r.stdout
    ok("A: an account not mentioned in the mapping stops the load and lists it",
       r.returncode != 0 and '"unmapped": [103]' in failed_json.replace('":[', '": ['), failed_json[-800:])
    r = worker.get("/hub/"); ok("A: app refuses to serve while move failed/closed", r.status == 503, (r.status, r.body[:100]))
    st = db_rows(worker, "SELECT status, detail FROM vhub_move_state")[0]
    ok("A: state is failed with unmapped detail", st["status"] == "failed" and "103" in st["detail"], st)

    # --- restartable after interruption ---
    r = load_cmd(map_full, ["--stop-after", "3"])
    ok("A: load interrupts halfway, resumable", r.returncode == 0 and "stopped halfway" in r.stdout, r.stdout + r.stderr)
    ok("A: app still closed mid-load", worker.get("/hub/").status == 503)
    steps_before = db_rows(worker, "SELECT COUNT(*) AS n FROM vhub_load_steps")[0]["n"]
    ok("A: only a few steps applied before stop", 0 < steps_before < 13, steps_before)
    r = load_cmd(map_full)
    ok("A: rerunning the same command resumes and opens", r.returncode == 0 and "load complete and opened" in r.stdout, r.stdout + r.stderr)
    steps_after = db_rows(worker, "SELECT COUNT(*) AS n FROM vhub_load_steps")[0]["n"]
    ok("A: replay did not rewrite recorded steps", steps_after > steps_before)

    # --- content moved, sessions not moved, links mapped, old address paired screen ---
    ok("A: website sessions did not move (django_session empty)", db_rows(worker, "SELECT COUNT(*) AS n FROM django_session")[0]["n"] == 0)
    ok("A: households/settings/members/hidden lists moved with ids",
       db_rows(worker, "SELECT name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, fahrenheit, latitude, longitude, place_name FROM households_household WHERE id=200")[0]
       == {"name": "Secret Family", "slug": "secret-family", "timezone": "America/Denver", "vtodo_workspace_id": 4, "vtodo_chore_project_ids": "[1,2]", "fahrenheit": 0, "latitude": 39.7392, "longitude": -104.9903, "place_name": "Denver"}
       and db_rows(worker, "SELECT id, role, display_name FROM households_householdmember ORDER BY id") == [
           {"id": 300, "role": "admin", "display_name": "Ada"}, {"id": 301, "role": "member", "display_name": "Mia"}, {"id": 302, "role": "kid", "display_name": "Kai"}]
       and db_rows(worker, "SELECT id, is_hidden, title_override FROM households_householdlist ORDER BY id") == [
           {"id": 320, "is_hidden": 0, "title_override": "Groceries"}, {"id": 321, "is_hidden": 1, "title_override": "Hidden List"}])
    invited = db_rows(worker, "SELECT id, email, token, role FROM households_householdinvite ORDER BY id")
    ok("A: invites, calendars, board strokes, photo rows and vUpload ids moved",
       [x["token"] for x in invited] == ["invite-token-abc", "invite-token-old"]
       and db_rows(worker, "SELECT id, name, url FROM calendars_calendarsource WHERE id=800")[0]["url"] == "https://example.invalid/secret/feed.ics"
       and [x["id"] for x in db_rows(worker, "SELECT id FROM boards_stroke ORDER BY id")] == [700, 701, 702]
       and db_rows(worker, "SELECT id, deleted_rev FROM boards_stroke WHERE id=702")[0]["deleted_rev"] == 3
       and [x["id"] for x in db_rows(worker, "SELECT id FROM photos_slideshowphoto ORDER BY id")] == [400, 401]
       and db_rows(worker, "SELECT file_id, is_hidden FROM photos_slideshowphoto WHERE id=401")[0] == {"file_id": "deadbeefdeadbeefdeadbeefdeadbeef", "is_hidden": 1})
    links = db_rows(worker, "SELECT provider, uid, user_id FROM socialaccount_socialaccount WHERE provider='https://id.crowder.cloud' ORDER BY user_id")
    ok("A: people linked to Antigen from mapping; unlinked accounts have no Antigen link",
       [(x["uid"], x["user_id"]) for x in links] == [("sub-admin", 100), ("sub-member", 101)]
       and db_rows(worker, "SELECT account_id, kind FROM vhub_move_account_map ORDER BY account_id") == [
           {"account_id": 100, "kind": "linked"}, {"account_id": 101, "kind": "linked"},
           {"account_id": 102, "kind": "unlinked"}, {"account_id": 103, "kind": "unlinked"}], links)
    ok("A: sequences continue from old last_value/is_called, not MAX(id)",
       db_rows(worker, "SELECT seq FROM sqlite_sequence WHERE name='users_user'")[0]["seq"] == 150
       and db_rows(worker, "SELECT seq FROM sqlite_sequence WHERE name='households_householdmember'")[0]["seq"] == 303
       and db_rows(worker, "SELECT seq FROM sqlite_sequence WHERE name='account_emailaddress'")[0]["seq"] == 77
       and db_rows(worker, "SELECT seq FROM sqlite_sequence WHERE name='boards_stroke'")[0]["seq"] == 702
       and db_rows(worker, "SELECT seq FROM sqlite_sequence WHERE name='socialaccount_socialaccount'")[0]["seq"] >= 22)
    # paired screen keeps its cookie at the old address (no redirect, hub access)
    paired = Client(worker, host="hub.crowdersoup.com")
    paired.jar[("hub.crowdersoup.com", "/", "vhub_device")] = "legacy-pair-token-abc"
    r = paired.get("/hub/")
    ok("A: paired screen with migrated token hash works at old address without redirect", r.status == 200 and r.header("location") is None, (r.status, r.header("location")))
    r = paired.get("/hub/")
    ok("A: paired screen sees the migrated household screen", r.status == 200 and "kiosk-html on-screen" in r.body and "data-theme=" in r.body, (r.status, r.body[:200]))
    cfg = db_rows(worker, "SELECT idle_after_seconds, photo_interval_seconds, night_start, night_end FROM photos_slideshowconfig WHERE household_id=200")
    ok("A: slideshow settings moved", cfg == [{"idle_after_seconds": 300, "photo_interval_seconds": 15, "night_start": "21:30:00", "night_end": "06:15:00"}], cfg)

    # --- load/open refused once app opened; loader route needs token ---
    r = load_cmd(map_full)
    ok("A: load refuses once the new app is open (no force)", r.returncode != 0 and "opened" in (r.stderr + r.stdout), r.stderr[-400:])
    r = worker.request("GET", "/_load/status")
    ok("A: loader route is 404 without its token", r.status == 404, r.status)
    r = worker.request("POST", "/_export/page", body={"table": "users_user", "offset": 0, "limit": 5}, headers={"x-export-token": "wrong"})
    ok("B: export route is 404 with wrong token", r.status == 404, r.status)

    # --- Fix 5: Worker cron writes a verified FORMAT.md export to R2, home server fetches it, restore gives next ids ---
    r = worker.request("POST", "/_dev/scheduled", body="{}", headers={"content-type": "application/json"})
    ok("5: Worker scheduled export succeeds and writes the nightly export to R2", r.status == 200 and "ok" in r.body, (r.status, r.body[:300]))
    export_main = os.path.join(WORK, "export_main")
    s3main = s3_for(worker); fetch_export_root(s3main, export_main)
    chk = subprocess.run([sys.executable, COMMON_CHECK, export_main, "--prefix", "exports/", "--app", "vhub"], capture_output=True, text=True, timeout=60)
    ok("5: export passes common check_export.py CLI following FORMAT.md", chk.returncode == 0 and "export ok: run=" in chk.stdout, (chk.returncode, chk.stdout, chk.stderr))
    latest_m, man_m = export_manifest(export_main)
    seq_rows = export_table_rows(export_main, man_m, "sequences")
    seqmap = {x["name"]: x for x in seq_rows}
    ok("5: manifest uses distinct version 2 row_digest/file_sha256/manifest_sha256 fields",
       man_m.get("version") == 2 and latest_m.get("manifest_sha256") == hashlib.sha256(open(os.path.join(export_main, latest_m["manifest"]), "rb").read()).hexdigest()
       and all("row_digest" in t and "sha256" not in t for t in man_m["tables"])
       and all("file_sha256" in p and "sha256" not in p for t in man_m["tables"] for p in t["pieces"]), man_m.get("version"))
    ok("5: export includes sequences ahead of MAX(id), including an empty table's sequence",
       seqmap.get("users_user_id_seq") == {"name": "users_user_id_seq", "last_value": 150, "is_called": True}
       and seqmap.get("account_emailaddress_id_seq") == {"name": "account_emailaddress_id_seq", "last_value": 77, "is_called": True}
       and len(seq_rows) == 13, (seqmap.get("users_user_id_seq"), seqmap.get("account_emailaddress_id_seq"), len(seq_rows)))
    ok("5: export contains every application table and rows needed for a full restore",
       set(t["table"] for t in man_m["tables"]) == set(["users_user", "socialaccount_socialaccount", "account_emailaddress", "households_household", "households_householdmember", "households_householdlist", "households_householdinvite", "photos_slideshowconfig", "photos_slideshowphoto", "devices_hubdevice", "boards_board", "boards_stroke", "calendars_calendarsource", "django_session", "devices_pairingrequest", "pair_failures", "src_cache_entries", "src_cache_generations", "src_fixture_task_overrides", "src_fixture_item_checked", "src_fixture_added_items", "vhub_move_state", "vhub_move_account_map", "sequences"]), [t["table"] for t in man_m["tables"]])
    r = run([PYTHON, "worker/move/nightly.py", "--out", backup, "--bucket", "vhub-files"], env=r2_env(worker), timeout=60)
    ok("5: home-server backup code fetches and verifies the R2 export", r.returncode == 0 and "nightly export: run=" in r.stdout, r.stdout + r.stderr)
    restored = os.path.join(WORK, "restored.sqlite")
    r = run([PYTHON, "worker/move/restore_local.py", "--dump", backup, "--check-empty-db", restored], timeout=60)
    ok("5: restore checks the export, loads every table and verifies content and sequences", r.returncode == 0 and "restore ok:" in r.stdout, r.stdout + r.stderr)
    try:
        c = sqlite3.connect(restored)
        c.execute("INSERT INTO users_user (password,username,first_name,last_name,email,is_active,date_joined) VALUES ('','restored-next','R','','restored-next@example.com',1,'2025-01-01T00:00:00+00:00')")
        next_uid = c.execute("SELECT id FROM users_user WHERE username='restored-next'").fetchone()[0]
        c.execute("INSERT INTO account_emailaddress (email,verified,\"primary\",user_id) VALUES ('restored-next@example.com',1,1,?)", (next_uid,))
        next_eid = c.execute("SELECT id FROM account_emailaddress WHERE email='restored-next@example.com'").fetchone()[0]
        c.commit(); c.close()
    except Exception as e:
        next_uid = next_eid = -1
        ok("5: restored database next id check", False, repr(e))
    ok("5: restored database hands out the next ids from source sequences (users 151, empty email 78)",
       next_uid == 151 and next_eid == 78, (next_uid, next_eid))
    worker.stop(); worker = None

    # --- verification failure: corrupt D1 row before verify -> app refuses to open ---
    worker = Server(port=W_PORT, issuer="https://id.crowder.cloud", loader_token="loadtok", export_token="exptok", vupload_fake=f"http://127.0.0.1:{VUP_PORT}")
    r = load_cmd(map_full, ["--no-verify"])
    ok("A: load without verify stops loaded and closed", r.returncode == 0 and worker.get("/hub/").status == 503, r.stdout + r.stderr)
    db_exec(worker, "UPDATE boards_stroke SET points = '[1,2]' WHERE id = 700")
    r = run([PYTHON, "worker/move/verify.py", "--url", worker.main, "--dump", dump, "--run", "run1", "--token-file", tokfile, "--database-url", dburl], timeout=120)
    ok("A: verification detects a changed row and refuses to open", r.returncode != 0 and "boards_stroke" in (r.stderr + r.stdout), r.stderr + r.stdout)
    st = db_rows(worker, "SELECT status FROM vhub_move_state")[0]["status"]
    ok("A: app remains closed after failed verification", st == "failed" and worker.get("/hub/").status == 503, st)
    r = worker.post("/_load/open", body=json.dumps({"run": "run1"}), headers={"x-loader-token": "loadtok", "content-type": "application/json"})
    ok("A: direct open is refused unless verification passed", r.status == 409, (r.status, r.body[:200]))
    worker.stop(); worker = None

    # --- Fix 2: before opening, re-export frozen Postgres and require identical hashes and sequences ---
    worker = Server(port=W_PORT, issuer="https://id.crowder.cloud", loader_token="loadtok", export_token="exptok", vupload_fake=f"http://127.0.0.1:{VUP_PORT}")
    r = load_cmd(map_full, ["--no-open"])
    ok("2: load --no-open verifies D1 and leaves the app closed", r.returncode == 0 and "open skipped" in r.stdout and worker.get("/hub/").status == 503, r.stdout + r.stderr)
    psql_run("UPDATE households_household SET name = 'Changed after dump' WHERE id = 200", dburl, pb_bin)
    r = run([PYTHON, "worker/move/verify.py", "--url", worker.main, "--dump", dump, "--run", "run1", "--token-file", tokfile, "--database-url", dburl], timeout=120)
    ok("2: a changed old-DB row stops opening before open is called",
       r.returncode != 0 and "frozen Postgres changed since the dump" in (r.stderr + r.stdout) and "households_household.rows differ" in (r.stderr + r.stdout)
       and worker.get("/hub/").status == 503, r.stderr[-600:])
    psql_run("UPDATE households_household SET name = 'Secret Family' WHERE id = 200", dburl, pb_bin)
    psql_run("SELECT setval(pg_get_serial_sequence('users_user','id'), 999, true)", dburl, pb_bin)
    r = run([PYTHON, "worker/move/verify.py", "--url", worker.main, "--dump", dump, "--run", "run1", "--token-file", tokfile, "--database-url", dburl], timeout=120)
    ok("2: a changed old-DB sequence stops opening", r.returncode != 0 and "users_user.sequence differs" in (r.stderr + r.stdout) and worker.get("/hub/").status == 503, r.stderr[-600:])
    psql_run("SELECT setval(pg_get_serial_sequence('users_user','id'), 150, true)", dburl, pb_bin)
    r = run([PYTHON, "worker/move/verify.py", "--url", worker.main, "--dump", dump, "--run", "run1", "--database-url", dburl], env={"LOADER_TOKEN": "loadtok"}, timeout=120)
    ok("2: matching fresh export allows open (token from environment)", r.returncode == 0 and "opened:" in r.stdout and worker.get("/hub/").status != 503, r.stdout + r.stderr)
    worker.stop(); worker = None

    # --- Fix 3: every photo file must exist, be ready and owned by its household in vUpload ---
    reset_vup_good()
    VUP_FILES[FID1] = {"id": FID1, "owner": "household:200", "status": "pending"}
    VUP_FILES[FID2.lower()] = {"id": FID2.lower(), "owner": "household:999", "status": "ready"}
    worker = Server(port=W_PORT, issuer="https://id.crowder.cloud", loader_token="loadtok", export_token="exptok", vupload_fake=f"http://127.0.0.1:{VUP_PORT}")
    r = load_cmd(map_full, ["--no-open"])
    ok("3: load --no-open reaches verified/closed with photo faults present", r.returncode == 0 and worker.get("/hub/").status == 503, r.stdout + r.stderr)
    r = run([PYTHON, "worker/move/verify.py", "--url", worker.main, "--dump", dump, "--run", "run1", "--token-file", tokfile, "--database-url", dburl], timeout=120)
    out_all = r.stdout + r.stderr
    ok("3: open refuses when a photo file is pending, missing or owned by another household",
       r.returncode != 0 and "photo files are not ready" in out_all and '"photo_id": 400' in out_all and '"photo_id": 401' in out_all
       and "not ready" in out_all and "household:999" in out_all and worker.get("/hub/").status == 503, out_all[-1200:])
    ok("3: verification queried vUpload for both photo file ids with the app key",
       any(f == FID1.lower() for f, _a in VUP_GETS) and any(f == FID2.lower() for f, _a in VUP_GETS), VUP_GETS)
    VUP_FILES[FID1] = {"id": FID1, "owner": "household:200", "status": "ready"}
    del VUP_FILES[FID2.lower()]  # old known fault: file missing in vUpload
    r = run([PYTHON, "worker/move/verify.py", "--url", worker.main, "--dump", dump, "--run", "run1", "--token-file", tokfile, "--database-url", dburl], timeout=120)
    ok("3: an unconfirmed known old photo fault still refuses open", r.returncode != 0 and "vUpload GET file answered HTTP 404" in (r.stdout + r.stderr), r.stderr[-500:])
    r = run([PYTHON, "worker/move/verify.py", "--url", worker.main, "--dump", dump, "--run", "run1", "--token-file", tokfile, "--database-url", dburl, "--confirm-old-fault", "401"], timeout=120)
    ok("3: confirming an old known photo fault by id allows open", r.returncode == 0 and "opened:" in r.stdout and worker.get("/hub/").status != 503, r.stdout + r.stderr)
    worker.stop(); worker = None

    # --- Fix 4: close (503, jobs/live alarms off) and back to old Postgres with conflicts/preserved rows ---
    reset_vup_good()
    worker = Server(port=W_PORT, issuer="https://id.crowder.cloud", loader_token="loadtok", export_token="exptok", vupload_fake=f"http://127.0.0.1:{VUP_PORT}")
    r = load_cmd(map_full)
    ok("4: back rehearsal starts with a freshly loaded and opened app", r.returncode == 0 and "load complete and opened" in r.stdout, r.stdout + r.stderr)
    # every kind of write in the new D1: added, changed and deleted rows across all moved tables
    db_exec(worker, "UPDATE users_user SET first_name = 'Changed', email = 'admin2@example.com' WHERE id = 100")
    db_exec(worker, "INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES (151, '', 'antigen-new', 'new@example.com', 'New', 'Person', 1, '2026-06-01T00:00:00+00:00', 0, 0)")
    db_exec(worker, "INSERT INTO socialaccount_socialaccount (provider, uid, last_login, date_joined, extra_data, user_id) VALUES ('https://id.crowder.cloud', 'sub-antigen-new', '2026-06-01T00:00:00+00:00', '2026-06-01T00:00:00+00:00', '{}', 151)")
    db_exec(worker, "INSERT INTO account_emailaddress (email, verified, \"primary\", user_id) VALUES ('new@example.com', 1, 1, 151)")
    db_exec(worker, "UPDATE households_household SET name = 'Secret Family Back' WHERE id = 200")
    db_exec(worker, "UPDATE households_householdmember SET display_name = 'Mia Changed' WHERE id = 301")
    db_exec(worker, "DELETE FROM households_householdmember WHERE id = 302")
    db_exec(worker, "INSERT INTO households_householdmember (household_id, user_id, display_name, color, role, sort_order) VALUES (200, 151, 'New Member', '#123456', 'member', 5)")
    db_exec(worker, "UPDATE households_householdlist SET title_override = 'Groceries Back' WHERE id = 320")
    db_exec(worker, "DELETE FROM households_householdlist WHERE id = 321")
    db_exec(worker, "INSERT INTO households_householdlist (household_id, vjournal_list_id, title_override, sort_order, is_hidden) VALUES (200, 'bbbbbbbb-0000-4000-8000-000000000001', 'Added List', 2, 0)")
    db_exec(worker, "UPDATE households_householdinvite SET role = 'admin' WHERE id = 330")
    db_exec(worker, "INSERT INTO households_householdinvite (household_id, display_name, email, role, token, invited_by_id, created_at, expires_at) VALUES (200, 'Back Guest', 'back@example.com', 'member', 'invite-back', 100, '2026-06-01T00:00:00+00:00', '2030-01-01T00:00:00+00:00')")
    db_exec(worker, "UPDATE photos_slideshowconfig SET idle_after_seconds = 420, photo_interval_seconds = 20, night_start = '22:00:00', night_end = '05:30:00' WHERE household_id = 200")
    db_exec(worker, "UPDATE photos_slideshowphoto SET is_hidden = 1, width = 1280 WHERE id = 400")
    db_exec(worker, "DELETE FROM photos_slideshowphoto WHERE id = 401")
    db_exec(worker, "INSERT INTO photos_slideshowphoto (household_id, uploaded_by_id, file_id, width, height, size, is_hidden, created_at) VALUES (200, 100, '33333333-4444-4555-8666-777777777777', 800, 600, 111, 0, '2026-06-01T00:00:00+00:00')")
    db_exec(worker, "UPDATE devices_hubdevice SET name = 'Kitchen Renamed' WHERE id = 500")
    db_exec(worker, f"INSERT INTO devices_hubdevice (household_id, name, token_hash, approved_by_id, approved_at) VALUES (200, 'New Phone Screen', '{hashlib.sha256(b'newpairtoken').hexdigest()}', 100, '2026-06-01T00:00:00+00:00')")
    db_exec(worker, "UPDATE boards_board SET title = 'Board Back', revision = 10, updated_at = '2026-06-01T00:00:00+00:00' WHERE id = 600")
    db_exec(worker, "UPDATE boards_stroke SET points = '[1,2,3,4]', color = 'teal' WHERE id = 700")
    db_exec(worker, "DELETE FROM boards_stroke WHERE id = 702")
    db_exec(worker, "INSERT INTO boards_stroke (board_id, client_id, points, color, width, rev, created_at, member_id) VALUES (600, '99999999-9999-4999-8999-999999999999', '[5,6,7,8]', 'danger', 'pen', 10, '2026-06-01T00:00:00+00:00', 300)")
    db_exec(worker, "UPDATE calendars_calendarsource SET name = 'Family Back' WHERE id = 800")
    db_exec(worker, "INSERT INTO calendars_calendarsource (household_id, name, url, member_id, created_at) VALUES (200, 'New Cal', 'https://example.invalid/new.ics', 300, '2026-06-01T00:00:00+00:00')")
    # old-side-only changes must be preserved and never overwritten/deleted
    psql_run("UPDATE households_householdinvite SET role = 'admin' WHERE id = 331", dburl, pb_bin)
    psql_run("INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, sort_order) VALUES (999, 200, NULL, 'Old Side Person', '#000000', 'kid', 9)", dburl, pb_bin)
    # a row changed on BOTH sides (old-side place_name + new-side name on household 200) must conflict
    psql_run("UPDATE households_household SET place_name = 'OLD SIDE PLACE' WHERE id = 200", dburl, pb_bin)
    # open SSE diagnostics before close, then verify close turns 503, jobs off and live alarms off
    stream = SSEStream(worker, "vhub_device=legacy-pair-token-abc")
    ok("4: SSE stream opens before close", stream.status == 200 and stream.wait_for(lambda t: "retry: 5000" in t, 2.0), stream.status)
    env_tok = {"LOADER_TOKEN": "loadtok"}
    r = run([PYTHON, "worker/move/close.py", "--url", worker.main], env=env_tok, timeout=30)
    ok("4: close command closes the app (status closed)", r.returncode == 0 and "closed: status=closed" in r.stdout, r.stdout + r.stderr)
    ok("4: closed app answers normal requests 503", worker.get("/hub/").status == 503, worker.get("/hub/").status)
    db_exec(worker, "ALTER TABLE pair_failures RENAME TO pair_failures_bak")
    r = worker.request("POST", "/_dev/scheduled", body="", headers={"content-type": "application/json"})
    db_exec(worker, "ALTER TABLE pair_failures_bak RENAME TO pair_failures")
    ok("4: scheduled jobs are off while closed (would fail otherwise)", r.status == 200 and "ok" in r.body, (r.status, r.body[:200]))
    # after close, a direct D1 write is refused by the guard trigger
    closed_refused = False
    try:
        db_exec(worker, "UPDATE boards_board SET revision = 11, updated_at = '2026-06-02T00:00:00+00:00' WHERE id = 600")
    except sqlite3.IntegrityError as e:
        closed_refused = "app is closed" in str(e)
    ok("4: closed app guard trigger refuses a direct D1 update", closed_refused and db_rows(worker, "SELECT revision FROM boards_board WHERE id=600")[0]["revision"] == 10, (closed_refused, db_rows(worker, "SELECT revision FROM boards_board WHERE id=600")))
    ok("4: close put guard triggers on app tables", db_rows(worker, "SELECT COUNT(*) AS n FROM sqlite_master WHERE type='trigger' AND name LIKE '_vhub_closed_%'")[0]["n"] >= 27)
    # Simulate an external D1 change (guard update trigger dropped for this one check) to prove
    # the live alarm does not broadcast while closed; then repeat close to repair the trigger.
    db_exec(worker, 'DROP TRIGGER "_vhub_closed_upd_boards_board"')
    db_exec(worker, "UPDATE boards_board SET revision = 11, updated_at = '2026-06-02T00:00:00+00:00' WHERE id = 600")
    time.sleep(10.8)
    ok("4: live alarm is off after close (no changed event on new data)", "event: changed" not in stream.text(), stream.text()[:300])
    stream.close()
    r = run([PYTHON, "worker/move/close.py", "--url", worker.main], env=env_tok, timeout=30)
    ok("4: repeating close repairs a missing guard trigger", r.returncode == 0 and db_rows(worker, "SELECT COUNT(*) AS n FROM sqlite_master WHERE type='trigger' AND name='_vhub_closed_upd_boards_board'")[0]["n"] == 1, (r.stdout, r.stderr))
    # Put the changed row back so the back verification sees the change made inside the app.
    closed_refused = False
    try: db_exec(worker, "UPDATE boards_board SET updated_at = '2026-06-01T00:00:00+00:00' WHERE id = 600")
    except sqlite3.IntegrityError as e: closed_refused = "app is closed" in str(e)
    ok("4: repaired guard trigger refuses updates again", closed_refused, closed_refused)
    # dry-run conflict refuses and changes nothing
    r = run([PYTHON, "worker/move/back.py", "--url", worker.main, "--database-url", dburl], env=env_tok, timeout=60)
    ok("4: back dry run detects a row changed on both sides and refuses",
       r.returncode == 2 and "CONFLICT households_household 200" in (r.stderr + r.stdout), (r.returncode, r.stderr[-500:], r.stdout[-500:]))
    ok("4: conflict dry run makes no old Postgres changes",
       psql_run("SELECT name FROM households_household WHERE id=200", dburl, pb_bin) == "Secret Family",
       psql_run("SELECT name FROM households_household WHERE id=200", dburl, pb_bin))
    psql_run("UPDATE households_household SET place_name = 'Denver' WHERE id = 200", dburl, pb_bin)
    r = run([PYTHON, "worker/move/back.py", "--url", worker.main, "--database-url", dburl], env=env_tok, timeout=60)
    ok("4: back dry run prints plan and cannot-go-back lists without writing",
       r.returncode == 0 and "back dry run: no old Postgres changes made" in r.stdout and '"username": "antigen-new"' in r.stdout
       and "devices paired after opening copied and work" in r.stdout and "image bytes are only in new vUpload" in r.stdout
       and psql_run("SELECT name FROM households_household WHERE id=200", dburl, pb_bin) == "Secret Family", (r.returncode, r.stdout[-1000:], r.stderr[-500:]))
    r = run([PYTHON, "worker/move/back.py", "--url", worker.main, "--database-url", dburl, "--apply"], env=env_tok, timeout=90)
    ok("4: back apply writes one transaction and verifies afterwards",
       r.returncode == 0 and "back applied and verified" in r.stdout, (r.returncode, r.stdout[-1200:], r.stderr[-1200:]))
    # old sides preserved; new changes applied; sequences raised
    ok("4: old-side changed/added rows preserved, never overwritten",
       psql_run("SELECT role FROM households_householdinvite WHERE id=331", dburl, pb_bin) == "admin"
       and psql_run("SELECT display_name FROM households_householdmember WHERE id=999", dburl, pb_bin) == "Old Side Person"
       and psql_run("SELECT place_name FROM households_household WHERE id=200", dburl, pb_bin) == "Denver")
    ok("4: added/changed/deleted rows from new D1 reached old Postgres",
       psql_run("SELECT name FROM households_household WHERE id=200", dburl, pb_bin) == "Secret Family Back"
       and psql_run("SELECT display_name FROM households_householdmember WHERE id=301", dburl, pb_bin) == "Mia Changed"
       and psql_run("SELECT COUNT(*) FROM households_householdmember WHERE id=302", dburl, pb_bin) == "0"
       and psql_run("SELECT display_name FROM households_householdmember WHERE user_id=151", dburl, pb_bin) == "New Member"
       and psql_run("SELECT title_override FROM households_householdlist WHERE id=322", dburl, pb_bin) == "Added List"
       and psql_run("SELECT COUNT(*) FROM households_householdlist WHERE id=321", dburl, pb_bin) == "0"
       and psql_run("SELECT token FROM households_householdinvite WHERE email='back@example.com'", dburl, pb_bin) == "invite-back"
       and psql_run("SELECT idle_after_seconds FROM photos_slideshowconfig WHERE household_id=200", dburl, pb_bin) == "420"
       and psql_run("SELECT file_id FROM photos_slideshowphoto WHERE id=402", dburl, pb_bin) == "33333333-4444-4555-8666-777777777777"
       and psql_run("SELECT COUNT(*) FROM photos_slideshowphoto WHERE id=401", dburl, pb_bin) == "0"
       and psql_run("SELECT name FROM devices_hubdevice WHERE id=501", dburl, pb_bin) == "New Phone Screen"
       and psql_run("SELECT title FROM boards_board WHERE id=600", dburl, pb_bin) == "Board Back"
       and psql_run("SELECT color FROM boards_stroke WHERE id=703", dburl, pb_bin) == "danger"
       and psql_run("SELECT COUNT(*) FROM boards_stroke WHERE id=702", dburl, pb_bin) == "0"
       and psql_run("SELECT name FROM calendars_calendarsource WHERE id=801", dburl, pb_bin) == "New Cal"
       and psql_run("SELECT first_name FROM users_user WHERE id=151", dburl, pb_bin) == "New"
       and psql_run("SELECT email FROM account_emailaddress WHERE user_id=151", dburl, pb_bin) == "new@example.com")
    ok("4: old Postgres sequences raised past new D1 ids (next ids do not collide)",
       int(psql_run("SELECT last_value FROM users_user_id_seq", dburl, pb_bin)) >= 151
       and int(psql_run("SELECT last_value FROM households_householdmember_id_seq", dburl, pb_bin)) >= 999
       and int(psql_run("SELECT last_value FROM account_emailaddress_id_seq", dburl, pb_bin)) >= 78
       and int(psql_run("SELECT last_value FROM boards_stroke_id_seq", dburl, pb_bin)) >= 703
       and int(psql_run("SELECT last_value FROM photos_slideshowphoto_id_seq", dburl, pb_bin)) >= 402
       and int(psql_run("SELECT last_value FROM devices_hubdevice_id_seq", dburl, pb_bin)) >= 501)
    # Django's own pages show the result, and the device paired after opening works on old Django
    dsess = subprocess.run([PYTHON, "-c", '''
import django, os
django.setup()
from django.contrib.auth import get_user_model, SESSION_KEY, BACKEND_SESSION_KEY, HASH_SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
u=get_user_model().objects.get(pk=100)
s=SessionStore(); s[SESSION_KEY]=str(u.pk); s[BACKEND_SESSION_KEY]="django.contrib.auth.backends.ModelBackend"; s[HASH_SESSION_KEY]=u.get_session_auth_hash(); s.save(); print("SESSION="+s.session_key)
'''], cwd=APP, env={**os.environ, "DJANGO_SETTINGS_MODULE": "config.test_settings", "DATABASE_URL": dburl}, capture_output=True, text=True, timeout=60)
    if dsess.returncode != 0:
        ok("4: Django session for page checks created", False, dsess.stderr[-500:])
        dsess_key = ""
    else:
        dsess_key = dsess.stdout.strip().split("SESSION=", 1)[1].strip()
    dj_proc = subprocess.Popen([os.path.join(APP, ".venv/bin/uvicorn"), "config.asgi:application", "--host", "127.0.0.1", "--port", "8879", "--log-level", "warning"], cwd=APP, env={**os.environ, "DJANGO_SETTINGS_MODULE": "config.test_settings", "DATABASE_URL": dburl, "HUB_SOURCE": "fixture", "ALLOWED_HOSTS": "localhost,127.0.0.1", "DEBUG": "1"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    def dj_get(path, cookie):
        c = http.client.HTTPConnection("127.0.0.1", 8879, timeout=20); c.request("GET", path, headers={"host": "localhost:8879", "cookie": cookie}); rr = c.getresponse(); bb = rr.read().decode("utf-8", "replace"); stt = rr.status; c.close(); return stt, bb
    try:
        for _ in range(80):
            try:
                stt, _bb = dj_get("/healthz", "")
                if stt == 200: break
            except Exception: pass
            time.sleep(0.25)
        hh_st, hh_html = dj_get("/household/", f"sessionid={dsess_key}")
        ok("4: Django household page shows new name, changed/deleted/added members, calendars, devices, invites",
           hh_st == 200 and all(x in hh_html for x in ["Secret Family Back", "Mia Changed", "New Member", "Old Side Person", "Kitchen Renamed", "New Phone Screen", "Family Back", "New Cal", "back@example.com"]), (hh_st, hh_html[:400]))
        st_st, st_html = dj_get("/household/settings/", f"sessionid={dsess_key}")
        ok("4: Django settings page shows changed list override and added list", st_st == 200 and "Groceries Back" in st_html and "Added List" in st_html, st_st)
        b_st, b_html = dj_get("/hub/board/", f"sessionid={dsess_key}")
        compact = b_html.replace(" ", "").replace("\n", "")
        ok("4: Django board page shows new title/stroke and omits deleted stroke",
           b_st == 200 and "Board Back" in b_html and "5,6,7,8" in compact and "99999999-9999-4999-8999-999999999999" in compact,
           (b_st, "Board Back" in b_html, "5,6,7,8" in compact, "99999999-9999-4999-8999-999999999999" in compact, b_html[b_html.find("board-data"):b_html.find("board-data")+900]))
        p_st, p_html = dj_get("/photos/", f"sessionid={dsess_key}")
        ok("4: Django photos page shows added photo and omits deleted photo", p_st == 200 and "/photos/402.webp" in p_html and "/photos/401.webp" not in p_html, p_st)
        d_st, d_html = dj_get("/hub/", "vhub_device=newpairtoken")
        ok("4: device paired after opening works on old Django with its cookie", d_st == 200 and "Secret Family Back" in d_html, (d_st, d_html[:300]))
    finally:
        try: os.killpg(dj_proc.pid, signal.SIGTERM); dj_proc.wait(10)
        except Exception:
            try: os.killpg(dj_proc.pid, signal.SIGKILL)
            except Exception: pass
    r = run([PYTHON, "worker/move/reopen.py", "--url", worker.main], env=env_tok, timeout=30)
    st_r = worker.request("GET", "/_load/status", headers={"x-loader-token": "loadtok"})
    reopened_page = worker.get("/hub/", headers={"cookie": "vhub_device=newpairtoken"})
    ok("4: reopen after back opens the new app, drops guard triggers and serves state again",
       r.returncode == 0 and "reopened: status=open" in r.stdout and st_r.status == 200 and st_r.json.get("status") == "open"
       and db_rows(worker, "SELECT COUNT(*) AS n FROM sqlite_master WHERE type='trigger' AND name LIKE '_vhub_closed_%'")[0]["n"] == 0
       and reopened_page.status == 200 and "Secret Family Back" in reopened_page.body,
       (r.returncode, r.stdout, r.stderr, st_r.status, st_r.body[:160], reopened_page.status, reopened_page.body[:160]))
    worker.stop(); worker = None

    # --- Opening after an earlier way back (87fd31f): matching links open, conflicts refuse ---
    reset_vup_good()
    worker = Server(port=W_PORT, issuer="https://id.crowder.cloud", loader_token="loadtok", export_token="exptok", vupload_fake=f"http://127.0.0.1:{VUP_PORT}")
    r = load_cmd(map_full, ["--no-open"])
    ok("open-after-back fixture loads and verifies closed", r.returncode == 0 and "open skipped" in r.stdout and worker.get("/hub/").status == 503, r.stdout + r.stderr)
    issuer = "https://id.crowder.cloud"
    open_headers = {"x-loader-token": "loadtok", "content-type": "application/json"}
    open_body = json.dumps({"run": "run1"})
    db_exec(worker, "INSERT INTO socialaccount_socialaccount (provider, uid, last_login, date_joined, extra_data, user_id) VALUES (?, 'sub-admin', '2026-06-01T00:00:00+00:00', '2026-06-01T00:00:00+00:00', '{}', 101)", (issuer,))
    r = worker.post("/_load/open", body=open_body, headers=open_headers)
    ok("opening after a way back refuses a sub that belongs to somebody else",
       r.status == 409 and "mapping conflicts with existing Antigen links" in r.body, (r.status, r.body[:300]))
    db_exec(worker, "DELETE FROM socialaccount_socialaccount WHERE provider = ? AND uid = 'sub-admin'", (issuer,))
    db_exec(worker, "INSERT INTO socialaccount_socialaccount (provider, uid, last_login, date_joined, extra_data, user_id) VALUES (?, 'sub-old', '2026-06-01T00:00:00+00:00', '2026-06-01T00:00:00+00:00', '{}', 100)", (issuer,))
    r = worker.post("/_load/open", body=open_body, headers=open_headers)
    ok("opening after a way back refuses a person who already has another sub",
       r.status == 409 and "mapping conflicts with existing Antigen links" in r.body, (r.status, r.body[:300]))
    db_exec(worker, "DELETE FROM socialaccount_socialaccount WHERE provider = ? AND uid = 'sub-old'", (issuer,))
    db_exec(worker, "INSERT INTO socialaccount_socialaccount (provider, uid, last_login, date_joined, extra_data, user_id) VALUES (?, 'sub-admin', '2026-06-01T00:00:00+00:00', '2026-06-01T00:00:00+00:00', '{}', 100)", (issuer,))
    db_exec(worker, "INSERT INTO socialaccount_socialaccount (provider, uid, last_login, date_joined, extra_data, user_id) VALUES (?, 'sub-member', '2026-06-01T00:00:00+00:00', '2026-06-01T00:00:00+00:00', '{}', 101)", (issuer,))
    r = worker.post("/_load/open", body=open_body, headers=open_headers)
    ok("opening after a way back accepts links that already match the mapping",
       r.status == 200 and r.json.get("ok") is True and r.json.get("status") == "open" and r.json.get("linked") == 0, (r.status, r.body[:300]))
    worker.stop(); worker = None

    # --- Fix 5 (deep): consistent snapshot without OFFSET skips/dupes, missing data fails, retention, restore next ids ---
    worker = Server(port=W_PORT, issuer="https://id.crowder.cloud", loader_token="loadtok", export_token="exptok", vupload_fake=f"http://127.0.0.1:{VUP_PORT}", export_pause=300)
    db_exec(worker, "INSERT INTO vhub_move_state (id, status, run, manifest_hash, tables_json, detail, updated_at) VALUES (1,'open','run1','','[]','','2026-12-26T00:00:00Z')")
    db_exec(worker, "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x < 250) INSERT INTO users_user (id,password,username,first_name,last_name,email,is_active,date_joined) SELECT x,'','user-'||x,'First'||x,'Last'||x,'u'||x||'@example.com',1,'2025-01-01T00:00:00+00:00' FROM n")
    db_exec(worker, "DELETE FROM users_user WHERE id = 250")
    db_exec(worker, "UPDATE sqlite_sequence SET seq = 500 WHERE name = 'users_user'")
    db_exec(worker, "INSERT INTO sqlite_sequence (name, seq) VALUES ('account_emailaddress', 77)")
    expected_users = {r["id"]: r for r in db_rows(worker, "SELECT id, first_name, username FROM users_user")}
    result5 = {}
    def run_export5():
        result5["r"] = worker.request("POST", "/_dev/scheduled", body="{}", headers={"content-type": "application/json"})
    th5 = threading.Thread(target=run_export5); th5.start()
    saw_snapshot = False
    deadline5 = time.time() + 8
    while time.time() < deadline5:
        try:
            if db_rows(worker, "SELECT COUNT(*) AS n FROM vhub_export_snapshot_rows")[0]["n"] > 0:
                saw_snapshot = True; break
        except Exception: pass
        time.sleep(0.02)
    # Writes after the snapshot while the Worker is still paging/publishing pieces.
    db_exec(worker, "UPDATE users_user SET first_name = 'CHANGED AFTER SNAPSHOT' WHERE id = 1")
    db_exec(worker, "DELETE FROM users_user WHERE id = 10")
    db_exec(worker, "INSERT INTO users_user (id, password, username, first_name, last_name, email, is_active, date_joined) VALUES (300,'','late-user','Late','User','late@example.com',1,'2025-01-01T00:00:00+00:00')")
    th5.join(30)
    r5 = result5.get("r")
    ok("5: export pauses after its one-statement snapshot and succeeds", saw_snapshot and r5 is not None and r5.status == 200, (saw_snapshot, r5 and (r5.status, r5.body[:300])))
    s3five = s3_for(worker)
    exp5 = os.path.join(WORK, "export_fix5"); fetch_export_root(s3five, exp5)
    chk5 = subprocess.run([sys.executable, COMMON_CHECK, exp5, "--prefix", "exports/", "--app", "vhub"], capture_output=True, text=True, timeout=60)
    ok("5: consistent snapshot export passes check_export.py", chk5.returncode == 0 and "export ok: run=" in chk5.stdout, (chk5.returncode, chk5.stdout, chk5.stderr))
    _l5, man5 = export_manifest(exp5)
    got_users5 = export_table_rows(exp5, man5, "users_user")
    got_ids5 = [r["id"] for r in got_users5]
    ok("5: export is exactly the snapshot (no OFFSET skip/duplication of concurrent update/delete/insert)",
       len(got_users5) == len(expected_users) == 249 and sorted(got_ids5) == sorted(expected_users)
       and len(set(got_ids5)) == 249 and next(r for r in got_users5 if r["id"] == 1)["first_name"] == "First1"
       and next(r for r in got_users5 if r["id"] == 10)["first_name"] == "First10"
       and 300 not in set(got_ids5), (len(got_users5), len(set(got_ids5)), 300 in set(got_ids5)))
    seqmap5 = {x["name"]: x for x in export_table_rows(exp5, man5, "sequences")}
    ok("5: snapshot includes users_user sequence 500 and empty-email sequence 77",
       seqmap5.get("users_user_id_seq") == {"name": "users_user_id_seq", "last_value": 500, "is_called": True}
       and seqmap5.get("account_emailaddress_id_seq") == {"name": "account_emailaddress_id_seq", "last_value": 77, "is_called": True}, (seqmap5.get("users_user_id_seq"), seqmap5.get("account_emailaddress_id_seq")))
    ok("5: snapshot rows are cleaned after export", db_rows(worker, "SELECT COUNT(*) AS n FROM vhub_export_snapshot_rows")[0]["n"] == 0)
    restored5 = os.path.join(WORK, "restored_fix5.sqlite")
    rr5 = run([PYTHON, "worker/move/restore_local.py", "--dump", exp5, "--check-empty-db", restored5], timeout=60)
    ok("5: restore loads the consistent snapshot and verifies everything", rr5.returncode == 0 and "restore ok:" in rr5.stdout, rr5.stdout + rr5.stderr)
    try:
        c5 = sqlite3.connect(restored5)
        c5.execute("INSERT INTO users_user (password,username,first_name,last_name,email,is_active,date_joined) VALUES ('','next-after-restore','N','','n@example.com',1,'2025-01-01T00:00:00+00:00')")
        next_uid5 = c5.execute("SELECT id FROM users_user WHERE username='next-after-restore'").fetchone()[0]
        c5.execute("INSERT INTO account_emailaddress (email,verified,\"primary\",user_id) VALUES ('new-email@example.com',1,1,?)", (next_uid5,))
        next_eid5 = c5.execute("SELECT id FROM account_emailaddress WHERE email='new-email@example.com'").fetchone()[0]
        c5.commit(); c5.close()
    except Exception as e:
        next_uid5 = next_eid5 = -1
        ok("5: deep restored next id check", False, repr(e))
    ok("5: restored DB continues users at 501 (sequence 500) and empty email at 78 (sequence 77)",
       next_uid5 == 501 and next_eid5 == 78, (next_uid5, next_eid5))
    # Missing/corrupt data is a failure, not an end marker.
    exp5bad = os.path.join(WORK, "export_fix5_bad"); shutil.copytree(exp5, exp5bad)
    _lb, manb = export_manifest(exp5bad)
    users_t = next(t for t in manb["tables"] if t["table"] == "users_user")
    os.unlink(os.path.join(exp5bad, *users_t["pieces"][0]["key"].split("/")))
    rb5 = run([PYTHON, "worker/move/restore_local.py", "--dump", exp5bad, "--check-empty-db", os.path.join(WORK, "bad_fix5.sqlite")], timeout=60)
    ok("5: restore fails on missing piece data (never treated as end)", rb5.returncode != 0 and "missing" in (rb5.stdout + rb5.stderr).lower(), rb5.stderr[-400:])
    # Missing source table fails the Worker export, cleans partial keys and keeps the previous latest.
    latest_before5 = s3five.get("exports/latest.json").raw
    keys_before5 = set(s3five.list())
    db_exec(worker, "ALTER TABLE vhub_move_account_map RENAME TO vhub_move_account_map_bak")
    rf5 = worker.request("POST", "/_dev/scheduled", body="{}", headers={"content-type": "application/json"})
    db_exec(worker, "ALTER TABLE vhub_move_account_map_bak RENAME TO vhub_move_account_map")
    keys_after5 = set(s3five.list())
    ok("5: a missing source table fails the Worker export and leaves the previous verified latest/keys",
       rf5.status == 500 and "vhub_move_account_map" in rf5.body and s3five.get("exports/latest.json").raw == latest_before5
       and keys_after5 == keys_before5 and db_rows(worker, "SELECT COUNT(*) AS n FROM vhub_export_snapshot_rows")[0]["n"] == 0,
       (rf5.status, rf5.body[:300], keys_after5 ^ keys_before5))
    # Retention: 30 days plus newest three verified runs; old pieces+manifest deleted together, latest stays.
    T_RET = 1900000000000
    def seed_export_run(run, created_ms):
        piece = b'{"id":1}\n'
        pkey = f"exports/{run}/toy.0.ndjson"
        assert s3five.put(pkey, piece, "application/x-ndjson").status in (200, 201, 204)
        created = dt.datetime.fromtimestamp(created_ms / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        m = {"version": 2, "run": run, "created_at": created, "rows": 1,
             "tables": [{"table": "toy", "rows": 1, "row_digest": "a" * 64,
                         "pieces": [{"key": pkey, "rows": 1, "bytes": len(piece), "file_sha256": hashlib.sha256(piece).hexdigest()}]}]}
        mb = json.dumps(m, separators=(",", ":")).encode(); mkey = f"exports/{run}/manifest.json"
        assert s3five.put(mkey, mb, "application/json").status in (200, 201, 204)
        return {pkey, mkey}
    deleted_runs = {}; kept_runs = {}
    for off in [40, 39, 38, 37, 36]:
        rname = f"retention-old-{off}"
        ks = seed_export_run(rname, T_RET - off * 86400 * 1000)
        if off == 36: kept_runs[rname] = ks
        else: deleted_runs[rname] = ks
    recent_run = "retention-recent"
    kept_runs[recent_run] = seed_export_run(recent_run, T_RET - 1 * 86400 * 1000)
    keys_before_ret = set(s3five.list())
    rret = worker.request("POST", "/_dev/scheduled", body=json.dumps({"now_ms": T_RET}), headers={"content-type": "application/json"})
    keys_after_ret = set(s3five.list())
    ret_latest = json.loads(s3five.get("exports/latest.json").body)
    ok("5: retention keeps 30 days plus newest 3 verified runs and deletes old run pieces+manifests together",
       rret.status == 200 and all(ks.isdisjoint(keys_after_ret) for ks in deleted_runs.values())
       and all(ks.issubset(keys_after_ret) for ks in kept_runs.values())
       and "exports/latest.json" in keys_after_ret
       and ret_latest["run"] != "retention-recent" and s3five.head(ret_latest["manifest"]).status == 200,
       (rret.status, rret.body[:200], sorted(set().union(*deleted_runs.values()) & keys_after_ret)[:5],
        sorted(set().union(*kept_runs.values()) - keys_after_ret)[:5], ret_latest))
    # Latest new run still passes common check_export after retention.
    exp5ret = os.path.join(WORK, "export_fix5_ret"); fetch_export_root(s3five, exp5ret)
    chkret = subprocess.run([sys.executable, COMMON_CHECK, exp5ret, "--prefix", "exports/", "--app", "vhub"], capture_output=True, text=True, timeout=60)
    ok("5: new latest export after retention passes check_export.py", chkret.returncode == 0 and ret_latest["run"] in chkret.stdout, (chkret.returncode, chkret.stdout, chkret.stderr))
    worker.stop(); worker = None
    shutil.rmtree(exp5, ignore_errors=True); shutil.rmtree(exp5bad, ignore_errors=True); shutil.rmtree(exp5ret, ignore_errors=True)
    shutil.rmtree(backup, ignore_errors=True)
    try: os.unlink(restored); os.unlink(restored5)
    except OSError: pass
    try: os.unlink(os.path.join(WORK, "bad_fix5.sqlite"))
    except OSError: pass

    # --- Fix 2: one REPEATABLE READ transaction spans all tables (concurrent update not seen) ---
    psql_run("INSERT INTO users_user (password, is_superuser, username, first_name, last_name, email, is_staff, is_active, date_joined) SELECT '', false, 'txuser' || g, '', '', 'tx' || g || '@example.com', false, true, now() FROM generate_series(1, 50000) g", dburl, pb_bin)
    snapout = os.path.join(WORK, "snapdump")
    envs = {**os.environ, "DATABASE_URL": dburl}
    ep = subprocess.Popen([PYTHON, "worker/move/export.py", "--out", snapout], cwd=APP, env=envs, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    users_file = os.path.join(snapout, "tables", "users_user.jsonl")
    deadline = time.time() + 30
    while not os.path.exists(users_file) and time.time() < deadline and ep.poll() is None:
        time.sleep(0.001)
    psql_run("UPDATE socialaccount_socialaccount SET uid = 'changed-mid-export' WHERE id = 20", dburl, pb_bin)
    out_s, err_s = ep.communicate(timeout=120)
    social_lines = open(os.path.join(snapout, "tables", "socialaccount_socialaccount.jsonl")).read() if ep.returncode == 0 else ""
    ok("2: export snapshot is stable across tables when old DB changes mid-export",
       ep.returncode == 0 and "pocket-old-admin" in social_lines and "changed-mid-export" not in social_lines, (ep.returncode, out_s[-200:], err_s[-200:], social_lines[:200]))
    psql_run("UPDATE socialaccount_socialaccount SET uid = 'pocket-old-admin' WHERE id = 20", dburl, pb_bin)
    psql_run("DELETE FROM users_user WHERE username LIKE 'txuser%'", dburl, pb_bin)
    psql_run("SELECT setval(pg_get_serial_sequence('users_user','id'), 150, true)", dburl, pb_bin)
finally:
    if worker: worker.stop()
    try: vup_srv.shutdown(); vup_srv.server_close()
    except Exception: pass
    if pg_started:
        pb = pgb()
        if pb:
            try: run([os.path.join(pb, "pg_ctl"), "-D", os.path.join(pgdata, "data"), "stop", "-m", "immediate"], cwd=WORK, timeout=30)
            except Exception: pass
    shutil.rmtree(WORK, ignore_errors=True)

if failed:
    print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nALL S11 MOVE/BACKUP CHECKS PASSED")
