#!/usr/bin/env python3
"""Verify a loaded move row by row from D1 against the export manifest, then open the app."""
import argparse, json, sys, urllib.error, urllib.request
from pathlib import Path


def call(base, token, path, body=None, timeout=120):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base.rstrip("/") + "/" + path.lstrip("/"), data=data, method="POST" if data is not None else "GET")
    req.add_header("x-loader-token", token)
    if data is not None:
        req.add_header("content-type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except Exception:
            return {"ok": False, "error": f"HTTP {e.code}: {raw[:300]}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--dump", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--token", default="")
    ap.add_argument("--token-file", default="")
    ap.add_argument("--no-open", action="store_true")
    args = ap.parse_args()
    token = args.token or (Path(args.token_file).expanduser().read_text().strip() if args.token_file else "")
    if not token:
        raise SystemExit("a loader token is required")
    manifest = json.loads((Path(args.dump).resolve() / "manifest.json").read_text(encoding="utf-8"))
    tables = [t["name"] for t in manifest["tables"]] + ["account_links"]
    failed = False
    for t in tables:
        out = call(args.url, token, "_load/verify", {"run": args.run, "table": t})
        if not out.get("ok"):
            failed = True
            print(f"verify FAILED {t}: {json.dumps(out, ensure_ascii=False)}", file=sys.stderr)
        else:
            print(f"verify ok {t}: {out.get('rows', 0)} rows, status={out.get('status')}")
    if failed:
        raise SystemExit(1)
    if not args.no_open:
        out = call(args.url, token, "_load/open", {"run": args.run})
        if not out.get("ok"):
            raise SystemExit(f"open refused: {json.dumps(out, ensure_ascii=False)}")
        print(f"opened: linked={out.get('linked', 0)}")


if __name__ == "__main__":
    main()
