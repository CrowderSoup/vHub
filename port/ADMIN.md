# Replacing Django admin: laptop commands

Django admin pages are dropped (`RULES.md` "Also decided"). The staff-only page named in
`IDEAS.md` is not built (IDEAS says not until asked); daily work is a command run from Aaron's
laptop against the protected `POST /_ops/action` route (`OPS_KEY` secret, header `X-Ops-Key`;
route answers 404 when the key is empty or wrong). Implementation: `worker/ops/vhub-ops.py`,
`app/end_routes.blood`; checks: `worker/dev/check_ops.py`.

```sh
export VHUB_URL=https://hub.crowder.cloud
export VHUB_OPS_KEY_FILE=~/.vhub-ops-key

python3 worker/ops/vhub-ops.py list-users                 # ids, emails, active flags, Antigen links
python3 worker/ops/vhub-ops.py list-households            # members, active devices, open invites
python3 worker/ops/vhub-ops.py list-members 1             # member ids, roles, linked user/email
python3 worker/ops/vhub-ops.py list-devices 1             # paired screens, approver, last seen, revoked
python3 worker/ops/vhub-ops.py list-invites 1             # ids/emails/roles/expiry (never tokens)

# Link an account that has no email (or the mapping missed), by hand:
python3 worker/ops/vhub-ops.py link-account <user_id> <antigen_sub> [--issuer https://id.crowder.cloud]
python3 worker/ops/vhub-ops.py unlink-account <user_id> [--issuer https://id.crowder.cloud]

# Daily repair / security:
python3 worker/ops/vhub-ops.py revoke-device <device_id>  # unpair a lost Kitchen screen
python3 worker/ops/vhub-ops.py revoke-invite <invite_id>  # cancel an open invite
python3 worker/ops/vhub-ops.py check-photos               # is every photo's file in vUpload (after a restore)
```

Other daily jobs:
- Nightly backup: the Worker cron (`0 3 * * *`) writes a verified `FORMAT.md` export to the
  `vhub-files` R2 bucket (`exports/latest.json`, 30-day plus newest-three retention), read back
  before publishing; the home server's `vSuite-blood/common/backup/backup.py` fetches it once it is switched on
  (`port/CUTOVER.md`, step 6). At any other moment: `worker/move/export_now.py`. To fetch/verify locally and prove restore:
  `BACKUP_S3_ENDPOINT=... BACKUP_S3_ACCESS_KEY_ID=... BACKUP_S3_SECRET_ACCESS_KEY=... python3 worker/move/nightly.py --bucket vhub-files --out ~/vhub-move/nightly`
  then `python3 worker/move/restore_local.py --dump ~/vhub-move/nightly --check-empty-db ~/vhub-move/check.sqlite`,
  and `rm -r ~/vhub-move` afterwards. After losing the database: `port/RESTORE.md`.
- Household names/people/roles, chores mapping, lists, calendars, weather and photos stay in the
  normal household/settings pages (admins already manage them there); no admin page is needed.
- The Django data move itself and its verification are in `worker/move/README.md` and
  `port/CUTOVER.md`; broken state is fixed by rerunning the same load before opening (the Worker
  refuses to serve while a move is loading/failed).

- Rollback after opening: close with `worker/move/close.py`, dry-run and apply with
  `worker/move/back.py --apply` (see `port/CUTOVER.md` section 5); conflicts are listed and never
  overwritten. Both use `LOADER_TOKEN` from the environment or a token file, never the command line.
