#!/usr/bin/env python3
"""Restore a Worker-written nightly export (vSuite common/backup/FORMAT.md) into an empty
SQLite database built from worker/migrations.

The export is checked with common/backup/check_export.py first. Every application table in
BACKUP_ORDER plus the `sequences` table must be present; rows are loaded into all tables,
sqlite_sequence is set from the exported source sequences (not MAX(id)), and every table and
sequence is verified before the command succeeds. A missing table/row, bad checksum or bad
sequence is a failure, never treated as the end of the dump.
"""
import argparse, json, shutil, sqlite3, sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
COMMON = HERE.parents[2] / "vSuite-blood" / "common" / "backup"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(COMMON))
try:
    import check_export
except ImportError as e:
    raise SystemExit(f"cannot import vSuite common check_export.py from {COMMON}: {e}")
from spec import BACKUP_ORDER, BACKUP_SPECS, MIGRATIONS
from common import private_files


def die(msg):
    raise SystemExit("restore FAILED: " + str(msg))


def parse_bool(v, where):
    if isinstance(v, bool):
        return v
    if isinstance(v, int) and v in (0, 1):
        return bool(v)
    die(f"{where} must be a boolean")


def load_export(dump):
    try:
        info = check_export.check_export_dir(dump, "exports/", "vhub")
    except Exception as e:
        die(str(e))
    latest = json.loads((dump / "exports" / "latest.json").read_text(encoding="utf-8"))
    manifest = json.loads((dump / latest["manifest"]).read_text(encoding="utf-8"))
    expected_tables = set(BACKUP_ORDER) | {"sequences"}
    tables = {}
    for t in manifest.get("tables", []):
        name = t.get("table")
        if name in tables:
            die(f"duplicate table {name}")
        if name not in expected_tables:
            die(f"unknown table {name}")
        rows = []
        for p in t.get("pieces", []):
            text = (dump / p["key"]).read_text(encoding="utf-8")
            for line in text.split("\n"):  # not splitlines(): it also splits on U+2028 and U+0085
                if line.strip():
                    rows.append(json.loads(line))
        if len(rows) != t["rows"]:
            die(f"table {name} has {len(rows)} rows, manifest says {t['rows']}")
        tables[name] = rows
    missing = sorted(expected_tables - set(tables))
    if missing:
        die(f"export is missing table(s): {', '.join(missing)}")
    return info, tables


def parse_sequences(rows, auto_tables):
    out = {}
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            die(f"sequences row {i} is not an object")
        name = row.get("name")
        if not isinstance(name, str) or not name:
            die(f"sequences row {i} has no name")
        table = name[:-7] if name.endswith("_id_seq") else name
        if table not in auto_tables:
            die(f"sequences row {i} names unknown table {table!r}")
        if table in out:
            die(f"duplicate sequence for {table}")
        lv = row.get("last_value")
        if isinstance(lv, bool) or not isinstance(lv, int) or lv < 0:
            die(f"sequence {name} last_value must be a non-negative integer")
        called = parse_bool(row.get("is_called"), f"sequence {name} is_called")
        floor = lv if called else lv - 1
        if floor < 0:
            die(f"sequence {name} floor {floor} is negative")
        out[table] = {"name": name, "last_value": lv, "is_called": called, "floor": floor}
    missing = [t for t in auto_tables if t not in out]
    if missing:
        die(f"export is missing sequences for: {', '.join(missing)}")
    return out


def canonical_db_row(row, columns):
    return json.dumps({c: row[c] for c in columns}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def canonical_export_row(obj, columns, table, idx):
    if not isinstance(obj, dict):
        die(f"{table} row {idx} is not an object")
    if set(obj) != set(columns):
        missing = sorted(set(columns) - set(obj))
        extra = sorted(set(obj) - set(columns))
        die(f"{table} row {idx} columns differ (missing={missing}, extra={extra})")
    return json.dumps({c: obj[c] for c in columns}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def main():
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--dump", required=True, help="export root containing exports/latest.json and pieces")
    ap.add_argument("--check-empty-db", required=True, help="path for a new empty SQLite database")
    args = ap.parse_args()
    dump = Path(args.dump).resolve()
    db_path = Path(args.check_empty_db).resolve()
    if db_path.exists():
        if db_path.stat().st_size != 0:
            die(f"refusing to overwrite non-empty database {db_path}")
        db_path.unlink()
    private_files()
    info, tables = load_export(dump)
    auto_tables = [t for t in BACKUP_ORDER if BACKUP_SPECS[t].get("auto")]
    sequences = parse_sequences(tables["sequences"], auto_tables)

    # Validate every non-sequence table's row shape before touching the database.
    for table in BACKUP_ORDER:
        columns = BACKUP_SPECS[table]["columns"]
        for i, row in enumerate(tables[table]):
            canonical_export_row(row, columns, table, i)

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        for f in sorted(MIGRATIONS.glob("*.sql")):
            conn.executescript(f.read_text(encoding="utf-8"))
        total = 0
        for table in BACKUP_ORDER:
            columns = BACKUP_SPECS[table]["columns"]
            rows = tables[table]
            if not rows:
                continue
            sel = ", ".join('"' + c.replace('"', '""') + '"' for c in columns)
            marks = ",".join("?" for _ in columns)
            params = [[row[c] for c in columns] for row in rows]
            conn.executemany(f'INSERT INTO "{table}" ({sel}) VALUES ({marks})', params)
            total += len(rows)
        # Restore source sequence floors, including empty tables whose sequence is ahead of MAX(id).
        for table in auto_tables:
            seq = sequences[table]
            columns = BACKUP_SPECS[table]["columns"]
            pk = BACKUP_SPECS[table]["pk"]
            max_id = 0
            for row in tables[table]:
                v = row.get(pk)
                if isinstance(v, int) and not isinstance(v, bool) and v > max_id:
                    max_id = v
            if seq["floor"] < max_id:
                die(f"sequence {seq['name']} floor {seq['floor']} is below max {pk} {max_id} in {table}")
            conn.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
            if seq["floor"] > 0:
                conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, seq["floor"]))
        conn.commit()
        # Verify every row by content in both directions and every sequence floor.
        problems = []
        for table in BACKUP_ORDER:
            columns = BACKUP_SPECS[table]["columns"]
            expected = Counter(canonical_export_row(row, columns, table, i) for i, row in enumerate(tables[table]))
            sel = ", ".join('"' + c.replace('"', '""') + '"' for c in columns)
            got = Counter()
            for raw in conn.execute(f'SELECT {sel} FROM "{table}"'):
                row = dict(zip(columns, raw))
                got[canonical_db_row(row, columns)] += 1
            if expected != got:
                missing = list((expected - got).elements())[:2]
                extra = list((got - expected).elements())[:2]
                problems.append(f"{table}: missing={missing} extra={extra}")
        for table in auto_tables:
            seq = sequences[table]
            cur = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
            got = int(cur[0]) if cur else 0
            if got != seq["floor"]:
                problems.append(f"{table}: sqlite_sequence {got}, expected {seq['floor']}")
        if problems:
            die("; ".join(problems[:20]))
    except BaseException:
        db_path.unlink(missing_ok=True)
        raise
    finally:
        conn.close()
    print(f"restore ok: {info['run']}: {len(BACKUP_ORDER)} tables, {total} rows, {len(auto_tables)} sequences verified in {db_path}")


if __name__ == "__main__":
    main()
