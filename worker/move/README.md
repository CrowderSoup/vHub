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
- `verify.py` — re-run content verification and open, or `--no-open` to stop verified/closed.
- `spec.py` — shared table definitions, mapping parser and canonical hashes.
- `nightly.py` — external nightly backup (`EXPORT_TOKEN`, protected `/_export/page`) that walks
  every application table and writes `manifest.json` + `tables/*.jsonl`.
- `restore.py` — proves a nightly dump loads into an empty SQLite database created from
  `migrations/*.sql`, verifying every table by content both ways.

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
DATABASE_URL=postgresql://... .venv/bin/python worker/move/export.py --out /tmp/vhub-dump
cd worker
DATABASE_URL=postgresql://... ../.venv/bin/python move/load.py --url http://127.0.0.1:8790 --dump /tmp/vhub-dump \
  --mapping /tmp/mapping.json --run move-YYYY-MM-DD --token-file ~/.vhub-loader-token
DATABASE_URL=postgresql://... ../.venv/bin/python move/verify.py --url http://127.0.0.1:8790 --dump /tmp/vhub-dump \
  --run move-YYYY-MM-DD --token-file ~/.vhub-loader-token --no-open

EXPORT_TOKEN=... python3 move/nightly.py --url https://hub.crowder.cloud --out /backups/vhub-$(date +%F)
python3 move/restore.py --dump /backups/vhub-$(date +%F) --check-empty-db /tmp/vhub-restore.sqlite
```

`dev/check_end.py` runs the full rehearsal: throwaway Postgres -> export -> load (missing mapping
stops; interrupted run resumes) -> verify/open -> paired screen at old address -> nightly export
-> restore into an empty database -> corrupt-row verification failure keeps the app closed.
