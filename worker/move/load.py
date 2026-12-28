#!/usr/bin/env python3
"""Load a vHub Postgres export and reviewed mapping into the Worker's D1 in repeatable steps.

The Worker must have LOADER_TOKEN set; provide it with --token-file or LOADER_TOKEN
(never on the command line).
Repeating the same command after an interruption resumes: already-applied steps replay without
writing. Verification compares every row by content in both directions before opening the app.
"""
import argparse, json, sys, os
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spec import mapping_rows, AUTO_TABLES
from common import Caller, preflight, token_from, fresh_export_check


def get_token(args):
    return token_from(args)


def call(caller, token, path, body=None, timeout=120):
    status, data, text = caller.json("POST" if body is not None else "GET", path, headers={"x-loader-token": token}, body=body)
    if isinstance(data, dict):
        if status < 200 or status >= 300:
            data.setdefault("ok", False)
            data.setdefault("error", f"HTTP {status}: {text[:300]}")
        return data
    return {"ok": False, "error": f"HTTP {status}: {text[:300]}"}


def run_verify(caller, token, run, tables, do_open=True):
    failed = False
    for t in tables:
        out = call(caller, token, "_load/verify", {"run": run, "table": t})
        if not out.get("ok"):
            failed = True
            print(f"verify FAILED {t}: {out}", file=sys.stderr)
        else:
            print(f"verify ok {t}: {out.get('rows', 0)} rows, status={out.get('status')}")
    if failed:
        return False
    if not do_open:
        print("verified; open skipped")
        return True
    out = call(caller, token, "_load/open", {"run": run})
    if not out.get("ok"):
        print(f"open refused: {out}", file=sys.stderr)
        return False
    print(f"opened: linked={out.get('linked', 0)}")
    return True


def main():
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--url", required=True)
    ap.add_argument("--dump", required=True)
    ap.add_argument("--mapping", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--token-file", default="")
    ap.add_argument("--resolve", default="", help="connect target host:port:ip while keeping the URL host/SNI")
    ap.add_argument("--database-url", default=os.environ.get("DATABASE_URL", ""), help="frozen old Postgres URL for the re-export before opening (or DATABASE_URL)")
    ap.add_argument("--confirm-old-fault", "--confirm-photo-fault", "--confirm-old-missing", dest="confirm_old_fault", action="append", default=[], help="confirm a known old photo fault by photo id or vUpload file id (may repeat/comma-separate)")
    ap.add_argument("--batch", type=int, default=250)
    ap.add_argument("--stop-after", type=int, default=0, help="stop after this many step calls (0 = all)")
    ap.add_argument("--verify", action="store_true", help="verify and open (default behavior)")
    ap.add_argument("--no-verify", action="store_true")
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--verify-only", action="store_true")
    args = ap.parse_args()
    token = get_token(args)
    if not token:
        raise SystemExit("a loader token is required (--token-file or LOADER_TOKEN)")
    caller = Caller(args.url, args.resolve)
    preflight(caller, token)
    dump = Path(args.dump).resolve()
    manifest = json.loads((dump / "manifest.json").read_text(encoding="utf-8"))
    by_name = {t["name"]: t for t in manifest["tables"]}
    map_rows, map_hashes = mapping_rows(args.mapping)
    tables = [t["name"] for t in manifest["tables"]] + ["account_links"]
    if args.verify_only:
        ok = run_verify(caller, token, args.run, tables)
        if not ok:
            raise SystemExit(1)
        return
    begin = call(caller, token, "_load/begin", {"run": args.run, "manifest_hash": manifest["sha256"], "tables": tables})
    if not begin.get("ok"):
        raise SystemExit(f"begin refused: {begin}")
    print(f"begin: {begin.get('status')} run={args.run}")

    def load_table(name, rows, hashes):
        total = len(rows)
        for i in range(0, total, args.batch):
            if args.stop_after and calls[0] >= args.stop_after:
                print(f"stopped halfway after {calls[0]} step calls; rerun the same command to resume")
                return False
            out = call(caller, token, "_load/step", {"run": args.run, "table": name, "cursor": i, "rows": rows[i:i + args.batch], "hashes": hashes[i:i + args.batch]})
            calls[0] += 1
            if not out.get("ok"):
                raise SystemExit(f"step refused for {name}@{i}: {out}")
            if not out.get("replayed"):
                steps[0] += 1
        return True

    calls = [0]; steps = [0]
    for tname in manifest["order"]:
        t = by_name[tname]
        if t["count"] == 0:
            continue
        lines = (dump / "tables" / f"{tname}.jsonl").read_text(encoding="utf-8").removesuffix("\n").split("\n")  # not splitlines(): it also splits on U+2028 and U+0085 inside a text
        if len(lines) != t["count"]:
            raise SystemExit(f"{tname}: dump has {len(lines)} rows, manifest says {t['count']}")
        rows = [json.loads(line) for line in lines]
        hashes = [h for _pk, h in t["rows"]]
        if not load_table(tname, rows, hashes):
            return
    if not load_table("account_links", map_rows, map_hashes):
        return
    expected = {t["name"]: t["count"] for t in manifest["tables"]}
    expected["account_links"] = len(map_rows)
    sequences = {t["name"]: t["sequence"] for t in manifest["tables"] if t.get("sequence")}
    fin = call(caller, token, "_load/finish", {"run": args.run, "expected": expected, "sequences": sequences})
    if not fin.get("ok"):
        raise SystemExit(f"finish refused: {json.dumps(fin, ensure_ascii=False)}")
    print(f"finished: {fin.get('tables')} tables, {fin.get('rows')} rows, {fin.get('sequences')} sequences ({steps[0]} new steps)")
    if args.no_verify:
        print("verification skipped (--no-verify); app remains closed")
        return
    ok = run_verify(caller, token, args.run, tables, do_open=False)
    if not ok:
        raise SystemExit(1)
    if args.no_open:
        print("verified; open skipped (--no-open)")
        return
    fresh_export_check(dump, args.database_url)
    confirmed = []
    for item in args.confirm_old_fault:
        confirmed.extend(x.strip() for x in item.split(",") if x.strip())
    op = call(caller, token, "_load/open", {"run": args.run, "confirmed": confirmed})
    if not op.get("ok"):
        print(f"open refused: {op}", file=sys.stderr)
        raise SystemExit(1)
    print(f"opened: linked={op.get('linked', 0)}")
    print("load complete and opened")
    print(f"the export is no longer needed (going back doesn't use it): rm -r {dump}")


if __name__ == "__main__":
    main()
