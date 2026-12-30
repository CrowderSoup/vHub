"""What the rehearsals of the move and of the restore share: the made-up family, signing in, sending a form."""
import ast, glob, http.client, os, re, subprocess, urllib.parse
from pathlib import Path
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)

def postgres_bin():
    return [os.path.dirname(p) for pat in ("~/.local/share/mise/installs/postgres/*/bin/initdb", "/usr/lib/postgresql/*/bin/initdb") for p in sorted(glob.glob(os.path.expanduser(pat)))][-1]

def run(cmd, env=None, cwd=ROOT, timeout=120):
    return subprocess.run(cmd, env={**os.environ, **(env or {})}, cwd=cwd, capture_output=True, text=True, timeout=timeout)

def seed_program():
    """The made-up family that check_end.py uses, read from that file without running it."""
    for node in ast.parse(Path(HERE, "check_end.py").read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "SEED":
            return ast.literal_eval(node.value)
    raise RuntimeError("SEED not found in check_end.py")

def login(server, client, person, idp):
    idp.person = dict(person)
    r = client.get("/accounts/oidc/pocketid/login/")
    tok = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r.body).group(1)
    r = client.post("/accounts/oidc/pocketid/login/", body="", headers={"content-type": "application/x-www-form-urlencoded", "origin": server.main, "x-csrftoken": tok})
    if r.status != 302: return r
    loc = urllib.parse.urlsplit(r.header("location"))
    c = http.client.HTTPConnection("127.0.0.1", loc.port, timeout=10)
    c.request("GET", loc.path + "?" + loc.query); pr = c.getresponse(); pr.read(); cb = pr.getheader("location"); c.close()
    cbu = urllib.parse.urlsplit(cb)
    return client.go("GET", cbu.path + "?" + cbu.query)

def form(client, path, fields):
    csrf = next(v for (_h, _p, k), v in client.jar.items() if k == "csrftoken")
    return client.post(path, body=urllib.parse.urlencode({"csrfmiddlewaretoken": csrf, **fields}),
                       headers={"content-type": "application/x-www-form-urlencoded", "origin": client.s.main, "sec-fetch-site": "same-origin", "x-csrftoken": csrf})
