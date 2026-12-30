# Build plan in slices (Blood with Artery)

Layout follows `../vPages-blood-mcp/worker`: app code is Blood in one package,
`worker/app/*.blood` with `worker/app/package.blood` and `worker/app/app.blood`;
`worker/worker.js` is only for what Artery cannot do; settings/bindings live in
`worker/cloudflare.config.ts`; SQL migrations are in `worker/migrations/*.sql`;
checks and stand-ins are Python/JS under `worker/dev/`. No TypeScript or Python app
code in the Worker; existing browser JS (`static/hub/*.js`, HTMX, CSS, fonts/icons)
is kept as-is in `worker/static/`.

All app `.blood` files in the one `vhub` package share a namespace. Every slice owns
files with its own name prefix (`<prefix>_`) and no other slice edits them. S0
creates the package, the frozen shared structs/dispatch (`app/app.blood`,
`app/core_contracts.blood`), and stub route/facade files for later slices
(`app/<prefix>_routes.blood` returning `.None`), so equivalent slices can be built
in parallel without touching `app.blood` or each other. Shared bindings are all
declared once in S0 `cloudflare.config.ts`: D1 `DB`, service binding `VUPLOAD`,
Durable Object namespace(s), Images binding bridge, static assets, cron trigger;
S0 owns `worker.js` and `cloudflare.config.ts` (later slices request additions via
S0's frozen interfaces, not by editing them). Migration files are fixed by name so
parallel slices never number-collide: `0001_core.sql` (S0), `0002_devices.sql`
(S1), `0003_boards.sql` (S7), `0004_photos.sql` (S8), `0005_calendars.sql` (S3).

Proposed tree:

```
worker/
  workspace.blood               # Workspace members ["app", ...], as vPages
  package.json                  # artery config: package vhub, app vhub.Site, layer vhub.Site.Live
  cloudflare.config.ts          # settings and bindings (S0)
  worker.js                     # static/R2 stream, body caps, Images bridge, binding glue, scheduled dispatch (S0)
  app/
    package.blood               # Package { name: "vhub", deps: [artery] }
    app.blood                   # @derive(artery.Routes) Site -> core_handle; routes chain to prefixed routes
    core_contracts.blood        # shared Ctx/types/helper signatures (S0)
    core_*.blood                # S0
    pair_*.blood                # S1
    src_*.blood                 # S2
    cal_*.blood                 # S3
    sky_*.blood                 # S4
    hh_*.blood                  # S5
    hub_*.blood                 # S6
    board_*.blood               # S7
    photo_*.blood               # S8
    idle_*.blood                # S9
    live_*.blood                # S10
    end_*.blood                 # S11
  migrations/
    0001_core.sql 0002_devices.sql 0003_boards.sql 0004_photos.sql 0005_calendars.sql
  static/                       # copied existing vHub static/ (S0)
  dev/
    local.py                    # starts Worker on a test port with temp D1/R2, helpers (S0)
    check_core.py ... check_end.py   # HTTP checks per slice
    fake_upstream.js            # fake vTodo/vJournal/vUpload/OIDC/Open-Meteo/Resend stand-ins (S0, extended only via new files)
    oidc.py                     # Pocket ID stand-in
    gen_calendar_corpus.py      # Python dev-only generator from icalendar/recurring_ical_events (S3)
    calendar_corpus/            # committed ICS + expected occurrence JSON (S3)
    fake_vupload_binding.js     # vUpload service-binding fake (S8 uses S0/S1 vUpload stub)
```

Each slice is sized for one agent session: implementation + Blood unit tests
(`app/<prefix>_tests.blood`, run via `npm test` / `blood test app`) + one HTTP check
script (`python dev/check_<slice>.py`) using `dev/local.py`; no browser required
except optional QR decode tool. A slice is done when its own tests and check pass
against the frozen interfaces; later slices use stub/fake bindings.

## S0 — Core: package, bindings, sessions, auth, static, access (prefix `core_`)

- **Owns:** `worker/workspace.blood`, `worker/package.json`, `worker/worker.js`,
  `worker/cloudflare.config.ts`, `worker/migrations/0001_core.sql` (users,
  socialaccount, account_emailaddress, django_session, households/householdmember/
  householdlist/householdinvite per `DATA.md`), `worker/static/**`,
  `worker/app/{package,app,core_contracts}.blood` and `core_*.blood` (ctx/router,
  session/cookie signing, Django-compatible session decode if owner requires it,
  CSRF helpers, access guards `household_required`/`hub_access`/`admin_required`,
  base/auth/error/500 templates, `/healthz`, `/`, `/login/`, `/logout/`,
  `/accounts/login/` redirect, OIDC login/callback + `user_logged_in` invite hook
  stub, allauth compatibility routes kept per QUESTIONS #1), `dev/{local.py,
  check_core.py,fake_upstream.js,oidc.py}` plus stub files for each later
  prefix. `worker.js` owns static serving/`Cache-Control`, request body caps,
  security headers, scheduled trigger dispatch to `core`/`src`/`vup`, and the
  Images-binding bridge API (Artery has no Images binding service) that S8 calls.
- **Tests:** route inventory subset, redirects, cookie attributes, CSRF 403,
  healthz, OIDC fake login/callback/user upsert/session, 403 no-household, static
  assets match old URLs, 500 meta-refresh page; D1 migrations apply.
- **Blocking:** all slices. **Parallel:** none before it.

## S1 — Device pairing (prefix `pair_`)

- **Depends:** S0. **Can run parallel with:** S2, S4, S7, S8 (after S0).
- **Owns:** `worker/migrations/0002_devices.sql` (devices_hubdevice,
  devices_pairingrequest), `app/pair_routes.blood` (replace stub), `pair_model.blood`
  (codes/hash/claim/approve/deny/revoke, atomic DO or conditional SQL), `pair_cookie.blood`
  (`vhub_device` lookup, 5-minute last_seen, revoked filter), `pair_qr.blood` (QR
  encoder in Blood, M/scale/border/colors/SVG; or call Images-free JS helper only in
  S0 worker.js if needed), `pair_pages.blood` (pair/activate HTML), `pair_tests.blood`,
  `dev/check_pair.py` (end-to-end pairing, POST-only `/pair/poll` with 405 on GET,
  token-once, expiry/deny, rate-limit 10/10min, revoked screen, migrated-hash cookie,
  QR scan/decode). Fix raw `pending_token` storage per BUGS #3 and migrate
  `devices_hubdevice` hashes unchanged.

## S2 — Upstream sources + read cache/background (prefix `src_`)

- **Depends:** S0. **Can run parallel with:** S1, S4, S7, S8.
- **Owns:** `app/src_routes.blood` (stub unless needed), `src_vtodo.blood`
  (statuses/tasks/projects/workspaces/assignees/complete, exact headers/params/fields/
  errors), `src_vjournal.blood` (lists index/get/ops, retry-once 409),
  `src_fixture.blood` (cpu fixture), `src_fetch.blood` (bounded concurrent fetch,
  timeouts), `src_cache.blood` (DO/read cache, generation invalidation, 30 s TTL,
  single-flight refresh/backoff/keep-until primitives), `src_tests.blood` +
  `dev/check_src.py` with fake vTodo/vJournal responses. No templates/routes.
- **Blocking:** S3, S5, S6, S10; S2 freezes cache function signatures S3/S6 use.

## S3 — Calendar parsing and recurrence (prefix `cal_`)

- **Depends:** S2. **Can run parallel with:** S4, S5 after S2.
- **Owns:** `worker/migrations/0005_calendars.sql` (calendars_calendarsource),
  `app/cal_fetch.blood` (webcal rewrite, User-Agent, 10 s timeout, 10 MiB streaming
  cap), `cal_parse.blood` (iCalendar/VEVENT, DTSTART/DTEND/DURATION, VALUE=DATE,
  TZID/UTC/floating/VTIMEZONE using Blood/JS IANA timezone support via
  `Intl`/Artery crypto/time), `cal_recur.blood` (RRULE/EXDATE/RDATE/RECURRENCE-ID
  expansion caps 5000 events, CANCELLED skip, 2-day slack), `cal_events.blood`
  (window today-7d..+8w, cache entry metadata, overlap/all-day/past/sort/labels,
  `agenda_for`, week/peek helpers), `cal_tests.blood`, `dev/check_calendar.py`,
  `dev/gen_calendar_corpus.py` + committed `worker/dev/calendar_corpus/` (ICS and
  expected occurrence JSON generated from the Django app's pinned Python
  `icalendar`/`recurring_ical_events`; includes `tests/test_calendar_live.py`,
  `test_week.py` fixtures plus EXDATE/RECURRENCE-ID/DST/all-day/malformed/RRULE
  bombs). Recurrence is implemented in Blood, not delegated to Python at runtime.

## S4 — Weather and daylight (prefix `sky_`)

- **Depends:** S0 (uses `src_cache` signatures once S2 lands for cache; or local
  pure functions plus cache calls behind frozen S0 contracts). **Can run parallel
  with:** S1, S3, S7, S8 after S0/S2 as applicable.
- **Owns:** `app/sky_weather.blood` (Open-Meteo forecast/geocode, rounding/code
  mapping/moon phase/cache entry, units, errors/backoff), `sky_daylight.blood`
  (civil dawn/dusk -6° equivalent, today+tomorrow spans, fixed night-hours fallback
  including polar/equal/overnight cases, epoch-ms JSON), `sky_tests.blood`,
  `dev/check_sky.py` (fake Open-Meteo; vectors matching `tests/test_daylight.py` and
  weather tests).

## S5 — Household, settings, invites, email (prefix `hh_`)

- **Depends:** S2 (settings catalog), S0. **Can run parallel with:** S3, S4, S7,
  S8 after their deps.
- **Owns:** `app/hh_routes.blood` (`/household/`, `/household/settings/`,
  `/invite/<token>/`), `hh_household.blood` (member/invite/calendar/device ops,
  admin-only checks, messages/redirect locations), `hh_settings.blood` (save_chores,
  save_people/add/remove member, save_lists, weather place/unit ops, validation,
  session `place_results`), `hh_invites.blood` (create/replace invite, token,
  accept atomic/idempotent, invite-by-email hook from S0), `hh_mail.blood` (Resend
  HTTP API exact subject/body/expiry/emailed_at/fallback), `hh_pages.blood` (HTML
  templates), `hh_tests.blood`, `dev/check_household.py`. Tables already in
  `0001_core.sql`.

## S6 — Hub read screens, chores, lists, weather partial (prefix `hub_`)

- **Depends:** S2, S3, S4 (and S0). **Can run parallel with:** S7, S8 after S2–S4
  frozen; S1/S5 independent.
- **Owns:** `app/hub_routes.blood` (`/hub/`, `/hub/week/`, `/hub/day/everyone/`,
  `/hub/day/<id>/`, `/hub/lists/<uuid>/`, POST `/hub/lists/<uuid>/items`, POST
  `/hub/chores/<id>/done`, `/hub/weather`), `hub_state.blood` (tiles/Everyone,
  visible lists override/hide/order, week/peek rows, fixed idle-param parsing),
  `hub_context.blood` (hub base/header/theme/light spans/weather/undo/idle
  attributes shared with S7/S9), `hub_pages.blood` (home/week/day/list/_list_body/
  no-household/weather HTML matching old attributes), `hub_tests.blood`,
  `dev/check_hub.py`. Fixes BUGS #1/#2. Does not implement `/hub/idle/`, `/hub/board/`
  or `/hub/events`.

## S7 — Board (prefix `board_`)

- **Depends:** S0; page template consumes S6 `hub_context.blood` (agree signature
  in S0 `core_contracts.blood`; start with JSON/action routes and fixture HTML, then
  use S6 base when available). **Can run parallel with:** S2–S6, S8.
- **Owns:** `worker/migrations/0003_boards.sql` (boards_board with unique household,
  boards_stroke), `app/board_routes.blood` (`/hub/board/`, `/strokes`,
  `/strokes/delete`, `/strokes/restore`, `/clear`, `/restore-cleared`, `/changes`),
  `board_store.blood` (DO or atomic D1 batch: revision, idempotent client_id,
  validation/clamp/limits, soft delete/clear batch/restore, purge schedule via
  cron/DO alarm), `board_svg.blood` (board card SVG path/thinning), `board_pages.blood`,
  `board_tests.blood`, `dev/check_board.py`. Fixes BUGS #4/#5; all
  `tests/test_board.py` cases + concurrency.

## S8 — Photos, conversion, storage through vUpload service binding (prefix `photo_`)

- **Depends:** S0 (and the shared vUpload Worker contract/service-binding stub; if
  the real vUpload Worker is not ready, S0/S8 use `dev/fake_vupload_binding.js`
  implementing `/v1`). **Can run parallel with:** S1–S7 after S0 (registers
  `0004_photos.sql` fixed).
- **Owns:** `worker/migrations/0004_photos.sql` (slideshowconfig/slideshowphoto),
  `app/photo_routes.blood` (`/photos/` GET/POST, `/photos/<id>.webp`,
  `/photos/<id>/hide`, `/photos/<id>/delete`), `photo_convert.blood` (validate
  format/size/64MP, call S0's Images bridge with scale-down 1920/WebP quality 82,
  metadata handling per QUESTIONS #4, dimensions/size), `photo_store.blood`
  (vUpload Worker service binding client: POST uploads, PUT via binding/R2 signed
  path, complete, get url+stream, delete; orphan cleanup per BUGS #6; local dev
  fallback), `photo_pages.blood` (manage template), `photo_tests.blood`,
  `dev/check_photos.py` (fixtures JPEG orientation/HEIC/PNG/WebP, GIF/TIFF/SVG
  rejected, oversize/limits, vUpload fake errors/quota, ETag/304/Cache-Control/
  Length/stream disconnect, hide/delete permissions, household isolation).

## S9 — Idle screen (prefix `idle_`)

- **Depends:** S6, S8. Small slice.
- **Owns:** `app/idle_routes.blood` (`/hub/idle/`), `idle_state.blood`
  (config get_or_create, hidden photos ordering, night hours, next-up/open count,
  recent board slide helper reading S7 store), `idle_page.blood` (HTML with exact
  data attributes for `idle.js`), `idle_tests.blood`, `dev/check_idle.py`.

## S10 — Live updates/SSE (prefix `live_`)

- **Depends:** S6 (state/screens), S2/S3 (fingerprint). Can start after S6 reads
  exist; small.
- **Owns:** `app/live_routes.blood` (`/hub/events`), `live_fp.blood`
  (fingerprint fields/hash inputs, cached 10 s), `live_sse.blood` (SSE streaming,
  DO per household single-flight/broadcast, retry 5000, changed, keepalive, 30-min
  close), `live_do.blood` if DO class separate, `live_tests.blood`,
  `dev/check_live.py` (fake stream timing, changed event, access).

## S11 — Integration, parity and cutover rehearsal (prefix `end_`)

- **Depends:** all slices. **Owns:** only `end_*.blood` glue/test files,
  `worker/dev/check_end.py` (or combined runner), any test-only additions; touches
  `app/app.blood` only if route chain wiring was stubbed earlier (prefer S0 wire all
  prefixed routes from day one).
- **Work:** full 140-route/approved-subset contract check vs CONTRACT.md (HTML
  shape, cookies, headers, redirects, JSON order, errors), data export/import
  script and rehearsal from a read-only Django fixture (preserve IDs, device hashes/
  cookies, sessions if required), fixture vs live source mode, all BUGS fixes,
  BUGS/QUESTIONS decisions recorded, performance/memory guard (multipart/photos/
  SSE), deploy cutover runbook. One session can be split into `end_contract`/
  `end_move` if needed.

## Parallel ownership matrix

- **Wave 1 after S0:** S1 (`pair_`), S2 (`src_`), S7 (`board_`), S8 (`photo_`),
  S4 (`sky_`, cache contract from S0) can run concurrently; each owns disjoint
  prefixes/migrations/stubs. S0 owns `app.blood`, `core_contracts.blood`,
  `worker.js`, `cloudflare.config.ts`, `dev/local.py`; nobody else edits them.
- **Wave 2 after S2:** S3 (`cal_`), S5 (`hh_`), and S4 if not started; disjoint
  prefixes. S3 owns `0005_calendars.sql`, S5 owns no migration.
- **Wave 3 after S6:** S9 (`idle_`), S10 (`live_`); S6 waits for S2/S3/S4.
- **Last:** S11 (`end_`). S7/S8 templates that use S6's `hub_context` are the only
  cross-slice signatures; freeze their struct fields in S0 `core_contracts.blood`.

## vUpload shared Worker (separate Worker, own slices)

Lives in its own repo/worktree (`vUpload` port branch; not inside vHub), same
layout: `worker/workspace.blood`, `worker/package.json`, `worker/cloudflare.config.ts`
(D1, R2 `FILES`, Durable Object for owner quota), `worker/worker.js` (only binding/
body-stream glue where Artery lacks it), `worker/app/package.blood`,
`worker/app/app.blood`, `worker/migrations/0001_vupload.sql` (`apps`, `files`,
`schema_migrations` equivalent), `worker/app/vup_*.blood`, `worker/dev/check_vupload.py`.
vHub reaches it only through the `VUPLOAD` service binding and
`Authorization: Bearer <VUPLOAD_APP_KEY>` (no public hostname). Slices:

- **V0 — `vup_core_`**: scaffold/config/bindings, D1 `apps`/`files` migration,
  app-key SHA-256 auth/scoping, healthz, JSON/error envelope/no-store, app key
  create/list/rotate tooling, migration smoke tests. One session.
- **V1 — `vup_check_`**: Blood file-type checker matching
  `vUpload/internal/filetype`: magic bytes for images/PDF, text first-64KiB UTF-8/NUL,
  OOXML/ODF ZIP directory + main part/mimetype/macro rejection, part caps and
  ranged-read limit; pure Blood tests with vectors (including from Go tests) and
  zip fixtures. One session; no HTTP.
- **V2 — `vup_upload_`**: `POST /v1/uploads` validation/presign or relay URL,
  `POST /v1/files/{id}/complete` idempotent lock/HEAD/size-type/content check/
  delete-on-reject/upload_missing, `GET /v1/files/{id}`, per-owner quota Durable
  Object (pending+ready reservation), pending >24h sweeper via cron/DO alarm. One or
  two sessions (split complete/check vs quota+sweeper if needed); tests fake R2 +
  real D1/DO with the same error codes/statuses/messages.
- **V3 — `vup_files_`**: `GET /v1/files/{id}/url` (5-min GET, disposition inline
  only raster images, content-type charset, filename RFC 6266, no-store),
  `DELETE /v1/files/{id}` object-then-row, `DELETE /v1/owners/{owner}` looped
  batches, `GET /v1/owners/{owner}/usage`, heartbeat/sweeper trigger,
  app rotate/list admin. One session.
- **V4 — `vup_move_`**: export/import Postgres `apps`/`files` preserving UUIDs/
  owners/content types/status/timestamps, copy Spaces objects to R2 under same
  `<app>/<id>` keys, key hashes/secrets rotation plan, reconciliation counts, and
  service-binding contract check from vHub/vTodo fakes (`dev/check_binding.py`).
  One session.

vUpload prerequisite for S8: V0–V3 service binding contract or
`dev/fake_vupload_binding.js`; integration with the real Worker happens in S11/V4.
If the owner chooses per-app R2 instead (QUESTIONS #3), V1–V4 change; the default
plan assumes shared Worker.
