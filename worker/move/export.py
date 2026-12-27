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
from common import private_files, write_private

# Source tables intentionally left behind (all standard Django/allauth hulk), each with a reason.
NOT_MOVED_TABLES = {
    "django_migrations": "Django migration bookkeeping; D1 has numbered migrations",
    "django_content_type": "Django admin/content-type metadata; admin pages are dropped",
    "auth_permission": "Django admin permissions are dropped (RULES.md admin pages go)",
    "auth_group": "Django admin groups are dropped (RULES.md admin pages go)",
    "auth_group_permissions": "Django admin permissions are dropped (RULES.md admin pages go)",
    "users_user_groups": "Django admin groups are dropped (RULES.md admin pages go)",
    "users_user_user_permissions": "Django admin permissions are dropped (RULES.md admin pages go)",
    "django_admin_log": "Django admin audit log is dropped (RULES.md admin pages go)",
    "django_session": "Website sessions do not move (owner decision 2026-12-26)",
    "socialaccount_socialtoken": "SOCIALACCOUNT_STORE_TOKENS=False; expected empty/disabled",
    "socialaccount_socialapp": "Provider config is settings, not DB; expected empty",
    "account_emailconfirmation": "Email verification is disabled; expected empty",
    "devices_pairingrequest": "Pairing requests are short-lived (10 min); existing screens live in devices_hubdevice",
}

try:
    import psycopg
except ImportError:  # allow CI venv via uv
    psycopg = None


def quote_ident(s):
    return '"' + s.replace('"', '""') + '"'


def read_source(database_url):
    """One read-only snapshot: (manifest, {file name: bytes}, isolation). Writes nothing."""
    if psycopg is None:
        raise SystemExit("psycopg is required (run with vHub's Python environment)")
    files = {}
    with psycopg.connect(database_url) as pg:
        pg.read_only = True
        pg.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        cur = pg.cursor()
        cur.execute("SHOW transaction_isolation")
        iso = cur.fetchone()[0]
        if iso != "repeatable read":
            raise SystemExit(f"source snapshot is not REPEATABLE READ: {iso!r}")
        # Verify the source schema: expected moved tables present, extra tables only allowlisted.
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY table_name")
        rows_tables = cur.fetchall()
        if not rows_tables:
            raise SystemExit("source has no public tables")
        actual = {r[0] for r in rows_tables}
        moved = set(MOVE_ORDER)
        missing_tables = sorted(moved - actual)
        extra_tables = sorted(actual - moved - set(NOT_MOVED_TABLES))
        if missing_tables:
            raise SystemExit("source is missing moved tables: " + ", ".join(missing_tables))
        if extra_tables:
            raise SystemExit("source has unexpected tables (not in the not-moved list with reasons): " + ", ".join(extra_tables))
        # verify every moved table exists with the expected columns
        for t in MOVE_ORDER:
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position", (t,))
            cols = [r[0] for r in cur.fetchall()]
            if set(cols) != set(TABLE_SPECS[t]["columns"]):
                raise SystemExit(f"source table {t} columns differ: {cols}")
        tables = []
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
            files[f"tables/{t}.jsonl"] = "".join(r + "\n" for r in rows).encode("utf-8")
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
        manifest = {
            "version": 1,
            "created_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": "postgres",
            "order": MOVE_ORDER,
            "tables": tables,
        }
        stable = {"version": 1, "source": "postgres", "order": MOVE_ORDER, "tables": tables}
        manifest["sha256"] = hashlib.sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        files["manifest.json"] = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        return manifest, files, iso


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--database-url", default=os.environ.get("DATABASE_URL", ""))
    args = ap.parse_args()
    if not args.database_url:
        raise SystemExit("DATABASE_URL or --database-url is required (never commit credentials)")
    private_files()
    manifest, files, iso = read_source(args.database_url)
    write_private(args.out, files)
    tables = manifest["tables"]
    print(f"export: {len(tables)} tables, {sum(t['count'] for t in tables)} rows, sha256={manifest['sha256']} -> {args.out}")
    print(f"source snapshot isolation={iso}, not-moved allowlist={len(NOT_MOVED_TABLES)} tables")
    for t in tables:
        if t["sequence"]:
            print(f"  sequence {t['name']}: last_value={t['sequence']['last_value']} is_called={t['sequence']['is_called']} rows={t['count']}")


if __name__ == "__main__":
    main()
