#!/usr/bin/env python3
"""Prove a nightly backup loads into an empty SQLite database built from worker/migrations.

Creates the database from the numbered migrations, inserts every row from the nightly dump,
verifies every row by content (canonical JSON) in both directions, and refuses on any
difference. Used by the nightly backup rehearsal; not a production cutover tool.
"""
import argparse, hashlib, json, sqlite3, sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spec import MIGRATIONS, canonical_row, row_hash


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dump", required=True)
    ap.add_argument("--check-empty-db", required=True, help="path for a new empty SQLite database")
    args = ap.parse_args()
    dump = Path(args.dump).resolve()
    db_path = Path(args.check_empty_db).resolve()
    if db_path.exists():
        if db_path.stat().st_size != 0:
            raise SystemExit(f"refusing to overwrite non-empty database {db_path}")
        db_path.unlink()
    manifest = json.loads((dump / "manifest.json").read_text(encoding="utf-8"))
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys=OFF")
    for f in sorted(MIGRATIONS.glob("*.sql")):
        conn.executescript(f.read_text(encoding="utf-8"))
    total = 0
    problems = []
    for t in manifest["tables"]:
        name = t["name"]
        cols = t["columns"]
        lines = (dump / "tables" / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()
        if len(lines) != t["count"]:
            raise SystemExit(f"{name}: file has {len(lines)} rows, manifest says {t['count']}")
        sel = ",".join('"' + c.replace('"', '""') + '"' for c in cols)
        placeholders = ",".join("?" for _ in cols)
        for line in lines:
            vals = json.loads(line)
            if len(vals) != len(cols):
                raise SystemExit(f"{name}: row width mismatch")
            # Keep huge integers exact; all values come from JSON canonical rows.
            conn.execute(f'INSERT INTO "{name}" ({sel}) VALUES ({placeholders})', vals)
        total += len(lines)
        # Verify by content in both directions using SQLite's canonical json_array.
        got_lines = [r[0] for r in conn.execute(f'SELECT json_array({sel}) FROM "{name}" ORDER BY rowid').fetchall()]
        exp_counter = Counter(lines)
        got_counter = Counter(got_lines)
        if exp_counter != got_counter:
            missing = list((exp_counter - got_counter).elements())[:3]
            extra = list((got_counter - exp_counter).elements())[:3]
            problems.append(f"{name}: missing={missing} extra={extra}")
    conn.commit()
    conn.close()
    if problems:
        for p in problems[:20]:
            print("restore FAILED " + p, file=sys.stderr)
        raise SystemExit(1)
    print(f"restore ok: {len(manifest['tables'])} tables, {total} rows verified by content in {db_path}")


if __name__ == "__main__":
    main()
