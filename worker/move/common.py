"""Shared HTTP helpers for vHub move tools: token headers, optional --resolve (Host kept),
and the preflight that requires the real vHub Worker before any load data is sent."""
import json, socket, ssl, sys, urllib.parse
import http.client


def parse_resolve(text):
    if not text:
        return None
    # host:port:ip (or host:port=ip)
    if "=" in text:
        hp, ip = text.rsplit("=", 1)
    else:
        hp, ip = text.rsplit(":", 1)
    if ":" not in hp:
        raise SystemExit(f"bad --resolve {text!r}; use host:port:ip")
    host, port = hp.rsplit(":", 1)
    return host, int(port), ip


class _ResolvedHTTPS(http.client.HTTPSConnection):
    def __init__(self, connect_host, port, server_hostname, timeout=60, context=None):
        super().__init__(connect_host, port, timeout=timeout, context=context)
        self._server_hostname = server_hostname

    def connect(self):
        sock = socket.create_connection((self.host, self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(sock, server_hostname=self._server_hostname)


class Caller:
    def __init__(self, base, resolve=None, timeout=180):
        self.base = base.rstrip("/")
        self.resolve = parse_resolve(resolve) if isinstance(resolve, str) else resolve
        self.timeout = timeout

    def request(self, method, path, headers=None, body=None, raw_body=False):
        u = urllib.parse.urlsplit(self.base)
        scheme = u.scheme
        host = u.hostname
        port = u.port or (443 if scheme == "https" else 80)
        full_path = (u.path.rstrip("/") if u.path not in ("", "/") else "") + "/" + path.lstrip("/")
        hdrs = dict(headers or {})
        connect_host = host
        server_hostname = host
        if self.resolve:
            rhost, rport, rip = self.resolve
            if rhost == host and rport == port:
                connect_host = rip
        host_header = host if port in (80, 443) and ((scheme == "https" and port == 443) or (scheme == "http" and port == 80)) else f"{host}:{port}"
        hdrs.setdefault("Host", host_header)
        hdrs.setdefault("User-Agent", "vhub-move/1")  # Cloudflare refuses programs that don't say who they are, or say Python
        data = body
        if data is not None and not isinstance(data, (bytes, bytearray)):
            data = str(data).encode("utf-8")
        conn = None
        try:
            if scheme == "https":
                ctx = ssl.create_default_context()
                if self.resolve:
                    conn = _ResolvedHTTPS(connect_host, port, server_hostname, timeout=self.timeout, context=ctx)
                else:
                    conn = http.client.HTTPSConnection(host, port, timeout=self.timeout, context=ctx)
            else:
                conn = http.client.HTTPConnection(connect_host, port, timeout=self.timeout)
            conn.request(method, full_path, body=data, headers=hdrs)
            res = conn.getresponse()
            raw = res.read()
            return res.status, dict((k.lower(), v) for k, v in res.getheaders()), raw
        except Exception as e:
            return 0, {}, f"connection failed: {e}".encode()
        finally:
            try:
                if conn: conn.close()
            except Exception:
                pass

    def json(self, method, path, headers=None, body=None):
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("content-type", "application/json")
        status, _hdrs, raw = self.request(method, path, hdrs, data)
        text = raw.decode("utf-8", "replace")
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = None
        return status, parsed, text


def token_from(args, env_name="LOADER_TOKEN"):
    """Read a token only from --token-file or the environment; never from arguments."""
    import os
    if getattr(args, "token", None):
        raise SystemExit("a token on the command line is not accepted; use --token-file or " + env_name)
    tf = getattr(args, "token_file", "") or ""
    if tf:
        from pathlib import Path
        return Path(tf).expanduser().read_text().strip()
    return os.environ.get(env_name, "")


def preflight(caller, token):
    """Call GET /_load/status before sending any load data. Requires a real vHub Worker
    that is still closed (not open); an old Django server or already-open app refuses."""
    if not token:
        raise SystemExit("a loader token is required (--token-file or LOADER_TOKEN)")
    status, data, text = caller.json("GET", "/_load/status", headers={"x-loader-token": token})
    if status != 200 or not isinstance(data, dict) or data.get("ok") is not True:
        raise SystemExit(f"refusing to send load data: not the new vHub Worker (GET /_load/status -> HTTP {status}: {text[:160]!r})")
    if data.get("service") != "vhub-worker":
        raise SystemExit("refusing to send load data: /_load/status did not identify a new vHub Worker")
    if data.get("open") is True or data.get("status") == "open":
        raise SystemExit("refusing to send load data: the new app has already been opened")
    return data


def compare_manifests(initial, fresh):
    problems = []
    if initial.get("version") != fresh.get("version") or initial.get("source") != fresh.get("source"):
        problems.append("manifest version/source differs")
    if initial.get("order") != fresh.get("order"):
        problems.append(f"table order differs: old={initial.get('order')} fresh={fresh.get('order')}")
    a = {t["name"]: t for t in initial.get("tables", [])}
    b = {t["name"]: t for t in fresh.get("tables", [])}
    for name in sorted(set(a) | set(b)):
        if name not in a: problems.append(f"fresh export has extra table {name}"); continue
        if name not in b: problems.append(f"fresh export is missing table {name}"); continue
        ta, tb = a[name], b[name]
        for field in ("pk", "columns", "count", "rows", "sequence"):
            if ta.get(field) != tb.get(field):
                if field == "rows":
                    ra = {pk: h for pk, h in ta.get("rows", [])}
                    rb = {pk: h for pk, h in tb.get("rows", [])}
                    missing = sorted(set(ra) - set(rb))[:5]
                    extra = sorted(set(rb) - set(ra))[:5]
                    changed = sorted(k for k in set(ra) & set(rb) if ra[k] != rb[k])[:5]
                    problems.append(f"{name}.rows differ: missing={missing} extra={extra} changed={changed}")
                else:
                    problems.append(f"{name}.{field} differs: initial={str(ta.get(field))[:160]} fresh={str(tb.get(field))[:160]}")
    return problems


def private_files():
    """Files with people's data are for their owner only, and a stopped tool still tidies up:
    `kill` and a closed terminal end it like Ctrl-C does, through `except`/`finally`."""
    import os, signal
    os.umask(0o077)
    def stop(sig, _frame):
        raise SystemExit(128 + sig)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)


def write_private(out, files):
    """Write {relative path: bytes} into `out` (0700), the last file last. Everything is written next to it
    first, so an error or a stopped tool leaves nothing; what a `kill -9` leaves goes at the next run."""
    import os, shutil
    from pathlib import Path
    private_files()
    out = Path(out).resolve()
    part = out.with_name(f".{out.name}.partial")
    if part.exists():
        shutil.rmtree(part)
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        for name, data in files.items():
            (part / name).parent.mkdir(parents=True, exist_ok=True)
            (part / name).write_bytes(data)
        out.mkdir(exist_ok=True)
        out.chmod(0o700)
        for name in files:
            (out / name).parent.mkdir(parents=True, exist_ok=True)
            os.replace(part / name, out / name)
    finally:
        shutil.rmtree(part, ignore_errors=True)


def fresh_export_check(dump_dir, database_url):
    """Read the frozen Postgres again in a new REPEATABLE READ snapshot and require the same table
    hashes and sequences as the dump that was loaded into D1. In memory only: nothing on disk."""
    from pathlib import Path
    from export import read_source
    if not database_url:
        raise SystemExit("refusing to open: DATABASE_URL/--database-url for the frozen old Postgres is required")
    initial = json.loads((Path(dump_dir) / "manifest.json").read_text(encoding="utf-8"))
    try:
        fresh, _files, _isolation = read_source(database_url)
    except (Exception, SystemExit) as e:
        raise SystemExit(f"refusing to open: fresh old-Postgres export failed: {str(e)[-800:]}")
    problems = compare_manifests(initial, fresh)
    if initial.get("sha256") != fresh.get("sha256"):
        problems.insert(0, "manifest data sha256 differs between initial dump and fresh export")
    if problems:
        raise SystemExit("refusing to open: frozen Postgres changed since the dump: " + "; ".join(problems[:12]))
    return fresh
