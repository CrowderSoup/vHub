# vHub cutover runbook (Django/Postgres -> Worker/D1)

Rules: no production database or credentials from this repo; freeze writes first; the new app
refuses normal requests until a load is verified and opened (`/_load/open`), and refuses to load
again once opened (no force option). Keep the old server and its frozen database until the
rollback window is done.

## 0. Rehearse and preflight (T-1 day)

```sh
cd vHub-blood/worker
node ../../vSuite-blood/common/tools/run.mjs blood test vhub
python3 dev/check_core.py            # plus check_pair/source/calendar/hub/household/idle/live/end/contract/screens/ops
python3 dev/check_end.py             # throwaway Postgres export -> D1 load/verify -> nightly restore
```
- Provision D1 `vhub`, R2 `vhub-files`, vUpload Service binding/App key, Images binding and the
  Worker routes/secrets (`SIGNING_KEY`, `OIDC_CLIENT_SECRET`, `VTODO_API_TOKEN`,
  `VJOURNAL_API_TOKEN`, `LOADER_TOKEN`, `EXPORT_TOKEN`, `OPS_KEY`, optional `RESEND_KEY`,
  `SENTRY_DSN`, `VTODO_API_URL`, `VJOURNAL_API_URL`, origins and issuer per `ADDRESSES.md`).
- Review the cross-app Antigen mapping file: every `users_user` id must be mentioned (linked
  `sub` or explicit `unlinked: true`); an unmentioned account stops the load. Antigen issuer must
  be the Worker's `ISSUER`.
- Confirm vUpload holds the bytes for every `photos_slideshowphoto.file_id`; the move copies
  metadata/ids only. Verify a test paired-screen cookie and a test Antigen sign-in against the
  staged Worker.
- Apply D1 schema once: `cd worker && npx wrangler d1 migrations apply vhub --remote` (0001–0007;
  migrations are numbered and run once).

## 1. Freeze and final export (write pause starts)

1. Put the Django app behind maintenance/read-only (or stop uvicorn) so no writes land; wait one
   undo window (>10 s) for pending chore/board taps and finish photo uploads. Cron/cleanup runs
   during the freeze only in this window; note the freeze timestamp.
2. Export the frozen Postgres snapshot (never production credentials in git):
   ```sh
   cd vHub-blood
   DATABASE_URL=postgresql://... .venv/bin/python worker/move/export.py --out /backups/vhub-cutover-$(date +%Y%m%d-%H%M)
   ```
   The manifest records every row hash and every sequence's `last_value`/`is_called`; verify every
   moved sequence is present (12 auto tables, including empty tables with non-zero sequences).
3. Check the dump has no `django_session` table rows (website sessions do not move) and all 13
   source tables plus the mapping cover every account.

## 2. Load, verify, open

**DNS still points at the old Django server**, so do not send loads/smoke checks to
`https://hub.crowder.cloud` directly. Use the new Worker's own address (its workers.dev/staging
address) if the Worker accepts that host, or keep the production host name and connect to the
Worker edge with `--resolve host:port:worker-edge-ip` (and `curl --resolve` for smoke checks).
The load program first calls `GET /_load/status` and refuses unless it gets the vHub Worker's
JSON identity marker and a closed state; it sends no `begin`/rows to anything else.

```sh
cd vHub-blood/worker
export WORKER_HOST=hub.crowder.cloud
export WORKER_EDGE_IP=$(dig +short "$WORKER_DIRECT_HOST" | head -1)   # new Worker's edge address
DATABASE_URL=postgresql://... ../.venv/bin/python move/load.py --url "https://$WORKER_HOST" --resolve "$WORKER_HOST:443:$WORKER_EDGE_IP" \
  --dump /backups/vhub-cutover-... --mapping /path/to/antigen-mapping.json \
  --run move-$(date +%Y%m%d-%H%M) --token-file ~/.vhub-loader-token --batch 50
DATABASE_URL=postgresql://... ../.venv/bin/python move/verify.py --url "https://$WORKER_HOST" --resolve "$WORKER_HOST:443:$WORKER_EDGE_IP" \
  --dump /backups/vhub-cutover-... --run move-YYYYMMDD-HHMM --token-file ~/.vhub-loader-token
```
- `begin`/`step` are repeatable: if the laptop or connection drops, rerun the same command and it
  replays completed steps (`--stop-after N` rehearses interruption). Do not change the dump/run
  mid-load.
- `finish` refuses missing mapping accounts with a list and leaves the app closed; fix the mapping
  and rerun (the failed run is cleared on begin). `verify` compares every row by content in both
  directions and the sequence floors. Before `open`, the command exports the frozen old Postgres
  again in a new REPEATABLE READ transaction and requires identical table hashes and sequences
  (a changed row, sequence or extra unexpected source table refuses to open).
- `open` also checks every `photos_slideshowphoto` row against the new vUpload (`GET /v1/files/<id>`
  via the `VUPLOAD` binding): each `file_id` must exist, be `ready`, and have owner
  `household:<household_id>`. Missing/pending/wrong-owner files refuse open with the photo ids and
  reasons. A known old fault is allowed only when confirmed by photo id or file id:
  `--confirm-old-fault <id>` (repeat or comma-separated). `open` runs only after all checks pass. Normal requests get
  `503` until `open` succeeds.
- On success the response says `load complete and opened`. If verification fails, the app stays
  closed (`state=failed`); no force open route exists.

## 3. Smoke checks, then switch DNS

1. Before changing DNS, smoke-check the Worker with `curl --resolve "$WORKER_HOST:443:$WORKER_EDGE_IP"
   -fsS https://$WORKER_HOST/healthz` -> `ok`, plus `/login/`, admin sign-in and a paired kitchen
   screen at **both** addresses (a paired `vhub_device` screen must never be redirected from
   `hub.crowdersoup.com`). Use the same `--resolve` for any host-name-sensitive check; after DNS
   moves, repeat without `--resolve` against both hosts.
2. Run the operator list commands in `port/ADMIN.md` (users/links, household members, device
   count, open invites); verify counts match the export.
3. Move both hostnames (`hub.crowder.cloud` and `hub.crowdersoup.com`) to the Worker. Keep DNS
   TTL low beforehand; the same Worker answers both origins, old GET/HEAD HTML redirects to the
   new origin, programs/paired screens stay at the old address. Do not retire the old server yet.
4. Lift the freeze only after the new Worker is verified/open; the old Postgres stays read-only.

## 4. Pause time (real-size rehearsal)

Rehearsal with a realistic family shape (1 household, 5 accounts/members/lists/invites, 3
devices/calendars, 300 photo metadata rows, 1 board with 3,000 strokes = 3,330 rows) on the
local Miniflare Worker and throwaway Postgres: full `export.py` + `load.py --batch 50`
(78 step calls + 14 verify calls + begin/finish/open = ~95 HTTP calls, verifying every row and
sequence) took **0.9 s locally**. On Cloudflare each Worker/D1 call adds network/D1 latency;
budget ~100–250 ms per call => **about 10–25 s for load+verify**, plus <2 s Postgres export and
a few seconds for smoke checks. Plan a **5–10 minute maintenance window**; the write pause itself
should be **under 1 minute**. The default `--batch 20` sends ~190 calls (~20–50 s remote); use
`--batch 50` for the cutover (D1 bound-parameter limits are per statement, not per batch).

## 5. Way back (rollback)

The old Django server and frozen Postgres snapshot stay untouched through the window.
1. If anything fails **before `open`**: do nothing on the old side; the new Worker stays `503`.
   Fix and rerun the load/verify, or abandon the new Worker and repoint DNS to the old server.
2. If a problem appears **after `open`**: freeze new writes first (stop traffic/DNS to Worker),
   capture the new D1 changes with `EXPORT_TOKEN=... python3 worker/move/nightly.py --url ... --out
   /backups/vhub-rollback-...` (restorable/readable; any writes made after open are only in D1,
   not in the frozen Postgres). Repoint DNS to the old server and lift its freeze. Replay/reconcile
   the captured changes by hand if needed; do not delete the old snapshot until the rollback
   window closes. Old signed-in website sessions need Antigen sign-in; paired screens keep their
   device cookie/token hash either way.
3. After the window: keep both addresses served by the Worker per `ADDRESSES.md`; scheduled
   nightly exports + restore proof continue; old server can be retired only after sign-off.
