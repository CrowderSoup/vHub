# Moving vHub from Django/Postgres to D1

Nothing here reads production credentials; run against a frozen export or a throwaway Postgres
rehearsal (`dev/check_end.py` does the latter with made-up rows, including deleted highest ids and
an empty table whose sequence is past zero).

## Files

- `export.py` — read-only export from Postgres (`DATABASE_URL`), normalized to D1's text/int/real
  shapes, canonical JSONL in PK order plus row SHA-256 hashes and every sequence's
  `last_value`/`is_called` in `manifest.json`. **Website sessions (`django_session`) are not
  exported.** Tables: users, social accounts, email addresses, households, members, lists,
  invites, slideshow config/photos, devices, boards/strokes, calendars.
- `load.py` — calls protected `/_load/*` routes (header `x-loader-token`, `LOADER_TOKEN`) in
  repeatable batches; `--stop-after N` interrupts and rerunning the same command resumes. It then
  verifies every row by content in both directions, seeds `sqlite_sequence` from the Postgres
  sequences, links Antigen accounts from `--mapping`, and only then opens the app (`/_load/open`).
  Before open, normal requests get `503`; load routes refuse once the app has been opened.
- `reset.py` — gives up a started load (`--run` names it) so a newer export can be loaded; refused
  once the app has been opened, also when it is closed again.
- `verify.py` — re-run content verification and open, or `--no-open` to stop verified/closed.
- `spec.py` — shared table definitions, mapping parser and canonical hashes.
- `nightly.py` — optional local fetch of the Worker-written latest R2 export using the vSuite
  common backup read-only client (`BACKUP_S3_*`); verifies it with common `check_export.py`.
- `restore.py` — puts the app back from its backup into a new, empty D1 and bucket: `port/RESTORE.md`.
- `restore_local.py` — checks the FORMAT.md export with common `check_export.py`, loads every table
  into an empty SQLite database created from `migrations/*.sql`, restores `sequences` into
  `sqlite_sequence` (including empty tables and deleted high ids), and verifies every table by
  content both ways.
- The Worker cron (`0 3 * * *`) writes a consistent snapshot export in `vSuite-blood/common/backup/FORMAT.md`
  layout to the `vhub-files` R2 bucket under `exports/<run>/` and `exports/latest.json`, with read-back
  verification before publishing and retention of 30 days plus the newest three verified runs.
  `vhub_export_snapshot_rows` (migration 0008) holds one statement's snapshot and is paged by PK keyset
  (`ord > after`, never OFFSET); missing rows/tables fail the export and leave the previous latest.

## Mapping file

JSON object with an `issuer` and `accounts` list (a plain list is also accepted). Every
`users_user` account must be mentioned; an account absent from the mapping makes `finish` fail
with `unmapped: [ids]` and the app stays closed. Linked entries create one Antigen link
`(issuer, sub) -> account_id`; accounts with no email may be explicitly `{"account_id": 3,
"unlinked": true}` and linked later by hand or by first verified-email sign-in.

```json
{
  "issuer": "https://id.crowder.cloud",
  "accounts": [
    {"account_id": 1, "sub": "antigen-sub-1"},
    {"account_id": 2, "unlinked": true}
  ]
}
```

## Commands

```sh
cd vHub-blood
DATABASE_URL=postgresql://... .venv/bin/python worker/move/export.py --out ~/vhub-move/export
cd worker
DATABASE_URL=postgresql://... ../.venv/bin/python move/load.py --url http://127.0.0.1:8790 --dump ~/vhub-move/export \
  --mapping /tmp/mapping.json --run move-YYYY-MM-DD --token-file ~/.vhub-loader-token
DATABASE_URL=postgresql://... ../.venv/bin/python move/verify.py --url http://127.0.0.1:8790 --dump ~/vhub-move/export \
  --run move-YYYY-MM-DD --token-file ~/.vhub-loader-token --no-open

BACKUP_S3_ENDPOINT=... BACKUP_S3_ACCESS_KEY_ID=... BACKUP_S3_SECRET_ACCESS_KEY=... \
  python3 move/nightly.py --bucket vhub-files --out ~/vhub-move/nightly
python3 move/restore_local.py --dump ~/vhub-move/nightly --check-empty-db ~/vhub-move/restore.sqlite
# The home server fetches the same latest verified export via vSuite-blood/common/backup/backup.py
# (`vhub` enabled in apps.json); restore_local.py uses the same FORMAT.md export root.
```

`dev/check_end.py` runs the full rehearsal: throwaway Postgres -> export -> load (missing mapping
stops; interrupted run resumes) -> verify/open -> paired screen at old address -> Worker cron export to R2/check_export/home-server fetch/
restore next ids/consistency/failure/retention -> corrupt-row verification failure keeps the app closed.
