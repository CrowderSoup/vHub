"""Compare an old Django app and a new Worker: same requests -> differences in status, chosen
headers, JSON, and normalised HTML. Used by vHub S0 and later slices/apps."""
from __future__ import annotations
import argparse, http.client, json, re, sys, urllib.parse
from html.parser import HTMLParser

CHOSEN_HEADERS = [
    "content-type", "location", "allow", "www-authenticate",
    "x-frame-options", "x-content-type-options", "referrer-policy",
    "strict-transport-security", "cache-control",
]

CSRF_RE = re.compile(r"[A-Za-z0-9_-]{43,64}")
CSRF_ATTRS = {"value"}

class NormHtml(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
    def handle_starttag(self, tag, attrs):
        clean = []
        for k, v in attrs:
            if k == "value" and v and CSRF_RE.fullmatch(v.strip() or ""):
                v = "<csrf>"
            elif v and k in ("hx-headers", "data-csrf", "data-light"):
                if k == "data-csrf":
                    v = "<csrf>"
                else:
                    v = re.sub(r"[A-Za-z0-9_-]{43,64}", "<csrf>", v)
            clean.append((k, v))
        self.out.append(("<", tag, tuple(clean), ">"))
    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs); self.out.append(("</", tag, (), ">"))
    def handle_endtag(self, tag):
        self.out.append(("</", tag, (), ">"))
    def handle_data(self, data):
        text = re.sub(r"\s+", " ", data)
        if text.strip(): self.out.append(("text", text.strip(), (), ""))
    def handle_comment(self, data): pass

def norm_html(raw: str):
    p = NormHtml()
    try: p.feed(raw)
    except Exception: return re.sub(r"\s+", " ", raw)
    out = []
    for kind, a, attrs, _ in p.out:
        if kind == "text": out.append(a)
        elif kind == "<": out.append("<" + a + "".join(f" {k}={v}" for k, v in sorted(attrs)) + ">")
        elif kind == "</": out.append("</" + a + ">")
    return " ".join(out)

def norm_cookie(c: str):
    parts = [x.strip() for x in c.split(";")]
    if "=" in parts[0]:
        k, v = parts[0].split("=", 1)
        parts[0] = f"{k}=<token>" if len(v) > 8 else f"{k}={v}"
    out = [parts[0]]
    for p in parts[1:]:
        if p.lower() in ("httponly", "secure", "samesite=lax", "path=/"):
            out.append(p.lower())
        elif p.lower().startswith("path="):
            if p.lower() != "path=/": out.append(p.lower())
        elif p.lower().startswith("max-age="):
            out.append(p.lower())
        elif p.lower().startswith("expires="):
            out.append("expires")
    return "; ".join(sorted(out[1:])) + " | " + out[0].split("=")[0]

def selected_headers(resp, chosen):
    out = {}
    for name in chosen:
        vals = [v for k, v in resp["headers"] if k.lower() == name]
        if not vals: continue
        if name == "set-cookie":
            out[name] = sorted(norm_cookie(v) for v in vals)
        elif name == "cache-control":
            # Cloudflare no-transform is added by the Worker by rule; keep the old directive.
            kept = [re.sub(r"(,\s*)?no-transform", "", v).strip(", ") for v in vals]
            kept = [v for v in kept if v]
            if kept: out[name] = kept
        else:
            out[name] = vals
    return out

def fetch(base, case, side="old"):
    u = urllib.parse.urlsplit(base)
    method = case.get("method", "GET")
    path = case["path"]
    extra = dict(case.get("headers") or {})
    extra.update(case.get(f"{side}_headers") or {})
    headers = {"host": u.netloc, **extra}
    body = case.get("body")
    if isinstance(body, (dict, list)):
        body = json.dumps(body); headers.setdefault("content-type", "application/json")
    elif isinstance(body, str): body = body.encode()
    c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=30)
    c.request(method, path, body=body, headers=headers)
    r = c.getresponse(); raw = r.read(); hdrs = r.getheaders(); status = r.status; c.close()
    return {"status": status, "headers": hdrs, "raw": raw}

def normalize_body(raw: bytes, headers):
    ct = ""
    for k, v in headers:
        if k.lower() == "content-type": ct = v
    text = raw.decode("utf-8", "replace")
    if "json" in ct.lower():
        try: return ("json", json.loads(text))
        except Exception: return ("text", text)
    if "html" in ct.lower():
        return ("html", norm_html(text))
    if "text/" in ct.lower():
        # tokens, or whole bodies, can be normalized by the caller's own expectations
        return ("text", re.sub(r"\s+", " ", text).strip())
    return ("bytes", raw)

def compare(old_base, new_base, cases, chosen=None, verbose=True):
    chosen = chosen or CHOSEN_HEADERS
    diffs = []
    for case in cases:
        name = case.get("name") or f"{case.get('method','GET')} {case['path']}"
        old = fetch(old_base, case, "old")
        new = fetch(new_base, case, "new")
        problems = []
        if old["status"] != new["status"]:
            problems.append(f"status: old {old['status']} new {new['status']}")
        oh, nh = selected_headers(old, chosen), selected_headers(new, chosen)
        for h in sorted(set(oh) | set(nh)):
            if oh.get(h) != nh.get(h):
                problems.append(f"header {h}: old {oh.get(h)} new {nh.get(h)}")
        ok, ob = normalize_body(old["raw"], old["headers"])
        nk, nb = normalize_body(new["raw"], new["headers"])
        if ok != nk:
            problems.append(f"body kind: old {ok} new {nk}")
        elif ob != nb:
            if ok == "html":
                # report first differing piece
                o = ob.split(" ") if isinstance(ob, str) else []
                n = nb.split(" ") if isinstance(nb, str) else []
                i = next((i for i, (a, b) in enumerate(zip(o, n)) if a != b), min(len(o), len(n)))
                problems.append(f"html: first diff at {i}: old {o[i:i+8]!r} new {n[i:i+8]!r}")
            elif ok == "json":
                problems.append(f"json: old {json.dumps(ob, sort_keys=True)[:300]} new {json.dumps(nb, sort_keys=True)[:300]}")
            else:
                problems.append(f"body: old {str(ob)[:160]!r} new {str(nb)[:160]!r}")
        if problems:
            diffs.append((name, problems))
            if verbose:
                print(f"DIFF {name}")
                for p in problems: print("   ", p)
        elif verbose:
            print(f"SAME {name} ({old['status']})")
    return diffs

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", required=True); ap.add_argument("--new", required=True)
    ap.add_argument("--case", action="append", default=[], help="METHOD PATH [headers as JSON after |]")
    ap.add_argument("--header", action="append", default=[])
    args = ap.parse_args()
    cases = []
    for raw in args.case:
        bits = raw.split(" ", 1); method = bits[0]; rest = bits[1] if len(bits) > 1 else "/"
        path, _, hj = rest.partition("|")
        cases.append({"method": method, "path": path, **({"headers": json.loads(hj)} if hj else {})})
    diffs = compare(args.old, args.new, cases, chosen=args.header or CHOSEN_HEADERS)
    sys.exit(1 if diffs else 0)
