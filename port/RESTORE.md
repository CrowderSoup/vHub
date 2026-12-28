# vHub back from its backup

For when the database is lost or damaged. The steps for every app, the form of the command and what it checks are in
`vSuite-blood/common/backup/README.md`, "Restoring an app to Cloudflare". Here is only what is vHub's own.
`worker/dev/check_restore.py` does all of this on this computer, from the encrypted copy alone.

## First: is a restore needed?

If only the content of the D1 database is wrong, its own Time Travel is better: any minute of the last 30 days (7 on the free plan), in place,
nothing to set again. Close first (`worker/move/close.py`), then `npx cf d1 time-travel restore <database id>`. A moment before the `close` also
undoes the closing. For a database that was deleted there is `npx cf d1 undelete <database id>`. Neither could be rehearsed: they don't exist on this
computer. The restore below is for when those don't help.

## How old the data is

The export is made at 03:00 UTC and the backup fetches it afterwards, so what comes back is **up to a day old, plus the time until
that backup ran**. The backup refuses an export older than 36 hours and the monitor alarms, so older than that never goes unnoticed.
The command prints the moment. If the old app still answers, close it and look in its database for what is newer.

## Steps

1. New D1 and new bucket, with other names, and a key for that bucket. `npx cf d1 migrations apply` with `VHUB_D1_NAME`, `VHUB_D1_ID` and
   `VHUB_BUCKET` set to the new ones: all migrations, no rows.
2. The one command. It refuses a database with one row or a bucket with one object; there is no force option.
   ```sh
   python3 worker/move/restore.py --backup /var/backups/vsuite-offsite --identity KEY --target d1=NEW_ID,bucket=NEW_NAME
   ```
   It ends with `RESTORED vhub from <moment>`. If it stops before that, throw both away and start again at 1: the app stays closed (503).
3. Deploy with the same three `VHUB_*` settings, and set the secrets: `SIGNING_KEY`, `OIDC_CLIENT_SECRET`, `VTODO_API_TOKEN`,
   `VJOURNAL_API_TOKEN`, `VUPLOAD_APP_KEY`, `RESEND_KEY`, `SENTRY_DSN`, `LOADER_TOKEN`, `OPS_KEY`. None of them is in the backup. `SIGNING_KEY` may be a new one: only
   a pairing that is under way at that moment has to be started again. The live updates object keeps nothing and needs nothing.
4. **Before the names point there**, take back what was taken back after the export, because the restore undoes it (`port/ADMIN.md`):
   - every screen that was unpaired since: `vhub-ops.py list-devices`, `revoke-device ID`. **Its old cookie works again until you do.**
   - every invite that was cancelled since: `list-invites`, `revoke-invite ID`. One that was accepted since is open again too.
   - everybody who was removed from the household since is in it again, and a sign-out since then is undone, so on a lost computer
     the session works again. Removing a person is done in the app, on the Household page: do that first.
   Ask the family; nothing on the server remembers it any more.
5. `vhub-ops.py check-photos`. The photos' files are in vUpload, which has its own backup of another moment. It names every photo whose file
   isn't there. Delete those on the Photos page and add them again. The other way round, a file without a row, isn't seen by anybody and does no harm.
6. Point the names at it, then `bucket` in the backup's `apps.json` and one proven backup ("Switching an app on"; `worker/move/export_now.py` makes the export at once).

## What people notice

Who was signed in when the export was made still is; paired screens keep working. Gone, and to be done again by hand: everything since the
export in vHub itself: drawings, photos added (add them again), settings, lists shown, invites sent, screens paired, new accounts (sign in
again: an open invite is needed for the household). Chores and lists are vTodo's and vJournal's and aren't touched.

**Going back to Django ends here.** The record of what was moved in isn't in the export, and `back.py` refuses without it.
