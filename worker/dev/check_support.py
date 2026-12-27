"""Shared local checks support for S4/S7/S8: one workerd via Miniflare with all migrations,
fake Open-Meteo/geocoding, a fake vUpload Worker behind the VUPLOAD service binding, the real
Miniflare Images binding, and a Django server on a throwaway SQLite DB (never touched prod)."""
import glob, hashlib, http.client, json, os, re, shutil, signal, sqlite3, subprocess, sys, tempfile, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)          # worker/
APP = os.path.dirname(ROOT)           # vHub-blood
CROWDER = os.path.dirname(APP)
COMMON = os.path.join(CROWDER, "vSuite-blood", "common")
sys.path.insert(0, os.path.join(COMMON, "dev"))
from compare import compare

def sha256_hex(s):
    return hashlib.sha256(s.encode()).hexdigest()

def db_files(state):
    return [f for f in glob.glob(os.path.join(state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f]

def db_rows(server, sql, params=()):
    c = sqlite3.connect(db_files(server.state)[0], timeout=20)
    try:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally:
        c.close()

def db_exec(server, sql, params=()):
    c = sqlite3.connect(db_files(server.state)[0], timeout=20)
    try:
        if params: c.execute(sql, params)
        else: c.executescript(sql)
        c.commit()
    finally:
        c.close()

def db_one(server, sql, params=()):
    rows = db_rows(server, sql, params)
    return list(rows[0].values())[0] if rows else None

# --- fake upstreams (Open-Meteo, Resend, geocoding) -------------------------------------------
class FakeUpstream:
    def __init__(self, port):
        self.port = port
        self.mode = "ok"
        self.requests = []
        me = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def answer(self, status, data, ctype="application/json"):
                b = data if isinstance(data, bytes) else json.dumps(data).encode()
                self.send_response(status); self.send_header("content-type", ctype); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)
            def do_GET(self):
                u = urllib.parse.urlsplit(self.path)
                q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
                me.requests.append((u.path, q))
                if u.path == "/v1/forecast":
                    if me.mode == "down": return self.answer(500, {"error": True})
                    if me.mode == "garbage": return self.answer(200, b"not json", "text/plain")
                    return self.answer(200, {
                        "current": {"temperature_2m": 70.4, "weather_code": 0, "is_day": 1},
                        "daily": {"weather_code": [0], "temperature_2m_max": [75.6], "temperature_2m_min": [55.2]},
                    })
                if u.path == "/v1/search":
                    if me.mode == "down": return self.answer(500, {"error": True})
                    return self.answer(200, {"results": [
                        {"name": "Denver", "admin1": "Colorado", "country_code": "US", "latitude": 39.7392, "longitude": -104.9903, "timezone": "America/Denver"},
                        {"name": "Denver", "admin1": "", "country": "Elsewhere", "latitude": 1.5, "longitude": 2.5, "timezone": "UTC"},
                    ]})
                if u.path == "/emails":
                    return self.answer(200, {"id": "fake-email"})
                self.answer(404, {"error": "no such fake endpoint"})
            def do_POST(self):
                n = int(self.headers.get("content-length") or 0); body = self.rfile.read(n)
                u = urllib.parse.urlsplit(self.path)
                me.requests.append((u.path, body.decode("utf-8", "replace")))
                if u.path == "/emails": return self.answer(200, {"id": "fake-email"})
                self.answer(404, {"error": "no such fake endpoint"})
        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
    def close(self):
        try: self.server.shutdown()
        except Exception: pass

SERVE_TEMPLATE = r'''
import fs from "node:fs";
import path from "node:path";
const CFG = __CFG__;
const { Miniflare } = await import("file://" + CFG.root + "/node_modules/miniflare/dist/src/index.js");
const port = CFG.port, state = CFG.state, mainOrigin = CFG.mainOrigin, oldOrigin = CFG.oldOrigin;
const issuer = CFG.issuer, fakePort = CFG.fakePort;
const root = CFG.root;
const read = (f) => fs.readFileSync(path.join(root, f), "utf8");
const manifest = {
  mainModule: "worker.js",
  modules: {
    // Miniflare's Images binding makes output() async; production's returns the ImageOutput synchronously.
    // Adapt the served copy only, never the file, so local checks exercise the worker.js bridge.
    "worker.js": { type: "esm", contents: read("worker.js").replace("const out = img.output(", "const out = await img.output(").replace("await out.response().then((r) => r.arrayBuffer())", "await (await out.response()).arrayBuffer()") },
    "build/worker.js": { type: "esm", contents: read("build/worker.js") },
    "build/shim.mjs": { type: "esm", contents: read("build/shim.mjs") },
    "build/static.js": { type: "esm", contents: read("build/static.js") },
    "build/app.wasm": { type: "wasm", contents: fs.readFileSync(path.join(root, "build/app.wasm")) },
    "vendor/vsuite/js/sse.mjs": { type: "esm", contents: read("vendor/vsuite/js/sse.mjs") },
    "vendor/vsuite/js/fetch.mjs": { type: "esm", contents: read("vendor/vsuite/js/fetch.mjs") },
    "vendor/qrcode.mjs": { type: "esm", contents: read("vendor/qrcode.mjs") },
  },
};
const env = {
  DB: { type: "d1", id: "00000000-0000-4000-8000-000000000000" },
  FILES: { type: "r2", name: "vhub-files" },
  IMAGES: { type: "images" },
  VUPLOAD: { type: "worker", worker: "vupload" },
  VUPLOAD_APP_KEY: { type: "text", value: "dev-vupload-key" },
  MAIN_ORIGIN: { type: "text", value: mainOrigin },
  OLD_ORIGIN: { type: "text", value: oldOrigin },
  ISSUER: { type: "text", value: issuer },
  OIDC_CLIENT_ID: { type: "text", value: "vhub" },
  OIDC_CLIENT_SECRET: { type: "text", value: "dev-secret" },
  SIGNING_KEY: { type: "text", value: "ZGV2ZWxvcG1lbnQtb25seS1rZXktMzItYnl0ZXMhISE=" },
  RESEND_KEY: { type: "text", value: "re_test" },
  MAIL_FROM: { type: "text", value: "vHub <hub@email.crowder.cloud>" },
  SIGNUP_OPEN: { type: "text", value: "1" },
  DEV: { type: "text", value: "1" },
};
const VUP_CODE = CFG.vupCode;
const outbound = {
  type: "fetcher",
  async handler(request) {
    const url = new URL(request.url);
    try {
      const body = request.method === "GET" || request.method === "HEAD" ? undefined : await request.arrayBuffer();
      let target = url;
      if (url.hostname === "api.open-meteo.com" || url.hostname === "geocoding-api.open-meteo.com" || url.hostname === "api.resend.com") {
        target = new URL(`http://127.0.0.1:${fakePort}${url.pathname}${url.search}`);
      }
      return await fetch(target.href, { method: request.method, headers: Object.fromEntries(request.headers), body });
    } catch (e) { throw e; }
  },
};
const mf = new Miniflare({
  host: "127.0.0.1", port,
  workers: [
    {
      config: {
        name: "vhub", compatibilityDate: "2026-12-22", manifest, env,
        exports: { HubLive: { type: "durable-object", storage: "sqlite" } },
      },
      dev: { outboundService: outbound },
    },
    {
      config: {
        name: "vupload", compatibilityDate: "2026-12-22",
        manifest: { mainModule: "vupload.js", modules: { "vupload.js": { type: "esm", contents: VUP_CODE } } },
        env: { DB: { type: "d1", id: "00000000-0000-4000-8000-000000000000" } },
      },
    },
  ],
  ...(state ? { resourcePersistencePath: state } : {}),
});
const db = await mf.getD1Database("DB");
function splitSql(sql) {
  const clean = sql.split("\n").filter((line) => !line.trim().startsWith("--")).join("\n");
  const out = []; let buf = "", quote = null;
  for (let i = 0; i < clean.length; i++) {
    const c = clean[i];
    if (quote) { buf += c; if (c === quote) { if (clean[i + 1] === quote) { buf += c; i++; } else quote = null; } continue; }
    if (c === "'" || c === '"') { quote = c; buf += c; continue; }
    if (c === ";") {
      const t = buf.trim();
      if (/^CREATE\s+TRIGGER\b/i.test(t) && !/\bEND\s*$/i.test(t)) { buf += c; continue; }
      if (t.length) out.push(t); buf = "";
    } else buf += c;
  }
  if (buf.trim().length) out.push(buf.trim());
  return out;
}
async function applySql(sql) {
  for (const stmt of splitSql(sql)) await db.prepare(stmt).run();
}
const has = await db.prepare("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'users_user'").first();
if (!has) {
  for (const f of CFG.migrations) await applySql(fs.readFileSync(path.join(root, "migrations", f), "utf8"));
}
if (CFG.seed) await applySql(fs.readFileSync(CFG.seed, "utf8"));
// blobs table for the fake vUpload Worker
await db.prepare("CREATE TABLE IF NOT EXISTS _fake_vupload_files (id TEXT PRIMARY KEY, owner TEXT, filename TEXT, content_type TEXT, size INTEGER, status TEXT, upload_url TEXT, body BLOB, created_at TEXT, completed_at TEXT, deleted INTEGER DEFAULT 0)").run();
await db.prepare("CREATE TABLE IF NOT EXISTS _fake_vupload_control (k TEXT PRIMARY KEY, v TEXT)").run();
fs.writeFileSync(path.join(state, "ready"), "1");
let stopping = false;
const stop = async () => { if (stopping) return; stopping = true; try { await mf.dispose(); } catch {} process.exit(0); };
process.on("SIGTERM", stop); process.on("SIGINT", stop);
console.log("vhub worker on", port);
'''

FAKE_VUPLOAD_JS = r'''
// Stand-in for the vUpload Worker contract (port/VUPLOAD.md), reached only through the VUPLOAD
// service binding. Files and control flags live in the shared D1 so checks can inspect stored bytes.
const json = (status, value) => new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json", "cache-control": "no-store" } });
const err = (status, code, message) => json(status, { error: { code, message } });
const nowIso = () => new Date().toISOString();
const OWNER_RE = /^[A-Za-z0-9:._@-]{1,200}$/;
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
async function ctl(db, k) { const r = await db.prepare("SELECT v FROM _fake_vupload_control WHERE k = ?").bind(k).first(); return r ? r.v : ""; }
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const db = env.DB;
    const p = url.pathname;
    if (p === "/healthz") return json(200, { status: "ok" });
    if (p.startsWith("/v1/") && !(request.headers.get("authorization") || "").startsWith("Bearer ")) return err(401, "unauthorized", "missing app key");
    const fail = await ctl(db, "fail"); // complete | quota | put | create | delete | all
    if (fail === "all") return err(500, "internal", "fake vupload down");
    let body = null;
    if (request.method === "POST") { try { body = await request.json(); } catch { body = null; } }
    if (request.method === "POST" && p === "/v1/uploads") {
      if (fail === "create") return err(503, "internal", "fake create failed");
      const { owner, filename, content_type, size } = body || {};
      if (!owner || !OWNER_RE.test(owner)) return err(400, "invalid_request", "invalid owner");
      if (typeof filename !== "string" || !filename) return err(400, "invalid_request", "invalid filename");
      if (!Number.isInteger(size) || size < 0) return err(400, "invalid_request", "invalid size");
      if (content_type !== "image/webp") return err(415, "unsupported_type", "content type not allowed");
      if (fail === "quota") return err(409, "quota_exceeded", "owner quota exceeded");
      if (size > 5 * 1024 * 1024) return err(413, "file_too_large", "file too large");
      const id = crypto.randomUUID();
      const created = nowIso();
      const upload_url = `https://vupload.internal/_put/${id}`;
      await db.prepare("INSERT INTO _fake_vupload_files (id, owner, filename, content_type, size, status, upload_url, created_at) VALUES (?,?,?,?,?,?,?,?)").bind(id, owner, filename, content_type, size, "pending", upload_url, created).run();
      return json(201, { file: { id, owner, filename, content_type, size, status: "pending", created_at: created, completed_at: null }, upload_url, upload_method: "PUT", upload_headers: { "Content-Type": content_type }, expires_at: new Date(Date.now() + 900000).toISOString() });
    }
    let m = /^\/_put\/([^/]+)$/.exec(p);
    if (m && request.method === "PUT") {
      if (fail === "put") return new Response("refused", { status: 403 });
      const row = await db.prepare("SELECT * FROM _fake_vupload_files WHERE id = ? AND status = 'pending'").bind(m[1]).first();
      if (!row) return new Response("not found", { status: 404 });
      const bytes = new Uint8Array(await request.arrayBuffer());
      const ct = (request.headers.get("content-type") || "").toLowerCase();
      if (ct !== row.content_type || bytes.length !== row.size) return new Response("refused", { status: 403 });
      await db.prepare("UPDATE _fake_vupload_files SET body = ? WHERE id = ?").bind(bytes, m[1]).run();
      return new Response(null, { status: 200 });
    }
    m = /^\/v1\/files\/([^/]+)\/complete$/.exec(p);
    if (m && request.method === "POST") {
      const row = await db.prepare("SELECT * FROM _fake_vupload_files WHERE id = ?").bind(m[1]).first();
      if (!row) return err(404, "not_found", "no such file");
      if (row.status === "ready") return json(200, { file: { id: row.id, owner: row.owner, filename: row.filename, content_type: row.content_type, size: row.size, status: "ready", created_at: row.created_at, completed_at: row.completed_at } });
      if (fail === "complete") return err(500, "internal", "fake complete failed");
      if (!row.body) return err(409, "upload_missing", "nothing has been uploaded to this file yet");
      const b = new Uint8Array(row.body);
      if (!(b.length >= 12 && b[0] === 0x52 && b[1] === 0x49 && b[2] === 0x46 && b[3] === 0x46 && b[8] === 0x57 && b[9] === 0x45 && b[10] === 0x42 && b[11] === 0x50)) return err(422, "upload_rejected", "the upload was deleted: not webp");
      const done = nowIso();
      await db.prepare("UPDATE _fake_vupload_files SET status = 'ready', completed_at = ? WHERE id = ?").bind(done, m[1]).run();
      return json(200, { file: { id: row.id, owner: row.owner, filename: row.filename, content_type: row.content_type, size: row.size, status: "ready", created_at: row.created_at, completed_at: done } });
    }
    m = /^\/v1\/files\/([^/]+)\/url$/.exec(p);
    if (m && request.method === "GET") {
      const row = await db.prepare("SELECT * FROM _fake_vupload_files WHERE id = ? AND deleted = 0").bind(m[1]).first();
      if (!row) return err(404, "not_found", "no such file");
      if (row.status !== "ready") return err(409, "not_ready", "file is not ready");
      return json(200, { url: `https://vupload.internal/_get/${row.id}`, disposition: "inline", expires_at: new Date(Date.now() + 300000).toISOString() });
    }
    m = /^\/_get\/([^/]+)$/.exec(p);
    if (m && request.method === "GET") {
      if (fail === "download") return new Response("down", { status: 500 });
      const row = await db.prepare("SELECT body FROM _fake_vupload_files WHERE id = ? AND status = 'ready' AND deleted = 0").bind(m[1]).first();
      if (!row || !row.body) return new Response("not found", { status: 404 });
      const b = new Uint8Array(row.body);
      return new Response(b, { status: 200, headers: { "content-type": "image/webp", "content-length": String(b.length) } });
    }
    m = /^\/v1\/files\/([^/]+)$/.exec(p);
    if (m && request.method === "DELETE") {
      if (fail === "delete") return err(500, "internal", "fake delete failed");
      const row = await db.prepare("SELECT id FROM _fake_vupload_files WHERE id = ? AND deleted = 0").bind(m[1]).first();
      if (!row) return err(404, "not_found", "no such file");
      await db.prepare("UPDATE _fake_vupload_files SET deleted = 1, body = NULL WHERE id = ?").bind(m[1]).run();
      return new Response(null, { status: 204 });
    }
    return err(404, "not_found", "no such endpoint");
  },
};
'''


class Server:
    def __init__(self, port=8790, state=None, seed_sql="", fake_port=8795, main_origin=None, old_origin="http://hub.crowdersoup.com", migrations=None):
        self.port = port
        self.main = main_origin or f"http://127.0.0.1:{port}"
        self.old = old_origin
        self.state = state or tempfile.mkdtemp(prefix="vhub-state-", dir="/tmp/opencode" if os.path.isdir("/tmp/opencode") else None)
        self.own_state = state is None
        seed = os.path.join(self.state, "seed.sql")
        open(seed, "w").write(seed_sql)
        if migrations is None:
            migrations = sorted(os.path.basename(x) for x in glob.glob(os.path.join(ROOT, "migrations", "*.sql")))
        cfg = {"port": port, "state": self.state, "mainOrigin": self.main, "oldOrigin": old_origin, "issuer": f"http://127.0.0.1:{port+1}", "fakePort": fake_port, "root": ROOT, "migrations": migrations, "seed": seed, "vupCode": FAKE_VUPLOAD_JS}
        script = os.path.join(self.state, "serve.mjs")
        open(script, "w").write(SERVE_TEMPLATE.replace("__CFG__", json.dumps(cfg)))
        self.log = open(os.path.join(self.state, "worker.log"), "w")
        self.proc = subprocess.Popen(["node", script], cwd=ROOT, stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        ready = os.path.join(self.state, "ready")
        for _ in range(240):
            if os.path.exists(ready):
                try:
                    r = self.get("/healthz")
                    if r.status == 200: return
                except OSError: pass
            if self.proc.poll() is not None: break
            time.sleep(0.25)
        self.log.flush()
        raise RuntimeError("vhub worker didn't start:\n" + open(os.path.join(self.state, "worker.log")).read()[-4000:])
    def stop(self):
        if self.proc and self.proc.poll() is None:
            try: os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError: pass
            try: self.proc.wait(15)
            except subprocess.TimeoutExpired:
                try: os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError: pass
        try: self.log.close()
        except Exception: pass
        if self.own_state: shutil.rmtree(self.state, ignore_errors=True)
    def request(self, method, path, body=None, headers=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=40)
        h = {"host": host or f"127.0.0.1:{self.port}", **(headers or {})}
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode(); h.setdefault("content-type", "application/json")
        elif isinstance(body, str): body = body.encode()
        c.request(method, path, body=body, headers=h)
        r = c.getresponse(); data = r.read(); hdrs = r.getheaders(); status = r.status; c.close()
        return R(status, hdrs, data)
    def get(self, path, **kw): return self.request("GET", path, **kw)
    def post(self, path, body=None, **kw): return self.request("POST", path, body=body, **kw)

class R:
    def __init__(self, status, headers, body): self.status, self.headers, self.raw = status, headers, body
    @property
    def body(self): return self.raw.decode("utf-8", "replace")
    @property
    def json(self): return json.loads(self.raw)
    def header(self, name):
        for k, v in self.headers:
            if k.lower() == name.lower(): return v
        return None
    def headers_all(self, name): return [v for k, v in self.headers if k.lower() == name.lower()]
    def __repr__(self): return f"{self.status} {self.header('location')} {self.body[:200]!r}"

class Client:
    def __init__(self, server, host=None): self.s = server; self.jar = {}; self.host = host or f"127.0.0.1:{server.port}"
    def go(self, method, path, body=None, headers=None, host=None):
        host = host or self.host
        have = "; ".join(f"{k}={v}" for (h, p, k), v in self.jar.items() if h == host and path.startswith(p))
        h = dict(headers or {})
        if have: h["cookie"] = have
        r = self.s.request(method, path, body=body, headers=h, host=host)
        for c in r.headers_all("set-cookie"):
            part = c.split(";")[0]
            if "=" not in part: continue
            k, v = part.split("=", 1)
            path2 = "/"
            for piece in c.split(";")[1:]:
                piece = piece.strip()
                if piece.lower().startswith("path="): path2 = piece.split("=", 1)[1]
            if "max-age=0" in c.lower() or v == "": self.jar.pop((host, path2, k), None)
            else: self.jar[(host, path2, k)] = v
        return r
    def get(self, path, **kw): return self.go("GET", path, **kw)
    def post(self, path, **kw): return self.go("POST", path, **kw)
    def cookie_header(self, host=None):
        host = host or self.host
        return "; ".join(f"{k}={v}" for (h, p, k), v in self.jar.items() if h == host)
    def csrf(self):
        return next((v for (h, p, k), v in self.jar.items() if k == "csrftoken"), "")
    def post_form(self, path, fields, headers=None):
        tok = self.csrf()
        body = urllib.parse.urlencode({**fields, "csrfmiddlewaretoken": tok})
        h = {"content-type": "application/x-www-form-urlencoded", "origin": self.s.main, "sec-fetch-site": "same-origin", "x-csrftoken": tok, **(headers or {})}
        return self.go("POST", path, body=body, headers=h)

class DjangoServer:
    def __init__(self, port, fake_port):
        self.port = port; self.base = f"http://localhost:{port}"
        self.db = tempfile.mktemp(prefix="vhub-dj-", suffix=".sqlite3", dir="/tmp/opencode")
        self.patch_dir = tempfile.mkdtemp(prefix="vhub-djpatch-", dir="/tmp/opencode")
        open(os.path.join(self.patch_dir, "sitecustomize.py"), "w").write(f'''
import requests
_orig_get = requests.get
def _fake_get(url, *a, **kw):
    if "api.open-meteo.com" in url:
        url = "http://127.0.0.1:{fake_port}/v1/forecast"
    elif "geocoding-api.open-meteo.com" in url:
        url = "http://127.0.0.1:{fake_port}/v1/search"
    return _orig_get(url, *a, **kw)
requests.get = _fake_get
''')
        self.env = os.environ.copy()
        self.env.update(DJANGO_SETTINGS_MODULE="config.test_settings", DATABASE_URL="sqlite:///" + self.db,
                        POCKET_ID_URL=f"http://127.0.0.1:{port+1}", POCKET_ID_CLIENT_ID="vhub", POCKET_ID_CLIENT_SECRET="dev-secret",
                        HUB_SOURCE="fixture", ALLOWED_HOSTS="localhost,127.0.0.1", DEBUG="1",
                        PYTHONPATH=self.patch_dir + (":" + self.env.get("PYTHONPATH", "") if self.env.get("PYTHONPATH") else ""))
        subprocess.run([os.path.join(APP, ".venv/bin/python"), "manage.py", "migrate", "--noinput"], cwd=APP, env=self.env, check=True, stdout=subprocess.DEVNULL)
        self.proc = subprocess.Popen([os.path.join(APP, ".venv/bin/python"), "manage.py", "runserver", f"localhost:{port}", "--noreload"],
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
    def shell(self, code):
        return subprocess.run([os.path.join(APP, ".venv/bin/python"), "manage.py", "shell", "-c", code], cwd=APP, env=self.env, check=True, capture_output=True, text=True).stdout.strip()
    def stop(self):
        if self.proc.poll() is None:
            try: os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError: pass
            try: self.proc.wait(15)
            except subprocess.TimeoutExpired:
                try: os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError: pass
        for p in (self.db, self.db + "-wal", self.db + "-shm"):
            try: os.unlink(p)
            except OSError: pass
        shutil.rmtree(self.patch_dir, ignore_errors=True)

class DjangoClient:
    def __init__(self, dj): self.dj = dj; self.host = f"localhost:{dj.port}"; self.jar = {}
    def request(self, method, path, body=None, headers=None):
        have = "; ".join(f"{k}={v}" for (h, p, k), v in self.jar.items() if h == self.host and path.startswith(p))
        h = {"host": self.host, **(headers or {})}
        if have: h["cookie"] = have
        if isinstance(body, (dict, list)):
            body = urllib.parse.urlencode(body); h.setdefault("content-type", "application/x-www-form-urlencoded")
        c = http.client.HTTPConnection("127.0.0.1", self.dj.port, timeout=25)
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
    def csrf(self):
        return next((v for (h, p, k), v in self.jar.items() if k == "csrftoken"), "")
    def post_form(self, path, fields, headers=None):
        tok = self.csrf()
        body = urllib.parse.urlencode({**fields, "csrfmiddlewaretoken": tok})
        h = {"host": self.host, "content-type": "application/x-www-form-urlencoded", "origin": self.dj.base, "referer": self.dj.base + path, "x-csrftoken": tok, **(headers or {})}
        return self.request("POST", path, body=body, headers=h)

def worker_session_cookie(token="A" * 43):
    return f"sessionid={token}"

def seed_worker_session(server, user_id, household_id, name="CPU", email="aaron@example.com", role="admin", tz="America/Denver", fahrenheit=1, lat=39.74, lon=-104.99, token="A" * 43):
    sql = open(os.path.join(server.state, "seed.sql")).read()
    # not used by itself; check scripts pass seed_sql with these rows
    return token

def django_seed(dj, script):
    return dj.shell(script)

def wait_memory(min_mb=3000, timeout=600):
    start = time.time()
    while time.time() - start < timeout:
        avail = None
        try:
            for line in open("/proc/meminfo"):
                if line.startswith("MemAvailable:"):
                    avail = int(line.split()[1]) // 1024
        except OSError:
            return
        if avail is not None and avail >= min_mb:
            return
        time.sleep(5)
