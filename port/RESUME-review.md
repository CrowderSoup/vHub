# Review of 2026-12-27: where vHub stands

Findings: `vSuite-blood/reviews/2026-12-27.md`. Nothing was pushed or deployed.

## Done

| Finding | Commit | What changed |
|---|---|---|
| M5 | 18cdf58 | `move/back.py` puts D1 values in the same form as the old rows before comparing |
| S4 | be16bfb | no move state means 503; only development opens itself |
| M10 | 39d27fc | going back deletes first, then inserts and updates |
| M18 | e997a28 | `closed` refuses `begin` by its state; an opened or closed app can't be marked failed |
| S2 | 2935011 | `SIGNUP_OPEN` is `1` by default, runbook updated |
| M13 | c3694fb | `move/reset.py` and `/_load/reset`, only before opening; `open` only from `verified` |
| M15 | 1832d17 | `load.py` and `restore.py` split on newlines only |

All seven were real. Each test failed before its fix and passes after it. M5, S4, M10, M13, M15 and M18 are in
`dev/check_review.py` (development off, real pages, throwaway Postgres; about 10 seconds), S2 in
`dev/check_core.py`, the restore side of M15 in `dev/check_end.py`. `check_review.py` was committed whole
with M5, so it only passes completely from 1832d17 on.

## After the review: M14, M19 and the trial on Cloudflare (`vSuite-blood/trial/small/REPORT.md`)

| Point | Commit | What changed |
|---|---|---|
| M19, M14 | up to the one before 6cb14a7 | private exports; `move/restore.py` and `port/RESTORE.md` |
| B | 6cb14a7 | every tool says its own name; Cloudflare refuses Python's |
| A | 03d7567 | verify asks D1 once a page, in both directions; photos ten at a time |
| E | 45aba6c | 250 rows a step; `dev/check_closed_time.py` walks the runbook with D1 as slow as at Cloudflare |
| F | 9ed1ebb | `move/export_now.py`: the nightly export right after opening; one lock with the timer (migration 0009) |
| D, 4 | 0098193 | `port/CUTOVER.md` in the order it was walked |

Every `dev/check_*.py` exits 0 on the last commit (22 files; `check_support.py` is a helper). `check_sky.py` needs `~/.blood/bin` on the PATH.

After the second trial (`vSuite-blood/trial/small2/REPORT.md`): R2 refuses an empty list cursor, so every export was reported as failed (102bce4; `dev/serve.mjs` refuses it too now); measured times in
`port/CUTOVER.md`. Times are compared in one form everywhere (`iso_utc` in `move/spec.py`), so vChat's fault with whole seconds isn't here. The fix ran on Cloudflare in the trial, the rest is local.

## Review 2026-12-28 (small review) and follow-ups

| Finding | Commit | What changed |
|---|---|---|
| H1 | 6966893 | `board_store.blood`: delete/restore/check use `client_id IN (SELECT value FROM json_each(?))`, one bound JSON parameter for up to 500 ids; local test D1 rejects >100 bound parameters like D1 (`dev/serve.mjs`, `dev/check_support.py`); `dev/check_board.py` deletes and restores 500 ids |
| H1, outbox follow-up | eb31927 | `static/hub/board.js`: 503/502/504/429/52x/no connection keep everything in order with growing pause; only repeated 500 on one job after >=1 minute, with a healthy `/healthz` probe, is reported and put aside; a delete never goes before its add answered. `dev/check_board_js.mjs` fake clock: 5 min 503/500/no connection, one bad 500 between good jobs, add then erase |
| H1, query audit | same commits / read | all four apps checked for queries whose bound parameter count grows with input: only `board_store.blood` did (fixed); vChat `Load_step`/`Ops_bind_row` parameters are fixed schema columns, vPages uses `json_each`, vUpload has fixed-parameter statements |
| H2 | eaffbd3 | `end_back_page` answers only while `closed`; after opening only `status`, `export_now`, `close`, `reopen`, and `back_page` once closed are useful (other handlers refuse by state); `port/CUTOVER.md` overwrites/removes `LOADER_TOKEN` after step 6 and says to set a fresh one for going back; `dev/check_review.py` proves back_page refused open and allowed closed |

On those commits: `dev/check_board.py` (all S7 checks) and `dev/check_board_js.mjs` pass on eb31927; `dev/check_review.py` passes; `node tools/static.mjs && artery build --debug` succeeds.

## Open

- Nothing is left of the seven findings.
- `restore_local.py` depends on `vSuite-blood/common/backup/check_export.py` also splitting on newlines only. That was
  already so when this ran, by someone else's change.

Again: `cd worker && export PATH=$HOME/.blood/bin:$PATH && ../.venv/bin/python dev/check_review.py`
