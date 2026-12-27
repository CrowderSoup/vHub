# Build plan in slices

Assumption for ordering: the recommended shared vUpload Worker (or a test double
implementing its `/v1` API) exists as an external prerequisite for the Photos slice;
until it does, Photos can be developed against the fake HTTP/R2 double and the
local store. The Worker uses one entrypoint/router, D1 migrations, R2 bindings and
static assets; slices after the Foundation freeze shared interfaces so they can run
in parallel without editing the same files.

Each slice should have its own tests (unit + route-contract HTTP tests with a test
D1/R2 and fixtures) and be mergeable/deployable behind the existing hostname only
when the route set is complete; slices can be tested independently before final
cutover.

## Slice 0 — Foundation, schema, sessions/cookies, static, auth shell

**Prerequisites / deliverables:**
- Worker project scaffold (`wrangler`/Blood config), routes dispatcher matching
  exact paths/trailing slashes from Appendix A (client routes; admin decision
  pending), `config` equivalents, environment/secret bindings, local test harness
  (Miniflare/D1 local/R2 local; no browser).
- D1 migration(s) from `DATA.md`: all application tables, partial unique indexes,
  indexes; migration/seed tooling for fixture mode and cutover import script.
- Request middleware equivalents: security headers/HTTPS redirect (prod), session
  cookie (`__Host-sessionid`), CSRF cookie/token and validation, flash messages,
  `hub_access` / `household_required` / `admin_required` helpers (behavior from
  CONTRACT.md, incl. 403 no-household, 404 non-admin, shell redirect), `vhub_device`
  cookie lookup helper contract (implementation can live in Devices slice, but
  middleware interface and `last_seen_at` update contract frozen here).
- Static asset serving from `static/` (templates, `hub.js`, `board.js`, `idle.js`,
  `busy.js`, CSS, htmx, fonts, icons, webmanifest), base layouts and auth templates
  (`base.html`, `_auth.html`, `accounts/login.html`, `hub/no_household.html`,
  `households/invite_gone.html`, allauth layout, socialaccount pages), 500 page.
- Routes in this slice: `/healthz` (and ASGI/Worker early path), `/`, `/login/`,
  `/logout/` (POST), `/accounts/login/` redirect, `/accounts/logout/`,
  `/accounts/oidc/<provider>/login/` + callback (OIDC/PKCE, user/socialaccount
  creation/update, username/claims behavior, `user_logged_in` invite accept hook
  contract), `/accounts/inactive/`, `/accounts/3rdparty/...` and legacy `/accounts/
  social/...` redirects (unless owner approves dropping them), plus `/admin/` only
  if retained. Implement Django-compatible session serialization/signing if
  preserving `django_session` (or document forced re-login).
- Tests: route inventory snapshot equals expected 140/approved subset; cookie
  attributes/names; CSRF 403; healthz; OIDC flow with fake Pocket ID; session/device
  cookie fixtures; static serving; 500 page meta refresh.

**Files:** worker entry/router, `worker/db/migrations/*`, `worker/lib/session*`,
`worker/lib/auth*`, `worker/lib/access*`, `worker/routes/auth*`, `worker/templates/
base*`/auth layouts, static copy, test harness. **Must be first**; other slices
depend on its helper signatures and schema.

## Slice 1 — Pairing and device authentication (can run parallel with Slice 2 after Slice 0)

**Deliverables:** `/pair/` (request reuse, code/QR generation, session key
`pairing_device_code`), `/pair/poll` (JSON statuses, one-time token handover, cookie
attributes; decide/fix method guard and raw-token storage per BUGS.md), `/activate/`
(GET/POST admin approve/deny, normalization, rate limit 10/10 min with 429/400 HTML
and messages), device lookup middleware behavior (`device_for`, revoked filter,
5-minute `last_seen_at`), QR SVG generation (candidate JS library; scan tests),
device cookie compatibility tests (migrated hash -> existing raw cookie works).
Touches only device routes/libs/templates (`devices/*`, pairing/lib, activate/pair
templates, QR helper). Tests: end-to-end pairing (test client), replay/expiry/deny,
rate-limit window, revoked screen redirect, migrated-token lookup, QR decode.

## Slice 2 — Shared upstream data layer + cache/background engines (can run parallel with Slice 1)

**Deliverables (no HTTP routes except maybe internal helpers):**
- vTodo client (`sources/live` semantics: Token auth, workspace header, statuses
  cache, tasks/projects/workspaces/assignees parsing/filtering/sorting, PATCH
  complete, 5 s timeout, `SourceError` mapping) and vJournal client (Bearer auth,
  lists index/get/ops, conflict retry once, per-list error isolation, exact error
  parsing), fixture source for dev/tests, `fetch_all` bounded concurrency.
- Cache/background engine using DO/D1/KV as in HARD-PARTS.md: hub read cache with
  generation invalidation (30 s TTL), single-flight refresh, calendar parsed cache
  metadata, weather cache, status slug cache, failure backoff/stale-while-revalidate.
- Calendar fetch/parse/recurrence engine (JS library + timezone handling + caps),
  weather Open-Meteo forecast/geocode/mapping/moon phase, daylight astral
  replacement, `state` computations (tiles, visible lists merge/override/hide,
  `today_for`, week/agenda/peek rows).
- Tests: upstream client contract tests using fake fetch/HTTP server (exact
  requests/headers/params, status/error mapping, fields), source filters/sorts,
  cache generation invalidation, single-flight/stale/backoff, calendar parity
  corpus, weather mapping/moon, daylight parity incl polar/fallbacks, week/peek.
Touches only source/calendar/weather/daylight/state/lib modules; no templates/routes.
Parallel with Slice 1 (disjoint files).

## Slice 3 — Hub read screens, chores, lists, weather partial, SSE (needs Slice 2; can run in parallel with Slice 4 and 5 after shared interfaces frozen)

**Deliverables:** `/hub/` Home (tiles, Everyone, list cards, agenda summary, board
teaser, weather, error text), `/hub/week/`, `/hub/day/everyone/` and `/hub/day/
<id>/`, `/hub/lists/<uuid>/`, POST `/hub/lists/<uuid>/items` (partial HTML + error
handling; fix BUGS.md source-error handling), POST `/hub/chores/<id>/done` (exact
204/404/502 + cache invalidation), `/hub/weather`, `/hub/events` SSE through DO
fingerprint/broadcast with 10 s checks, 30-min close/retry 5000/keepalive; HTML
templates for these screens with exact DOM hooks (`data-chore`, data attrs, HTMX
attributes) consumed by existing `hub.js`/CSS.
Tests: route contract tests for HTML shape/status/headers/redirects, cache/read
freshness, Error cases (404/502/500 fixed), SSE chunks/retry/keepalive/close and
changed event, layout script hooks. Files: `hub` routes/templates/home, week, day,
list, `_list_body`, state glue, weather partial, live/SSE handler; does not edit
board/device/photo/household modules (Home template consumes Board model/tag
interface frozen with Slice 4; if running parallel, agree Board model/tag file names
before starting).

## Slice 4 — Board sharing (needs Slice 0; can run parallel with Slice 3 and Slice 5 after interfaces frozen)

**Deliverables:** Board persistence/DO or D1 strategy (revision increments, idempotent
add by client UUID, MAX_POINTS/point validation/clamping, MAX_STROKES, delete/restore
soft-delete, clear `upto` + batch, restore-cleared, changes since, purge schedule),
routes `/hub/board/`, `/hub/board/strokes`, `/strokes/delete`, `/strokes/restore`,
`/clear`, `/restore-cleared`, `/changes`; board SVG template tag (path generation
and thinning identical), `board.html` data attributes/`json_script` format, board
card on Home (agreed partial/helper), purge cron/DO alarm fix.
Tests: all `tests/test_board.py` cases translated, concurrency (two adds distinct
revisions, idempotent retry, max strokes race fixed, duplicate board fixed), restore
window/purge, format/validation 400/409/204/JSON shapes, HTML SVG output. Files:
`boards/*` routes/models/storage/template tag, `hub/board.html`, board-related Home
partial (coordinate with Slice 3; no other shared files).

## Slice 5 — Household, settings, invites, email (needs Slice 2 for catalog; can run parallel with Slices 3/4 after Slice 0/2)

**Deliverables:** `/household/` GET/POST ops (invite, add/remove calendar,
revoke_device, revoke; admin-only checks, messages/redirects/Location exact),
`/household/settings/` GET/POST ops (save_chores, save_people, add_member,
remove_member, save_lists, find_place, set_place, save_weather; validation and
messages, session `place_results` behavior), `/invite/<token>/` GET (open/expired/
accepted 404 page, login card with next, authenticated accept atomic/idempotent),
email sending via Resend HTTP replacement with exact subject/body/link/expiry/
`emailed_at`/fallback; cascades/FK behavior; date formatting; calendar add URL
validation/webcal rewrite/secret masking.
Tests: route contract tests (GET/POST status/redirect/body/messages), all
`tests/test_invites.py`/`test_settings.py`/calendar add-remove cases, email fake
assertions, expired/used invites, multi-household/idempotent accept, task/people
settings catalog errors. Files: `households` routes/settings/invites/email,
`households/*` templates, `templates/_account_nav.html` if not in Slice 0; no hub
board/photos/device route files (device revoke uses frozen updater from Slice 1).

## Slice 6 — Photos and Idle slideshow (needs Slice 0 and vUpload/R2 prerequisite; can run parallel with Slices 3/4/5 if hub context helper and templates are frozen)

**Deliverables:** `/photos/` GET/POST (multipart limits 40 files/30 MiB each,
conversion pipeline via chosen Cloudflare Images/service or binding, HEIC/JPEG/PNG/
WebP/MPO, EXIF orientation/removal, WebP <=1920 quality 82, original discarded,
storage to vUpload Worker/R2, `SlideshowPhoto` row creation, errors/messages,
orphan cleanup fix), `/photos/<id>.webp` streaming with ETag/304/immutable headers/
404/502 and access control, POST hide/delete (`_can_change`, safe delete), `/hub/
idle/` screen (config get_or_create, photos ordering/hidden, night logic, grid/
board slide data attributes, weather/date hooks, idle.js compatibility), idempotent
upload/store failure behavior. Storage adapter interface from Slice 0 (fake double
for tests + real vUpload client, 3-step PUT semantics + retries/streaming).
Tests: image fixtures (JPEG orientation 6, HEIC, PNG/WebP, GIF rejected, malformed,
>max size, 40-file boundary), upload errors/quota/delete failures, ETag/304/cache/
length/stream/disconnect, household isolation, hide/delete permissions, idle HTML
night/day/board slide, orphan cleanup. Files: `photos/*` routes/processing/store,
`photos/manage.html`, `hub/idle.html` + idle-specific template hooks; no other hub
screens or household/board/device files.

## Slice 7 — Contract hardening, cutover rehearsal, data migration verification

**Deliverables:** full route parity test against CONTRACT.md (all client routes,
headers, cookies, redirect locations, JSON shapes/order, error bodies including
HTML forms/text, static asset references), session/device-cookie survival test with
real exported fixtures, D1 import rehearsal + row/ID/FK/hash verification,
old-URL redirects, CSRF/security/edge cases, BUGS.md fixes verified, observability
(logging/tracing without leaking secrets), performance smoke (image streaming,
SSE, upstream cache), deploy/cutover runbook (DNS/TLS unchanged; keep old app
read-only; smoke checks; rollback). This slice touches integration/test/config files
and should run after Slices 3–6 are merged (or be split into independent test-only
PRs); no new product files except fixes found.

## Parallelism summary

- **Slice 0** blocks everything (shared router/schema/auth/access/static/templates).
- After Slice 0: **Slice 1 (devices/pairing)** and **Slice 2 (shared data/cache/
  calendar/weather/daylight/state)** are disjoint and can run in parallel.
- After Slice 2 (and Slice 0): **Slice 3 (hub screens/lists/SSE)**, **Slice 4
  (board)**, and **Slice 5 (household/settings/invites/email)** can run in parallel
  provided the frozen shared files are not edited; agree the Board model/SVG tag
  interface and hub context helper signature before starting. **Slice 6 (photos/
  idle)** can also run in parallel once the hub context helper, base template and
  storage adapter interface exist (it owns `hub/idle.html` and photo files; it
  should not edit Slice 3’s home/week/day/list templates). If Home/Idle template
  partials need coordination, land the template include contract in Slice 0.
- **Slice 7** last, or its contract tests can be written incrementally per slice;
  cutover rehearsal waits for all slices.
