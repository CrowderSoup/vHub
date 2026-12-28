# Moving vHub: from Django and Postgres to the Worker and D1

Follow it from top to bottom. `worker/dev/check_closed_time.py` runs these same commands in this order on made-up data; `dev/check_end.py`
and `dev/check_review.py` prove what each refuses. When vUpload and vTodo move the same evening, `vSuite-blood/WINDOW-1.md` leads and
this page is vHub's part of it: vHub's photos are in vUpload, and the new vUpload is only reachable for new Workers.

**What protects you.** Until step 5 the new app answers 503 to everybody, also before anything was loaded. It opens only after every row and
sequence was compared with the old database, and after that it can never be loaded again; there is no force option. The old server
and its database are only read, and stay until two weeks after the move.

## How long it is closed

| | 3,000 strokes, 300 photos | five years of a family: 20,000 strokes, 2,000 photos |
|---|---:|---:|
| **measured on Cloudflare**, second trial, 2026-12-28 | **18 s** (export 0.3, load 7.4, verify and open 10.6) | not tried |
| the first trial, 2026-12-27, before the changes below | 282 s | not tried |
| estimated | 22 s (0.2 + 11 + 11) | 66 s (0.6 + 38 + 28) |

The first trial asked D1 once for each row, twice over; that is gone. **The estimate** is `STROKES=20000 PHOTOS=2000 dev/check_closed_time.py`: the real
programs against the local Worker, where each D1 call is made to take 35 ms, each answer to the laptop 180 ms and each question to vUpload 60 ms, as the trial
saw them. The old code would need 2 × 3,322 calls × 35 ms = 233 s for the rows alone under that rule, which fits the 281 s measured. The second trial was a little faster than the estimate.

That is the programs. By hand come stopping (3 minutes), the look in step 5 (10), the export and backup in step 6 (5 to 15) and the names (5). Tell the family
**30 to 45 minutes**. The second trial also measured `back` 2.5 s and 2.6 s with `--apply`, reopen 0.4 s, the export of step 6
44 to 72 s (103 s right after a deploy), a restore from the backup 64 s; the load in steps of 50 rows instead of 250 made it 34 s closed.

## 1. Days before (nobody waits)

- [ ] `python dev/check_*.py` pass on the commit that is deployed.
- [ ] D1 `vhub` and bucket `vhub-files` exist, and `cd worker && npx cf d1 migrations apply` ran: 0001 to 0009, no rows.
- [ ] The Worker is deployed, with its secrets: `SIGNING_KEY`, `OIDC_CLIENT_SECRET`, `VTODO_API_TOKEN`, `VJOURNAL_API_TOKEN`, `VUPLOAD_APP_KEY` (the
      old one), `RESEND_KEY`, `SENTRY_DSN`, `LOADER_TOKEN`, `OPS_KEY`. Leave `VHUB_SIGNUP_OPEN` unset: newly invited people have no account yet, and without an invite an account sees nothing.
- [ ] `hub.crowder.cloud` is a new name, so it points at the new Worker already and says 503. `hub.crowdersoup.com` still points at the old server, with a DNS time to live of 5 minutes or less.
- [ ] The mapping file (`worker/move/README.md`) names every account, linked or `"unlinked": true`. One that is missing stops the load, with its number.
- [ ] A key that may read the bucket `vhub-files`, for step 6. The home server's backup has one too, and its private key is at hand.
- [ ] `worker/move/export.py` ran once against the real database, in a private shell, and its rows were looked at. It only reads.

Don't count on an extra schedule for anything here: one that is deployed 3 minutes ahead never ran at Cloudflare; it takes **20 minutes**, and that would be closed time. Step 6 needs none.

## 2. Terminal (nobody waits)

bash, on the laptop. The folder with the exports is removed when you leave this shell; they hold the family's data and nothing else needs them.

```sh
cd ~/Projects/git.crowdersoup.com/CrowderSoup && export ROOT=$PWD
python3 vSuite-blood/common/backup/private.py          # a new shell; now you are in $PRIVATE
cd $ROOT/vHub-blood
export DATABASE_URL=postgresql://...                    # the old database
export R2_ENDPOINT=... R2_ACCESS_KEY_ID=... R2_SECRET_ACCESS_KEY=...
export TO="--url https://hub.crowder.cloud --token-file $HOME/.vhub-loader-token" RUN=move-$(date +%Y%m%d-%H%M); echo $RUN
```

Write `$RUN` down outside `$PRIVATE`. If a name doesn't reach the new Worker yet, add `--resolve HOST:443:IP` to `TO`; the programs refuse anything that doesn't say it is the new vHub.

## 3. Close the old app (**the family waits from here until step 7**)

Finish photo uploads, hands off for 10 seconds (a tap can still be undone), then in the old app's folder: `kamal app stop`. Check that `kamal app containers` shows nothing
running and the kitchen screen shows no page. The old database stays on. Nothing checks for you that it doesn't change any more except step 5, which then refuses.

If vUpload moves too: stop the old vUpload after vHub, and finish its move up to and including its opening before step 5. Step 5 asks it for every photo.

## 4. Export and load (8 s measured for 3,000 strokes; 39 s estimated for 20,000)

```sh
.venv/bin/python worker/move/export.py --out "$PRIVATE/vhub"
.venv/bin/python worker/move/load.py $TO --dump "$PRIVATE/vhub" --mapping /path/to/antigen-mapping.json --run $RUN --no-verify
```

It has to say `verification skipped`. Cut off halfway? The same command goes on from there. It names accounts that aren't in the mapping? Add them, and run it again. A newer
export after a load was started: `.venv/bin/python worker/move/reset.py $TO --run $RUN`, then a new `RUN`, export and load.

## 5. Verify and open (11 s measured with 300 photos; 28 s estimated with 2,000), then look

```sh
.venv/bin/python worker/move/verify.py $TO --dump "$PRIVATE/vhub" --run $RUN
```

It compares every row in both directions and every sequence, reads the old database once more (somebody still writing there? then it refuses), asks vUpload for every photo, and opens. It has to end with `opened`. Refused:

- **a row differs**: the app stays closed. Reset and load again (step 4); twice the same means a fault: "Not going on".
- **a photo is missing** that was lost long ago: look at it, write its id down, and run this again with `--confirm-old-fault ID`.
- anything else, or the connection dropped: run **this** again, not `load.py`, which only knows a load that is under way.

The new address is open now, but nobody was told. Look, in a private window at `https://hub.crowder.cloud`, and with
`curl --resolve hub.crowdersoup.com:443:EDGE_IP` or a line in `/etc/hosts` at the old name:

- [ ] sign in; members, lists and chores are there; the slideshow shows photos from before; add one and remove it.
- [ ] a paired screen's cookie works at **both** addresses without a redirect.
- [ ] `python3 worker/ops/vhub-ops.py list-households` shows the people and screens that you know.

## 6. The first export and the backup (nobody but the family waits; don't skip it)

<!-- The same command and the same words in every app's runbook. -->
```sh
python3 worker/move/export_now.py $TO --bucket vhub-files
```

It asks the app for its nightly export now, waits until it is published (44 to 72 s in the trial) and checks it with `check_export.py`. After a deploy the minute timer needs about 100 s for its first run: don't deploy in between.
It has to end with
`export ok: vhub run=…`. `the export failed`: read why, and run it again; two never run together.

Right after that, take the loader token away (as vPages does in its step 8): overwrite `LOADER_TOKEN` with a random value kept nowhere,
`cd worker && openssl rand -hex 32 | npx cf secret put LOADER_TOKEN`, and remove `$HOME/.vhub-loader-token`. After opening, the loader
calls that remain are only `status`, `export_now`, `close`, `reopen`, and `back_page` while closed; with the random token none of them are reachable by anyone.

Then on the home server `"enabled": true` for `vhub` in `/etc/vsuite-backup/apps.json`, and the rest of "Switching an app on" in `vSuite-blood/common/backup/README.md`, until it says `vhub: ok` with that run
and `backup ok`. vHub counts as backed up only when vUpload is on and proven too.

**Until here everything can be dropped and nothing is lost. After step 7 going back takes the whole last section. Aaron says go.**

## 7. The name

Point `hub.crowdersoup.com` at the new Worker, and remove the line from `/etc/hosts`. Check the kitchen screen itself: today's chores and a photo. Old pages are sent on to `hub.crowder.cloud`; paired screens and programs stay
where they are. **The family can go on.** Everybody signs in once more, with Antigen; paired screens don't.

Afterwards: watch the errors for half an hour; `exit` the private shell; revoke the key of step 2; commit `"enabled": true` in `common/backup/apps.json`; look the next morning whether the night's export and
backup ran. Keep the old server stopped and its database untouched for two weeks.

## Not going on (before step 7)

Before step 5 there is nothing to undo: start the old app. After step 5: `worker/move/close.py $TO`, `vhub` in the backup to `false` again, then start the old app. An app that was opened can't be loaded again: the next try
needs a new D1 and an empty bucket (`VHUB_D1_NAME`, `VHUB_D1_ID`, `VHUB_BUCKET`).

## Going back (after step 7, up to two weeks; the family waits throughout)

Prepare the terminal as in step 2, with a fresh loader token: overwrite `LOADER_TOKEN` again (never reuse the one from before going back)
with `openssl rand -hex 32`, put that value in `$HOME/.vhub-loader-token`, and deploy/save it with `npx cf secret put LOADER_TOKEN`. The
programs read `$HOME/.vhub-loader-token`; the old token from step 2 is not kept. `back_page` is refused while the app is open and works only after step 1.

1. **Close:** `.venv/bin/python worker/move/close.py $TO`. 503 for everybody, jobs and live updates stop, and the database itself refuses every write, also of a request that was under way.
2. **vUpload first**, if it moved: `move/close.mjs`, then `move/back.mjs` in `vUpload-blood/worker` (`MOVE.md`), and start the old one. vHub only copies the rows of photos. Every app that uses vUpload goes back with it.
3. **Look at the plan:** `.venv/bin/python worker/move/back.py $TO`. It writes nothing. A row that changed on both sides makes it stop: somebody started the old app. What only the old side has is kept.
4. **Do it:** the same with `--apply`. One transaction, every sequence raised, and read again afterwards. If it fails, the old database is unchanged.
5. Start the old app; look at the changed lists, drawings and photos; then the name back, and `vhub` in the backup to `false`.

Changed your mind after closing: `worker/move/reopen.py $TO`. Never with the old app running.

**Doesn't come along:** everybody signs in again. Who only exists in Antigen can't sign in at the old app, which only knows Pocket ID; the command names them. Pairings under way are started again.
Screens that were paired after the move keep working.
