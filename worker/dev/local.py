"""Starts the vHub Worker locally on a test port with temporary D1/R2/DO state (one workerd
at a time), and sends requests to it. Used by check_core.py and the comparer."""
import http.client, json, os, shutil, signal, subprocess, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get("VHUB_CHECK_PORT") or 8790)
IDP = PORT + 1
MAIN = f"http://127.0.0.1:{PORT}"
OLD = "http://hub.crowdersoup.com"

class Server:
    def __init__(self, port=PORT, issuer=None, seed_sql="", signup_open="1", fake_resend="", extra=None, state=None, vtodo_url="", vtodo_token="", vjournal_url="", vjournal_token="", hub_source="fixture", resend_key="re_test", sentry_dsn="", sentry_environment="production", sentry_release="", loader_token="", export_token="", fixed_now="", ops_key="", vupload_fake="", export_pause=""):
        self.port = port
        self.main = f"http://127.0.0.1:{port}"
        self.old = OLD
        self.state = state or tempfile.mkdtemp(prefix="vhub-state-", dir="/tmp/opencode" if os.path.isdir("/tmp/opencode") else None)
        self.own_state = state is None
        seed = os.path.join(self.state, "seed.sql")
        with open(seed, "w") as f: f.write(seed_sql)
        args = ["node", os.path.join(ROOT, "dev", "serve.mjs"), "--port", str(port), "--state", self.state,
                "--issuer", issuer or f"http://127.0.0.1:{port + 1}", "--main-origin", self.main,
                "--old-origin", self.old, "--seed", seed, "--signup-open", signup_open]
        if fake_resend: args += ["--resend", fake_resend]
        if sentry_dsn: args += ["--sentry-dsn", sentry_dsn]
        if sentry_environment: args += ["--sentry-environment", sentry_environment]
        if sentry_release: args += ["--sentry-release", sentry_release]
        if loader_token: args += ["--loader-token", loader_token]
        if export_token: args += ["--export-token", export_token]
        if fixed_now: args += ["--fixed-now", str(fixed_now)]
        if ops_key: args += ["--ops-key", ops_key]
        if vupload_fake: args += ["--vupload-fake", vupload_fake]
        if export_pause: args += ["--export-pause", str(export_pause)]
        args += ["--resend-key", resend_key]
        args += ["--vtodo-url", vtodo_url, "--vtodo-token", vtodo_token, "--vjournal-url", vjournal_url, "--vjournal-token", vjournal_token, "--hub-source", hub_source]
        if extra:
            for k, v in extra.items(): args += [f"--{k}", v]
        self.log = open(os.path.join(self.state, "worker.log"), "w")
        self.proc = subprocess.Popen(args, cwd=ROOT, stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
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
        raise RuntimeError("vhub worker didn't start:\n" + open(os.path.join(self.state, "worker.log")).read()[-3000:])

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try: os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError: pass
            try: self.proc.wait(15)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
        try: self.log.close()
        except Exception: pass
        if self.own_state:
            shutil.rmtree(self.state, ignore_errors=True)

    def request(self, method, path, body=None, headers=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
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
    def __init__(self, status, headers, body):
        self.status, self.headers, self.raw = status, headers, body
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
    """A small cookie jar by host/path, to drive sign-in like a browser."""
    def __init__(self, server, host=None):
        self.s = server; self.jar = {}; self.host = host or f"127.0.0.1:{server.port}"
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
            path = "/"
            for piece in c.split(";")[1:]:
                piece = piece.strip()
                if piece.lower().startswith("path="): path = piece.split("=", 1)[1]
            if "max-age=0" in c.lower() or v == "": self.jar.pop((host, path, k), None)
            else: self.jar[(host, path, k)] = v
        return r
    def get(self, path, **kw): return self.go("GET", path, **kw)
    def post(self, path, body=None, **kw): return self.go("POST", path, body=body, **kw)
