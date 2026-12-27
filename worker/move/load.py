#!/usr/bin/env python3
"""Load a vHub Postgres export and reviewed mapping into the Worker's D1 in repeatable steps.

The Worker must have LOADER_TOKEN set; pass it with --token/--token-file or LOADER_TOKEN.
Repeating the same command after an interruption resumes: already-applied steps replay without
writing. Verification compares every row by content in both directions before opening the app.
"""
import argparse, json, sys, urllib.error, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spec import mapping_rows, AUTO_TABLES


def call(base, token, path, body=None, timeout=120):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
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


def get_token(args):
    t = args.token or (Path(args.token_file).expanduser().read_text().strip() if args.token_file else "")
    return t


def run_verify(base, token, run, tables, do_open=True):
    failed = False
    for t in tables:
        out = call(base, token, "_load/verify", {"run": run, "table": t})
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
    out = call(base, token, "_load/open", {"run": run})
    if not out.get("ok"):
        print(f"open refused: {out}", file=sys.stderr)
        return False
    print(f"opened: linked={out.get('linked', 0)}")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--dump", required=True)
    ap.add_argument("--mapping", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--token", default="")
    ap.add_argument("--token-file", default="")
    ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--stop-after", type=int, default=0, help="stop after this many step calls (0 = all)")
    ap.add_argument("--verify", action="store_true", help="verify and open (default behavior)")
    ap.add_argument("--no-verify", action="store_true")
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--verify-only", action="store_true")
    args = ap.parse_args()
    token = get_token(args)
    if not token:
        raise SystemExit("a loader token is required (--token, --token-file or LOADER_TOKEN)")
    dump = Path(args.dump).resolve()
    manifest = json.loads((dump / "manifest.json").read_text(encoding="utf-8"))
    by_name = {t["name"]: t for t in manifest["tables"]}
    map_rows, map_hashes = mapping_rows(args.mapping)
    tables = [t["name"] for t in manifest["tables"]] + ["account_links"]
    if args.verify_only:
        ok = run_verify(args.url, token, args.run, tables)
        if not ok:
            raise SystemExit(1)
        return
    begin = call(args.url, token, "_load/begin", {"run": args.run, "manifest_hash": manifest["sha256"], "tables": tables})
    if not begin.get("ok"):
        raise SystemExit(f"begin refused: {begin}")
    print(f"begin: {begin.get('status')} run={args.run}")

    def load_table(name, rows, hashes):
        total = len(rows)
        for i in range(0, total, args.batch):
            if args.stop_after and calls[0] >= args.stop_after:
                print(f"stopped halfway after {calls[0]} step calls; rerun the same command to resume")
                return False
            out = call(args.url, token, "_load/step", {"run": args.run, "table": name, "cursor": i, "rows": rows[i:i + args.batch], "hashes": hashes[i:i + args.batch]})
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
        lines = (dump / "tables" / f"{tname}.jsonl").read_text(encoding="utf-8").splitlines()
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
    fin = call(args.url, token, "_load/finish", {"run": args.run, "expected": expected, "sequences": sequences})
    if not fin.get("ok"):
        raise SystemExit(f"finish refused: {json.dumps(fin, ensure_ascii=False)}")
    print(f"finished: {fin.get('tables')} tables, {fin.get('rows')} rows, {fin.get('sequences')} sequences ({steps[0]} new steps)")
    if args.no_verify:
        print("verification skipped (--no-verify); app remains closed")
        return
    ok = run_verify(args.url, token, args.run, tables, do_open=not args.no_open)
    if not ok:
        raise SystemExit(1)
    if not args.no_open:
        print("load complete and opened")


if __name__ == "__main__":
    main()
