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
    import os
    tok = getattr(args, "token", "") or ""
    if tok:
        return tok  # removed from CLI in the token fix; kept for an explicit env override only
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
