#!/usr/bin/env python3
"""Nightly logical export of vHub's D1, fetched outside Cloudflare through the protected
/_export/page route. Writes canonical JSONL tables and a SHA-256 manifest.

Cron example (runs on Aaron's laptop/server, never in the Worker):
  EXPORT_TOKEN=... python3 worker/move/nightly.py --url https://hub.crowder.cloud --out /backups/vhub-$(date +%F)
Then prove a backup restores into an empty SQLite database:
  python3 worker/move/restore.py --dump /backups/vhub-YYYY-MM-DD --check-empty-db /tmp/restore.sqlite
"""
import argparse, datetime as dt, hashlib, json, os, sys, urllib.error, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spec import BACKUP_ORDER, canonical_row, row_hash


def call(base, token, path, body, timeout=120):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base.rstrip("/") + "/" + path.lstrip("/"), data=data, method="POST")
    req.add_header("x-export-token", token)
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
    ap.add_argument("--out", required=True)
    ap.add_argument("--token", default="")
    ap.add_argument("--token-file", default="")
    ap.add_argument("--batch", type=int, default=200)
    args = ap.parse_args()
    token = args.token or (Path(args.token_file).expanduser().read_text().strip() if args.token_file else os.environ.get("EXPORT_TOKEN", ""))
    if not token:
        raise SystemExit("an export token is required (--token, --token-file or EXPORT_TOKEN)")
    out = Path(args.out)
    (out / "tables").mkdir(parents=True, exist_ok=True)
    tables = []
    total = 0
    for name in BACKUP_ORDER:
        offset = 0
        columns = None
        rows = []
        while True:
            res = call(args.url, token, "_export/page", {"table": name, "offset": offset, "limit": args.batch})
            if not res.get("ok"):
                raise SystemExit(f"export failed for {name}: {res}")
            if columns is None:
                columns = res.get("columns")
            elif columns != res.get("columns"):
                raise SystemExit(f"export columns changed for {name}")
            got = res.get("rows") or []
            rows.extend(got)
            offset += len(got)
            if res.get("done") or len(got) == 0:
                break
        with open(out / "tables" / f"{name}.jsonl", "w", encoding="utf-8") as f:
            for r in rows:
                f.write(r + "\n")
        meta_rows = []
        for i, r in enumerate(rows):
            val = json.loads(r)
            meta_rows.append([str(i), row_hash(canonical_row(val))])
        tables.append({"name": name, "columns": columns, "count": len(rows), "rows": meta_rows})
        total += len(rows)
    manifest = {
        "version": 1,
        "kind": "d1-nightly-backup",
        "created_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tables": tables,
    }
    manifest["sha256"] = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"nightly export: {len(tables)} tables, {total} rows, sha256={manifest['sha256']} -> {out}")


if __name__ == "__main__":
    main()
