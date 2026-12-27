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

## Proven on 1832d17

Every `dev/check_*.py` exits 0: board, calendar, close_lock, contract, core, end, household, hub, idle, live, ops,
pair, photos, report, review, screens, sky, src. (`check_support.py` is a helper.) `check_sky.py` needs
`~/.blood/bin` on the PATH; without it, it stops with "No such file or directory: 'blood'".
All local. Nothing was tried on Cloudflare.

## Open

- Nothing is left of the seven findings.
- Not in the review, not changed: `fresh_export_check` in `move/common.py` leaves its export of the old database
  in the temp folder (`vhub-fresh-export-*`) each time the app is opened. In a real move that is the family's
  data in plain text on the laptop. It should be removed afterwards.
- `restore.py` depends on `vSuite-blood/common/backup/check_export.py` also splitting on newlines only. That was
  already so when this ran, by someone else's change.

Again: `cd worker && export PATH=$HOME/.blood/bin:$PATH && ../.venv/bin/python dev/check_review.py`
