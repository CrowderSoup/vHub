#!/usr/bin/env python3
"""Verify a loaded move row by row from D1 against the export manifest, then open the app."""
import argparse, json, os, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Caller, preflight, token_from, fresh_export_check


def call(caller, token, path, body=None):
    status, data, text = caller.json("POST" if body is not None else "GET", path, headers={"x-loader-token": token}, body=body)
    if isinstance(data, dict):
        if status < 200 or status >= 300:
            data.setdefault("ok", False); data.setdefault("error", f"HTTP {status}: {text[:300]}")
        return data
    return {"ok": False, "error": f"HTTP {status}: {text[:300]}"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--dump", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--token", default="")
    ap.add_argument("--token-file", default="")
    ap.add_argument("--resolve", default="", help="connect target host:port:ip while keeping the URL host/SNI")
    ap.add_argument("--database-url", default=os.environ.get("DATABASE_URL", ""), help="frozen old Postgres URL for the re-export before opening (or DATABASE_URL)")
    ap.add_argument("--confirm-old-fault", "--confirm-photo-fault", "--confirm-old-missing", dest="confirm_old_fault", action="append", default=[], help="confirm a known old photo fault by photo id or vUpload file id (may repeat/comma-separate)")
    ap.add_argument("--no-open", action="store_true")
    args = ap.parse_args()
    token = token_from(args)
    if not token:
        raise SystemExit("a loader token is required (--token-file or LOADER_TOKEN)")
    caller = Caller(args.url, args.resolve)
    preflight(caller, token)
    manifest = json.loads((Path(args.dump).resolve() / "manifest.json").read_text(encoding="utf-8"))
    tables = [t["name"] for t in manifest["tables"]] + ["account_links"]
    failed = False
    for t in tables:
        out = call(caller, token, "_load/verify", {"run": args.run, "table": t})
        if not out.get("ok"):
            failed = True
            print(f"verify FAILED {t}: {json.dumps(out, ensure_ascii=False)}", file=sys.stderr)
        else:
            print(f"verify ok {t}: {out.get('rows', 0)} rows, status={out.get('status')}")
    if failed:
        raise SystemExit(1)
    if not args.no_open:
        fresh_export_check(args.dump, args.database_url)
        confirmed = []
        for item in args.confirm_old_fault:
            confirmed.extend(x.strip() for x in item.split(",") if x.strip())
        out = call(caller, token, "_load/open", {"run": args.run, "confirmed": confirmed})
        if not out.get("ok"):
            raise SystemExit(f"open refused: {json.dumps(out, ensure_ascii=False)}")
        print(f"opened: linked={out.get('linked', 0)}")


if __name__ == "__main__":
    main()
