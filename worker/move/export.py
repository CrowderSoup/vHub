#!/usr/bin/env python3
"""Export vHub's Django Postgres tables, normalized and content-hashed, for the D1 load.

Read-only on the source database. Rows are written in canonical JSON (one array per line) in
primary-key order; the manifest records each row's SHA-256 hash and every sequence's
last_value/is_called. Run with DATABASE_URL set to a throwaway/rehearsal or frozen source DB.
"""
import argparse, datetime as dt, hashlib, json, os, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spec import TABLE_SPECS, MOVE_ORDER, AUTO_TABLES, normalize, canonical_row, row_hash, pk_text

try:
    import psycopg
except ImportError:  # allow CI venv via uv
    psycopg = None


def quote_ident(s):
    return '"' + s.replace('"', '""') + '"'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--database-url", default=os.environ.get("DATABASE_URL", ""))
    args = ap.parse_args()
    if psycopg is None:
        raise SystemExit("psycopg is required (run with vHub's Python environment)")
    if not args.database_url:
        raise SystemExit("DATABASE_URL or --database-url is required (never commit credentials)")
    out = Path(args.out)
    (out / "tables").mkdir(parents=True, exist_ok=True)
    with psycopg.connect(args.database_url) as pg:
        pg.read_only = True
        cur = pg.cursor()
        # verify every moved table exists with the expected columns
        for t in MOVE_ORDER:
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position", (t,))
            cols = [r[0] for r in cur.fetchall()]
            if set(cols) != set(TABLE_SPECS[t]["columns"]):
                raise SystemExit(f"source table {t} columns differ: {cols}")
        tables = []
        total = 0
        for t in MOVE_ORDER:
            sp = TABLE_SPECS[t]
            cols = sp["columns"]
            sel = ", ".join(quote_ident(c) for c in cols)
            cur.execute(f"SELECT {sel} FROM {quote_ident(t)} ORDER BY {quote_ident(sp['pk'])}")
            rows = []
            row_meta = []
            for raw in cur.fetchall():
                vals = [normalize(sp["types"][cols[i]], raw[i]) for i in range(len(cols))]
                canonical = canonical_row(vals)
                rows.append(canonical)
                pk_idx = cols.index(sp["pk"])
                row_meta.append([pk_text(vals[pk_idx]), row_hash(canonical)])
            with open(out / "tables" / f"{t}.jsonl", "w", encoding="utf-8") as f:
                for r in rows:
                    f.write(r + "\n")
            seq = None
            if sp["auto"]:
                cur.execute("SELECT pg_get_serial_sequence(%s, %s)", (quote_ident(t), sp["pk"]))
                seq_name = cur.fetchone()[0]
                if not seq_name:
                    raise SystemExit(f"missing sequence for {t}")
                cur.execute(f"SELECT last_value, is_called FROM {seq_name}")
                lv, called = cur.fetchone()
                if lv is None:
                    raise SystemExit(f"sequence {seq_name} returned no last_value")
                seq = {"last_value": str(int(lv)), "is_called": bool(called)}
            tables.append({
                "name": t, "pk": sp["pk"], "columns": cols, "count": len(rows),
                "rows": row_meta, "sequence": seq,
            })
            total += len(rows)
        manifest = {
            "version": 1,
            "created_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": "postgres",
            "order": MOVE_ORDER,
            "tables": tables,
        }
        manifest["sha256"] = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"export: {len(tables)} tables, {total} rows, sha256={manifest['sha256']} -> {out}")
        for t in tables:
            if t["sequence"]:
                print(f"  sequence {t['name']}: last_value={t['sequence']['last_value']} is_called={t['sequence']['is_called']} rows={t['count']}")


if __name__ == "__main__":
    main()
