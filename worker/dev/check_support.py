"""Shared local checks support for S4/S7/S8: one workerd via Miniflare with all migrations,
fake Open-Meteo/geocoding, a fake vUpload Worker behind the VUPLOAD service binding, the real
Miniflare Images binding, and a Django server on a throwaway SQLite DB (never touched prod)."""
import glob, hashlib, hmac, http.client, json, os, re, shutil, signal, sqlite3, subprocess, sys, tempfile, threading, time, urllib.parse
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
const limitSrc = `import worker, { HubLive } from "./${CFG.hold ? "hold_worker.js" : "worker.js"}"; export { HubLive };
const checkParams = (n) => { if (n > 100) throw new Error("D1 query has " + n + " parameters; the limit is 100"); };
const limitDb = (db) => new Proxy(db, { get: (t, k) => {
  if (k === "prepare") return (q) => { const wrap = (s) => new Proxy(s, { get: (st, p) => {
    if (p === "bind") return (...a) => { checkParams(a.length); return wrap(st.bind(...a)); };
    const v = st[p]; return typeof v === "function" ? v.bind(st) : v;
  } }); return wrap(t.prepare(q)); };
  const v = t[k]; return typeof v === "function" ? v.bind(t) : v;
} });
const of = (env) => new Proxy(env, { get: (t, k) => k === "DB" ? limitDb(t.DB) : t[k] });
export default { fetch: (req, env, ctx) => worker.fetch(req, of(env), ctx), scheduled: (e, env, ctx) => worker.scheduled(e, of(env), ctx) };`;
const manifest = {
  mainModule: "db_limit.js",
  modules: {
    "db_limit.js": { type: "esm", contents: limitSrc },
    "worker.js": { type: "esm", contents: read("worker.js") },
    ...(CFG.hold ? { "hold_worker.js": { type: "esm", contents: read("dev/hold_worker.js") } } : {}),
    "env_check.js": { type: "esm", contents: read("env_check.js") },
    "report.js": { type: "esm", contents: read("report.js") },
    "build/worker.js": { type: "esm", contents: read("build/worker.js") },
    "build/shim.mjs": { type: "esm", contents: read("build/shim.mjs") },
    "build/static.js": { type: "esm", contents: read("build/static.js") },
    "build/app.wasm": { type: "wasm", contents: fs.readFileSync(path.join(root, "build/app.wasm")) },
    "vendor/vsuite/js/sse.mjs": { type: "esm", contents: read("vendor/vsuite/js/sse.mjs") },
    "vendor/vsuite/js/fetch.mjs": { type: "esm", contents: read("vendor/vsuite/js/fetch.mjs") },
    "vendor/qrcode.mjs": { type: "esm", contents: read("vendor/qrcode.mjs") },
    "photo_prep.js": { type: "esm", contents: read("photo_prep.js") },
  },
};
const vupRoot = CFG.vupRoot;
const vread = (f) => fs.readFileSync(path.join(vupRoot, f), "utf8");
const vupManifest = {
  mainModule: "worker.js",
  modules: {
    "worker.js": { type: "esm", contents: vread("worker.js") },
    "build/worker.js": { type: "esm", contents: vread("build/worker.js") },
    "build/shim.mjs": { type: "esm", contents: vread("build/shim.mjs") },
    "build/app.wasm": { type: "wasm", contents: fs.readFileSync(path.join(vupRoot, "build/app.wasm")) },
    "vendor/vsuite/js/fetch.mjs": { type: "esm", contents: vread("vendor/vsuite/js/fetch.mjs") },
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
  LOADER_TOKEN: { type: "text", value: CFG.loaderToken ?? "" },
};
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
      if (url.pathname.startsWith("/cdn-cgi/local/r2/s3/")) {
        let mode = "";
        try { mode = fs.readFileSync(path.join(state, "vupfail"), "utf8").trim(); } catch {}
        if (mode === "put" && request.method === "PUT") return new Response("refused", { status: 403 });
        if (mode === "download" && request.method === "GET") return new Response("down", { status: 500 });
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
        manifest: vupManifest,
        env: {
          DB: { type: "d1", id: "00000000-0000-4000-8000-000000000000" },
          FILES: {
            type: "r2", name: "crowdersoup-vupload",
            dev: { experimentalS3Credentials: { accessKeyId: "test-access", secretAccessKey: "test-secret" } },
          },
          R2_ENDPOINT: { type: "text", value: `http://127.0.0.1:${port}/cdn-cgi/local/r2/s3` },
          R2_BUCKET: { type: "text", value: "crowdersoup-vupload" },
          R2_REGION: { type: "text", value: "auto" },
          R2_ACCESS_KEY_ID: { type: "text", value: "test-access" },
          R2_SECRET_ACCESS_KEY: { type: "text", value: "test-secret" },
        },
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
  for (const f of CFG.vupMigrations) await applySql(fs.readFileSync(f, "utf8"));
}
if (CFG.seed) await applySql(fs.readFileSync(CFG.seed, "utf8"));
// The real vUpload Worker's app row for vHub (key stored only as sha256 hex).
const { createHash } = await import("node:crypto");
const vupKeyHash = createHash("sha256").update(CFG.vupKey).digest("hex");
await db.prepare("INSERT OR IGNORE INTO apps (name, key_hash, max_file_bytes, max_owner_bytes, allowed_types, created_at, key_rotated_at) VALUES (?, ?, ?, ?, ?, ?, ?)")
  .bind("vhub", vupKeyHash, 10_000_000, 100_000_000, JSON.stringify(["image/webp"]), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z").run();
await db.prepare("INSERT OR IGNORE INTO move_guard (id, opened_at) VALUES (1, '2026-01-01T00:00:00.000000Z')").run();
fs.writeFileSync(path.join(state, "ready"), "1");
let stopping = false;
const stop = async () => { if (stopping) return; stopping = true; try { await mf.dispose(); } catch {} process.exit(0); };
process.on("SIGTERM", stop); process.on("SIGINT", stop);
console.log("vhub worker on", port);
'''

S3_ACCESS = "test-access"
S3_SECRET = "test-secret"
VUP_BUCKET = "crowdersoup-vupload"

def _aws_enc(v): return urllib.parse.quote(str(v), safe="-_.~")

def s3_request(server, method, key, data=b"", content_type=None, query=None):
    """Signed request to Miniflare's local R2 S3 endpoint (same endpoint vUpload presigns)."""
    query = query or {}
    path = f"/cdn-cgi/local/r2/s3/{VUP_BUCKET}" + (("/" + urllib.parse.quote(key, safe="/-_.~")) if key is not None else "")
    now = time.gmtime()
    amz_date = time.strftime("%Y%m%dT%H%M%SZ", now); date = amz_date[:8]
    ph = hashlib.sha256(data).hexdigest()
    hdrs = {"host": f"127.0.0.1:{server.port}", "x-amz-content-sha256": ph, "x-amz-date": amz_date}
    if content_type: hdrs["content-type"] = content_type
    names = sorted(hdrs)
    canon_headers = "".join(f"{k}:{hdrs[k].strip()}\n" for k in names)
    pairs = sorted((_aws_enc(k), _aws_enc(v)) for k, v in query.items())
    canon_query = "&".join(f"{k}={v}" for k, v in pairs)
    signed = ";".join(names)
    canon = "\n".join([method, path, canon_query, canon_headers, signed, ph])
    scope = f"{date}/auto/s3/aws4_request"
    sts = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canon.encode()).hexdigest()])
    k = hmac.new(("AWS4" + S3_SECRET).encode(), date.encode(), hashlib.sha256).digest()
    for part in ("auto", "s3", "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
    h = dict(hdrs)
    h["Authorization"] = f"AWS4-HMAC-SHA256 Credential={S3_ACCESS}/{scope}, SignedHeaders={signed}, Signature={sig}"
    if method == "HEAD": h["Content-Length"] = "0"
    target = path + (("?" + "&".join(f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}" for k, v in pairs)) if canon_query else "")
    c = http.client.HTTPConnection("127.0.0.1", server.port, timeout=30)
    c.request(method, target, body=data if method not in ("GET", "HEAD") else None, headers=h)
    r = c.getresponse(); raw = r.read() if method != "HEAD" else b""; st = r.status; hs = r.getheaders(); c.close()
    return R(st, hs, raw)

def s3_get(server, key): return s3_request(server, "GET", key)
def s3_head(server, key): return s3_request(server, "HEAD", key)
def s3_list_keys(server, prefix=""):
    q = {"list-type": "2"}
    if prefix: q["prefix"] = prefix
    r = s3_request(server, "GET", None, query=q)
    if r.status != 200: return None
    return [x.replace("&amp;", "&").replace("&lt;", "<") for x in re.findall(r"<Key>(.*?)</Key>", r.body)]

def set_vup_fault(server, mode):
    path = os.path.join(server.state, "vupfail")
    if mode: open(path, "w").write(mode)
    else:
        try: os.unlink(path)
        except FileNotFoundError: pass

class Server:
    def __init__(self, port=8790, state=None, seed_sql="", fake_port=8795, main_origin=None, old_origin="http://hub.crowdersoup.com", migrations=None, hold=False, loader_token=""):
        self.port = port
        self.main = main_origin or f"http://127.0.0.1:{port}"
        self.old = old_origin
        self.state = state or tempfile.mkdtemp(prefix="vhub-state-", dir="/tmp/opencode" if os.path.isdir("/tmp/opencode") else None)
        self.own_state = state is None
        seed = os.path.join(self.state, "seed.sql")
        open(seed, "w").write(seed_sql)
        if migrations is None:
            migrations = sorted(os.path.basename(x) for x in glob.glob(os.path.join(ROOT, "migrations", "*.sql")))
        vup_root = os.path.join(CROWDER, "vUpload-blood", "worker")
        vup_migrations = sorted(glob.glob(os.path.join(vup_root, "migrations", "*.sql")))
        cfg = {"port": port, "state": self.state, "mainOrigin": self.main, "oldOrigin": old_origin, "issuer": f"http://127.0.0.1:{port+1}", "fakePort": fake_port, "root": ROOT, "migrations": migrations, "seed": seed, "vupRoot": vup_root, "vupMigrations": vup_migrations, "vupKey": "dev-vupload-key", "hold": bool(hold), "loaderToken": loader_token}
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
