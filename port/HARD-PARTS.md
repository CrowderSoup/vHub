# vHub hard parts and Workers replacements

Each section says what the current code protects/guarantees, where it is, and a
concrete Workers/Blood replacement. Line references are this checkout. Items marked
**Verified** were inspected/run; concurrency/bug details that were not executed are
marked **Read**.

## 1. Transactions, `transaction.atomic`, `select_for_update`

vHub has no interactive transaction API in D1. Every multi-statement read-modify-
write below becomes one SQL statement, a D1 `batch()` (atomic statement group where
D1 guarantees rollback; verify D1 batch autocommit semantics), a database trigger, or
a Durable Object that serializes the operation. Do not port code as multiple awaited
D1 queries.

| Location | What it protects | Replacement |
|---|---|---|
| `apps/boards/models.py:62-68` `_next_revision` uses `select_for_update().get(pk=self.pk)`, called inside each board mutation; `add_stroke` atomic `:73-82`, `delete_strokes` `:84-91`, `restore_strokes` `:93-102`, `clear` `:104-116`, `restore_cleared` `:127-139` | Serializes revision increments per board so two screens drawing at once get distinct revisions; all stroke writes/soft-deletes and batch tagging commit together; `add_stroke` idempotency by `(board, client_id)`; max 3000 visible strokes; clear batch restore and count check | **Preferred: Durable Object per board/household** (SQLite or in-memory state + storage) serializing all mutations, or D1 `batch()` containing `UPDATE boards_board SET revision=revision+1, updated_at=? WHERE id=? RETURNING revision` + `INSERT ... SELECT ... WHERE NOT EXISTS (client_id)` and a conditional insert for max count. D1 has no `SELECT FOR UPDATE`. Do the existing-id check and count/insert in one SQL/trigger or DO to avoid race: current code checks `existing` and visible count **before** `_next_revision()` lock (`:74-77`, `:96-100`, `:133-135`), so concurrent requests can exceed `MAX_STROKES` and a retried duplicate can hit `IntegrityError` -> 500 instead of returning existing. Put unique `(board_id,client_id)` and idempotent upsert/ignore logic in one statement; `clear(upto)` must mark `rev <= upto` and purge old deleted rows; `last_cleared()` can be a select ordered by deleted_rev with `clear_batch IS NOT NULL AND deleted_rev IS NOT NULL`; purge should be cron/D1 batch too (currently only called in `clear`, `models.py:115`, see `BUGS.md`). |
| `apps/devices/pairing.py:20-34` `start()` (`transaction.atomic` around `PairingRequest.objects.create` loop, catches `IntegrityError` for code collision) | Draws a unique 8-char user code/device code hash; retries on collision | D1 `INSERT` with UNIQUE on `user_code`/`device_code_hash` in loop (retry on constraint error), or DO/sequence. No interactive transaction needed; ensure code generation uses `crypto.getRandomValues` with same alphabet (`CODE_ALPHABET = ABCDEFGHJKMNPQRTUVWXY346789`, 8 chars formatted `XXXX-XXXX`) and token 32 random bytes URL-safe. |
| `apps/devices/pairing.py:48-64` `approve()` `@transaction.atomic`, `select_for_update()` on request; sets status/device/pending_token | Approving a pending, unexpired pairing request atomically creates `HubDevice` and records token/device/status; prevents two admins approving same code/race | Durable Object per pairing request (or D1 batch with conditional `UPDATE pairing_requests SET status='approved',... WHERE id=? AND status='pending' AND expires_at > ?` + `INSERT` device in same batch; if update affects 0 rows reject). Same issue: raw token is stored in `pending_token` (`:61-63`); instead encrypt/store hash-derived scheme or keep a short-lived DO secret; see `BUGS.md`. |
| `apps/devices/pairing.py:73-89` `claim()` `@transaction.atomic` + `select_for_update()` request by device_code_hash | First poll of approved request returns token exactly once, status flips `approved -> claimed`, clears `pending_token`; denies/expired/pending statuses | One conditional `UPDATE pairing_requests SET status='claimed', pending_token='' WHERE device_code_hash=? AND status='approved' RETURNING pending_token` (or DO) plus check for denied/expired/pending; ensure atomic handover and expiry check (`expires_at` vs now). If using encrypted pending token, decrypt inside DO/Worker only on winning claim. |
| `apps/devices/views.py:67-77` `deny()` update; `pairing.py:108-109` revoke device update | Conditional status change/revocation; simple single UPDATE statements | Plain D1 `UPDATE ... WHERE status='pending'` / `UPDATE ... SET revoked_at=? WHERE id=? AND revoked_at IS NULL`; no transaction needed. |
| `apps/households/invites.py:50-60` `create_invite()` `transaction.atomic` deletes old open invites for same household+email (case-insensitive) and inserts new | "One open invite per address per household: a new one replaces the old", so old link stops working atomically | D1 `batch()` or DO per household: delete open matching normalized-email rows + insert; case-insensitive `email__iexact` requires normalized email column or `COLLATE NOCASE`/lower() index consistent with existing rows; enforce token unique. |
| `apps/households/invites.py:99-127` `accept()` `@transaction.atomic` + `select_for_update()` invite row; membership lookup/claim/create; accepted_at/by update | Joining via invite link/email sign-in is idempotent/safe under concurrent accepts; doesn't create duplicate membership for same user+household; claims seeded member row when unowned; last sort_order | Durable Object per household (or D1 DO per user/household lock) with `UPDATE invites ... WHERE id=? AND accepted_at IS NULL` conditional or unique indexes (`one_membership_per_user`, invite accepted_at logic) in a batch. Reads/writes: existing membership -> reuse; else if `invite.member_id` and member.user_id null -> update user/role; else insert member with next sort_order; set accepted_at/accepted_by if null. D1 unique `(household_id,user_id) WHERE user_id IS NOT NULL` prevents duplicate; handle conflict by re-reading membership. |
| `apps/households/management/commands/seed_cpu.py:33-76` `@transaction.atomic handle` | All household/member/list upserts from JSON file commit together | One-off D1 import/seed script using D1 batch/transaction; admin command only, not web traffic. Must preserve update_or_create semantics by keys (`slug`, household+vtodo_assignee_id, household+vjournal_list_id). |
| `apps/households/settings_views.py:154-168` `save_people` `transaction.atomic()` loop over POST member order/name/color/assignee/sort_order | Saves all people ordering/fields together, no partial update if a DB error | D1 `batch()` of UPDATEs (or single JSON/CTE update if needed); validation/catalog checks happen before batch; ordering list indices from POST. |
| `apps/households/settings_views.py:205-225` `save_lists` `transaction.atomic()` loop over list order/shown/name | Saves all list rows together (create/update `HouseholdList` per posted id; hidden/order/name) | D1 `batch()` upserts keyed by `(household_id, vjournal_list_id)` with dedupe/absence logic; offered list check from upstream before DB batch; use `ON CONFLICT(household_id,vjournal_list_id) DO UPDATE` for existing/new shown rows. (Current code reads `existing` before transaction and skips some ids; keep same behavior.) |
| `apps/households/views.py` POST ops (invite/calendar/device/revoke) | Each op is single-row create/update/delete, not wrapped in atomic; FK/cascade/post-save effects immediate | Single D1 statements; for `invite` call the create_invite transaction replacement; delete cascades if FKs enforced, otherwise explicit child deletes (invites member cascade, device etc). |
| `apps/hub/views.py:137-139` `complete_chore` no transaction, but `forget_reads` finally bumps cache generation | Not a DB transaction; ensures cache invalidation even on SourceError | See cache section; do invalidation in DO/D1 atomic counter update in finally after upstream call. |

Also in vTodo/vUpload (outside this app but relevant to shared Worker choice):
`vTodo-blood/apps/attachments/services.py:171-189` uses atomic for attachment row + activity
record; vUpload uses `pg_advisory_xact_lock` per `(app, owner)` and `SELECT ... FOR
UPDATE OF f` for quota/complete (`vUpload/internal/db/db.go` `CreatePending`, `LockFile`);
a vUpload Worker needs a DO or serialized SQL reservation to keep quota exact.

## 2. Threads, executors, async/sync seams, processes

vHub is one uvicorn process (`Dockerfile:25`, `scripts/start.sh:28-30`) with sync
Django views running in ASGI worker threads plus explicit thread pools:

- **`apps/hub/background.py`**: `ThreadPoolExecutor(max_workers=2)` (`:28`), global
  `_inflight` dict/`_lock`/`_Flight` (`:29-36`), `refresh(key, fn, *args)` (`:39-83`)
  queues at most one job per key and returns immediately; `run_once(key, fn, *args)`
  (`:86-115`) runs synchronously unless joining an existing flight or claiming a
  queued one; jobs make HTTP calls only, close old DB connections if they opened any
  (`:53-64`), tests replace `submit` (`:118-120`). Called from `weather.py:147-150`
  and `agenda.py:162-176` for stale-while-revalidate.
  **Workers replacement**: no process-wide threads/memory. Use Cloudflare
  **Queues/cron triggers** or `ctx.waitUntil()` for background refreshes, plus a
  single-flight mechanism: Durable Object per feed/place key with an `alarm`/lease
  row (or DO in-memory state) that ensures one refresh at a time and stores
  `fresh_until`/`keep_until`/`failed_until` + parsed result (DO SQLite storage) or
  KV/D1 with optimistic lock. For foreground reads, return stale immediately and
  `waitUntil` the refresh; on cold cache, wait on the same DO promise/lock or do the
  fetch in the request (bounded by timeout). Keep a failure backoff and retain last
  good value until `keep_until`; do not run long sleeps in a Worker isolate without
  DO alarms.
- **`apps/sources/__init__.py:78-87` `fetch_all(fn, items)`**: when >1 item uses
  `ThreadPoolExecutor(max_workers=min(8,len(items)))` and `pool.map`; called for
  vTodo per-project task fetches (`live.py:62-70`), vJournal multiple list gets
  (`vjournal.py:58-70`), and settings catalogs? (`workspaces/projects/assignees`
  sequential). It makes one blocking HTTP call per item concurrently.
  **Workers replacement**: `Promise.allSettled`/bounded `Promise.all` with fetch
  timeouts and **bounded concurrency** (Cloudflare Workers per-request connection
  limit is 6 simultaneous outbound connections; subrequest quota is finite; a
  household could have many lists/projects). Use a small semaphore pool (<=6) or a
  DO/Queue fan-out if lists are large; retain one-failing-list-does-not-fail-others
  behavior for vJournal (`vjournal.py:62-69`) and same abort/error semantics for
  vTodo (first `SourceError` fails whole `fetch_all` currently; worker can
  `Promise.all` or match first rejection). `requests.Session` connection reuse in
  `sources/__init__.py:133-147` (`_clients`) / `store.py:175-186` (`_stores`) is
  automatic in `fetch`; don't port sessions.
- **`apps/hub/live.py`**: `_fp_locks` dict of per-household `threading.Lock`
  (`:63-72`) around `fingerprint` cache fill; `events()` is async SSE view using
  `StreamingHttpResponse`, `sync_to_async(fingerprint, thread_sensitive=False)`
  (`:97`), `await asyncio.sleep(10)` loop for 30 minutes (`:99-114`), `close_old_connections`
  before stream (`:94-96`). Protects against thundering herd of 10 s fingerprints
  across open screens and holds connection open.
  **Workers replacement**: **Durable Object per household** serializes fingerprint
  computation and alarms every 10 s (or computes on demand with 10 s cached value)
  and fans out SSE/WebSocket notifications; Worker request can stream SSE from DO
  via `ReadableStream`/`TransformStream`, emit `retry: 5000`, `event: changed`,
  keepalive comments, close at 30 min. Cloudflare Workers streaming/hanging GET
  duration and CPU limits (SSE wall time counts differently; use paid plan/DO alarm
  pattern, don't sleep in Worker isolate); EventSource reconnects naturally. Same
  fingerprint inputs/semantics can hash stable JSON instead of Python `repr` (client
  only cares equality; tests can be adapted).
- **`apps/photos/views.py:97-153` `_PhotoStream`**: custom async iterable with
  `threading.Lock`, read/close state machine and `sync_to_async(self._read_one,
  thread_sensitive=False)` so each upstream chunk read runs off the event loop
  thread and upstream response is closed safely on early disconnect; used by
  `image` (`:155-177`) to stream vUpload/Spaces download chunks while Django
  `StreamingHttpResponse` is returned.
  **Workers replacement**: `Response` with a `ReadableStream` backed directly by R2
  `get(key).body` / vUpload download fetch response body; `TransformStream`/cancel
  handler to cancel reader/upstream on client disconnect; set `Content-Type:
  image/webp`, `ETag: "<file_id>"`, `Cache-Control: private, max-age=31536000,
  immutable`, `Content-Length` when known (R2 object size known; don't set if
  transformed/encoded compression changes). Handle `If-None-Match` -> 304 with
  same headers; handle upstream/stream failure by cutting stream/logging (or 502
  before headers if open fails). No worker threads needed.
- **`apps/observability/profiling.py:93-140`**: wall-clock sampler starts a
  `threading.Thread` per sampled request for four endpoints (`WALL_CLOCK_ENDPOINTS`,
  `:100`) to sample stacks every 10 ms; Sentry middleware etc. **Workers**: drop or
  replace with Cloudflare Workers Analytics Engine/Tail Workers/observability
  (traces/logs); no Python thread sampling.
- **`apps/sources/fixture.py`**: process-global `_shared` with `threading.Lock`,
  in-memory writes (`:23-60`, `:74-173`). Dev/test only; replace with static fixture
  data in Worker/tests or D1-backed fixture state; don't run mutable shared fixture
  in production.
- **Django sync views under ASGI / `requests.Session` / `sync_to_async`**: every
  sync view blocking on requests/DB is run by Django in a threadpool. Workers are
  single-threaded event loop per request; all DB (`env.DB`), fetch, R2 calls must be
  awaited/async promise-based; no `requests`, no blocking sleeps. Bundle HTML
  templates/static assets into Workers Assets/R2/static binding or precompile
  templates to JS functions; keep output byte-compatible HTML/CSS/JS.

## 3. Background refresh and in-process cache

`config/settings.py` defines no `CACHES`, so Django uses its default
`LocMemCache` (per-process memory, no invalidation across processes/isolates). Every
cache use below disappears with Worker isolates; Workers have multiple isolates and
no shared in-process memory. Use Cloudflare **Durable Objects** for strongly
consistent generation/counters/single-flight, **KV** for eventually consistent
read-heavy data with expiry >=60 s, **Cache API** per-colo (not invalidatable
globally), **D1** for small shared cache table with `expires_at` and explicit
invalidation, or **R2** for large parsed values. Prefer DO per household/feed for
the read cache + generation counter so writes can invalidate immediately.

- **`apps/hub/state.py:50-80`** read cache:
  - `_generation(household)` key `hub-gen:<pk>` (default 0); `forget_reads` increments
    (if absent sets 1, no TTL) (`:58-69`); `_cached(household,name,fetch,fresh)`
    key `hub-read:<pk>:<gen>:<name>`, TTL `READ_TTL=30s`, bypassed read on
    `fresh=True`, sets cache with value, does not cache exceptions (`:71-79`).
    Used by `chores_for` key `chores:<workspace>:<projects>:<today>` (`:82-88`),
    `upcoming_for` key `upcoming:<workspace>:<projects>:<today>:<until>` (`:91-96`),
    `visible_lists` keys `lists:*` (no configured rows => all source lists) or
    `lists:<ids comma>` (`:119-136`). `forget_reads` called after complete_chore and
    add_item (`hub/views.py:137-138,177`). **Protects**: avoids hitting vTodo and
    vJournal for Home→Day→Home within 30 s; generation bump makes writes visible
    immediately; exceptions not cached so outage retries next request.
    **Replacement**: DO per household storing `generation` and cached entries with
    `expires_at=now+30s` (or KV keyed by generation for read-heavy entries, but KV
    eventual consistency breaks "write visible immediately"; D1 table
    `hub_read_cache(household_id, name, gen, value_json, expires_at)` with delete
    when bumping gen works strongly and survives isolates; DO is cleaner for atomic
    `incr`/delete). On write, increment generation/delete entries in same
    DO/batch; pass `fresh` to bypass read.
- **`apps/hub/live.py:31-88`** fingerprint cache: key `hub-fp:<pk>`, TTL
  `FINGERPRINT_TTL=10s`; per-household in-process lock; `compute_fingerprint`
  reads chores/lists fresh (also populates read cache), photo pks, board pk+rev,
  calendar cached-only, hashes. **Replacement**: DO per household holds last
  fingerprint + computed_at=+10s + alarm every 10 s/on request; single-threaded DO
  serializes concurrent `/hub/events` checks; broadcast changed to SSE clients in
  DO, or client SSE rechecks from DO. This avoids both in-process lock loss and
  duplicate upstream calls.
- **`apps/sources/live.py:52-60`** status slug cache: key
  `vtodo-done:<workspace_id>`, TTL 1 h; caches first `is_done` status slug.
  **Replacement**: DO per workspace or D1/KV (KV min TTL 60s is fine for 1 h);
  fallback on status fetch errors remains SourceError. Key should include API base
  URL/token identity if multiple configs in tests; production one workspace.
- **`apps/calendars/agenda.py:32-44,91-179`** calendar feed cache: key
  `ics-events:<sha256(url)>:<tz>` storing `{window:[start,end], events:[(title,s,e,all_day)]|None,
  fresh_until, failed_until, keep_until}`; constants `FEED_TTL=600s`, `FAIL_TTL=120s`,
  `KEEP_TTL=86400s`, window today-7d..today+8w (or around requested range),
  `MAX_EVENTS=5000`, `MAX_FEED_BYTES=10 MiB`, timeout 10 s. Logic serves stale
  events while refresh in background; failed refresh keeps last good until
  `keep_until`; failures backoff `failed_until`; covers requested range or refetches;
  `cached_only=True` for fingerprint queues refresh if missing/out-of-window (and
  not in backoff) and returns None. **Replacement**: DO per feed+tz (stores parsed
  events, window, freshness/backoff + alarm; serializes refresh; serves stale and
  schedules alarm) or R2 JSON + D1 metadata + cron trigger; KV possible but needs
  careful stale/backoff metadata and case per key. DO value up to 128KB? DO SQLite
  storage supports up to 5GB/DO for many events; >128KB KV value limit 25MiB; use DO
  storage or R2 for up to 5000 events.
- **`apps/hub/weather.py:21-27,109-151`** weather cache: key
  `weather:<lat:.3f>:<lon:.3f>:<timezone>:<fahrenheit int>`, entry
  `{value: Weather|None, fresh_until, keep_until}`; `FRESH_TTL=900s`,
  `FAIL_TTL=300s`, `KEEP_TTL=21600s`; stale value served while background refresh;
  failure keeps last value until keep_until; failure with no old value caches None
  with FAIL_TTL; geocoding results stored in session not cache. **Replacement**: DO
  or KV/D1 keyed by rounded location+timezone+unit; stale-while-revalidate via DO
  alarm/`waitUntil`; preserve identical rounding/units and emoji/weather-code map
  and moon phase logic (`weather.py:29-71`).
- **`apps/devices/views.py:17-19,67-77`** pairing failure limiter: key
  `pair-fail:<user.pk>`, `cache.get` checked >=10, `cache.set(key, count+1, 600s)`
  on each wrong/expired code; successful approve/deny doesn't reset; returns 429
  page once >=10 until key expires (sliding window because each set resets TTL).
  **Replacement**: DO per user or D1 table `pair_failures(user_id, failures,
  expires_at)` updated atomically (`INSERT ... ON CONFLICT DO UPDATE`) with window
  semantics; or Cloudflare Rate Limiting rules (but exact UX/status/body must
  match: 429 HTML activate page with message).
- **`apps/crowdersoup` module-level client caches** `apps/sources/__init__.py:136-147`
  (`_clients`), `apps/photos/store.py:175-186` (`_stores`) are connection/session
  reuse caches, not data caches; drop in Workers (global fetch connections are
  managed; create per-request clients if needed).
- **`apps/sources/fixture.py`** memory writes described above.

## 4. Photo conversion (Pillow, HEIC, EXIF orientation/removal, WebP)

Current pipeline `apps/photos/processing.py:13-56`, called per uploaded file in
`apps/photos/views.py:45-94`:

- Accepted declared image formats from Pillow: JPEG, PNG, WebP, HEIF (via
  `pillow_heif.register_heif_opener()` at import), MPO (multi-picture JPEG);
  GIF is rejected (not in `ACCEPTED_FORMATS`; verified test
  `tests/test_photos.py:36-43`); any other Pillow format rejected with `NotAPhoto`.
  `Image.MAX_IMAGE_PIXELS = 64_000_000` guards decompression bombs (Pillow raises
  `DecompressionBombError`, caught); `Image.open` errors caught
  (`UnidentifiedImageError`, `OSError`, `ValueError`). A file over 30 MiB is
  rejected before processing (`settings.py:219`, `views.py:54-56`); max 40 files
  request (`DATA_UPLOAD_MAX_NUMBER_FILES=40`, `settings.py:224`).
- JPEG/MPO: `img.draft("RGB", (max_edge,max_edge))` tries half/quarter/eighth DCT
  decode to save memory/time (`processing.py:43-46`).
- `ImageOps.exif_transpose(img)` applies EXIF Orientation and removes orientation tag
  from image; then `img.thumbnail((1920,1920), Image.Resampling.LANCZOS)`
  (`PHOTO_MAX_EDGE` default 1920) preserves aspect ratio, only shrinks; converts
  non-RGB/RGBA to RGBA if any band letter includes `"A"` else RGB (palette GIF not
  accepted; PNG P with transparency might convert to RGB losing transparency because
  `getbands()` for P is one band; note behavior); saves WebP with
  `quality=82, method=4`, **without** passing `exif=` or `icc_profile=`, so all EXIF
  including GPS/camera data and ICC profile are dropped; returns bytes, width,
  height, `content_type="image/webp"` (`processing.py:47-54`). Original file is
  never stored (`README.md:43-48`); row stores dimensions and byte size
  (`views.py:77-84`). Display copy served through vHub proxy with immutable cache
  (`photos/views.py:21-24,155-177`). A 4000×3000 EXIF orientation 6 input becomes
  1440×1920 WebP; verified test `tests/test_photos.py:13-23`; HEIC input verified
  test `tests/test_photos.py:26-33`.

**Workers options:**

1. **Cloudflare Images (recommended: Images binding for conversion, store only the
   WebP output in vUpload/R2)** — visual equivalence is sufficient; byte-for-byte
   equality with Pillow is not required. Official docs read 2026-12-26:

   - **Input formats/limits** ([Limits and formats](https://developers.cloudflare.com/images/get-started/limits/)):
     Images accepts PNG, JPEG, GIF (including animations), WebP (including
     animations), SVG, AVIF (Enterprise), **HEIC**, and TIFF (first page). The
     Images binding is the relevant path: “the maximum input size for `.input()` is
     20 MB” (same page, “Limits for the Images binding”). Our current upload limit
     is **30 MiB** (`PHOTO_MAX_UPLOAD_BYTES`, `settings.py:219`), which is over the
     binding’s 20 MB cap. The remote-images limits table says 100 MB file size,
     100 MP area (excluding animated GIFs), and 12,000 px dimension excluding
     WebP/AVIF; hosted images 10 MB, 100 MP, same dimension rules. Our Pillow
     `Image.MAX_IMAGE_PIXELS` rejects over **64,000,000 pixels** (64 MP)
     (`processing.py:20`); 64 MP is below 100 MP, so vHub must keep its own 64 MP
     check (and reject SVGs/GIF/TIFF/AVIF to retain `ACCEPTED_FORMATS`) rather than
     rely on Cloudflare’s larger limits. For 30 MiB inputs we need a decision in
     `QUESTIONS.md`: lower the accepted upload size/pre-convert client-side below
     20 MB or use a fallback converter for files between 20 MB and 30 MiB.
   - **EXIF rotation**: the [Features page](https://developers.cloudflare.com/images/optimization/features/#metadata)
     (`metadata`) states: “When supported by the source format, Cloudflare applies
     embedded color information and orientation before filtering output metadata.”
     Re-encoding through `.transform({fit:"scale-down", width:1920, height:1920})`
     (or `.transform({width:1920, height:1920, fit:"scale-down"})`; `fit` default
     is `scale-down` and never upscales) therefore applies EXIF orientation before
     output; verify with an orientation-6 fixture that output pixels are upright
     and dimensions swap as Pillow does (4000×3000 -> 1440×1920).
   - **Metadata removal in WebP output**: Features page `metadata` documents:
     default `copyright` “Preserves C2PA metadata and the EXIF copyright tag, and
     discards all other EXIF, XMP, and IPTC-IIM metadata”; `none` “Discards all
     C2PA, EXIF, XMP, and IPTC-IIM metadata”; `keep` preserves more. It also says
     “The `metadata` parameter is available through the URL interface, `cf.image`
     subrequests, and preset variants. **The Images binding does not expose this
     parameter.**” Because the binding output API only exposes `format`, `quality`
     and `anim` ([Images binding page](https://developers.cloudflare.com/images/optimization/binding/#outputoptions)),
     the binding alone cannot explicitly request `metadata=none`; its default
     filtering should discard GPS/camera EXIF/XMP but may preserve C2PA/EXIF
     copyright under the default policy. To guarantee vHub’s “no EXIF/ICC”
     promise, use a `cf.image` subrequest/URL-interface transformation with
     `metadata=none` (and `format=webp`), or verify the binding output has no EXIF
     (including copyright) and strip/verify before storing. Cloudflare will not
     generate Content Credentials when absent; metadata filtering is only applied
     when re-encoded (binding/transform does re-encode). This is a concrete
     verification item in `QUESTIONS.md`.
   - **Quality/format**: [Images binding `.output()`](https://developers.cloudflare.com/images/optimization/binding/#outputoptions)
     accepts `format: "image/webp"` and `quality`; [Features `quality`](https://developers.cloudflare.com/images/optimization/features/#quality--q)
     says default 85, accepts fixed integers 1–100 or perceptual levels
     (`high`/`medium-high`/`medium-low`/`low`) for JPEG/WebP/AVIF. Set
     `quality: 82` to match vHub’s `WEBP_QUALITY=82` (encoder output will differ
     slightly; visual equivalence accepted). Use `.info()` if needed for
     format/width/height/size; `.info()` is free. `fit=scale-down` with width/height
     1920 matches “at most 1920 px on long side, never upscale”.
   - **Price** ([Images pricing](https://developers.cloudflare.com/images/pricing/)):
     Images Free plan includes up to **5,000 unique transformations/month**; past
     that new transformations return error `9422` (cached ones continue). Images
     Paid includes first 5,000 unique transformations then **$0.50 per 1,000
     unique transformations/month**; billing counts each unique source image +
     transformation parameters once per calendar month, and format/quality do not
     affect uniqueness; images stored in Images add $5/100,000 stored/month and
     $1/100,000 delivered/month, while transforming an image stored outside Images
     (e.g. R2) bills only Images Transformed. Using the binding counts each
     `.input()`/`.transform()`/`.output()` call as a unique transformation; calls
     to `.info()` are free. vHub converts each uploaded photo once and stores the
     resulting WebP in vUpload/R2 (served by vHub, not via Images delivery URLs),
     so cost ≈ one transformation per uploaded photo; the Free plan covers ~5,000
     uploads/month before Paid’s $0.50/1,000. R2 storage/delivery is billed
     separately.
   - **Other constraints**: binding input is capped at 20 MB; HTML response from
     `.response()` sets Content-Type from output format (cannot override), so copy
     bytes to vUpload/R2 and serve `/photos/<id>.webp` through vHub as today.
     Convert output must be stored as the display copy; do not keep the original.
     Run server-side validation (size/64 MP/format) before/after Images because
     clients can bypass the form. Converting output bytes in Worker memory is
     feasible for ≤20 MB inputs; Workers have 128 MB RAM, so process one file at a
     time and stream/cap request bodies.
2. **Client-side conversion (partial/hybrid, not sufficient alone)**:
   browser `createImageBitmap`/`canvas`/`toBlob("image/webp", 0.82)` can decode
   JPEG/PNG/WebP in modern phone browsers, scales longest edge to 1920 with
   canvas draw, auto-orients per image orientation, and re-encoding drops EXIF/GPS;
   it saves upload bandwidth and Worker CPU. But browsers won't reliably decode
   HEIC (only Safari on Apple; many Android Chrome builds lack), WebP encoder quality
   and LANCZOS equivalence differ, max-pixel/decompression-bomb protection must
   still exist server-side, and malicious/untrusted clients can post arbitrary
   bytes or lie about content-type/dimensions; old phones/Chrome 95 kiosk not
   uploading, but admins' browsers vary. So client conversion can be an optional
   pre-step for JPEG/PNG/WebP with server validation and server fallback, never the
   sole pipeline; preserve field widths/sizes and limits. It also changes UX
   (uploading converted bytes, name still `photo-*.webp`).
3. **Dedicated conversion service / container**: if the documented binding
   limitations (20 MB input cap vs vHub's 30 MiB; binding not exposing
   `metadata=none`) are unacceptable, keep a small stateless container or
   Worker-side Wasm decoder (libheif/WebP) invoked by vHub Worker; or run the
   existing Python/Pillow service as a Service Binding if allowed by architecture;
   this preserves exact behavior (`THUMBNAIL`/quality) and can be load-balanced/
   cached. Workers themselves have no Pillow/HEIC C library and bundling WASM has
   CPU/memory (128 MB) limits; a 20 MB/64 MP HEIC decode in a Worker isolate is
   risky.

Also parse multipart without Django's disk spill: Workers `request.formData()`
buffers bodies in memory (128 MB memory limit; up to 40×30 MB can blow either way;
Django spills >2 MiB to temp files, `settings.py:221-224`). Add explicit total
request/streaming limits and process files sequentially/stream to temp object;
Django's 40-file cap and 2 MiB per-file memory behavior must be replicated as
observable limits where clients rely on them.

## 5. Calendar parsing and recurring events (`icalendar`, `recurring-ical-events`, time zones)

Current code `apps/calendars/agenda.py`:

- Fetch (`:75-84`): `webcal://` -> `https://`; `requests.get(url, timeout=10,
  stream=True, headers={"User-Agent":"vHub calendar"})`; raises status; chunks
  65536 and aborts/size-caps at `MAX_FEED_BYTES=10*1024*1024` with `ValueError`.
  Cache key `ics-events:<sha256(url)>:<tz>` (`:91-92`), per-feed parsed cache
  described in cache section; DB sources `CalendarSource` per household with
  `url`, `name`, optional `member` color/name; loop counts errors and renders
  `errors` count, never fails hub (`:217-263`).
- Parse (`:190-214`): `icalendar.Calendar.from_ical(data)`;
  `recurring_ical_events.of(cal).after(start)` yields occurrences lazily by start
  (supports RRULE, EXDATE, RDATE, RECURRENCE-ID overrides, DTSTART/TZID/UTC/all-day
  dates, DURATION, skipped STATUS:CANCELLED). Loop uses `cutoff = end + 2 days`
  slack, breaks when occurrence start >= cutoff, caps `MAX_EVENTS=5000` per parse
  (`:44,197-203`); `_as_datetime` (`:182-187`) treats `datetime` as aware (naive
  assigned `tz`), converts to household tz; `date` -> midnight local, `all_day=True`;
  DTEND via `decoded("DTEND")`, else DURATION added to start, else all-day +1 day
  or timed zero length; `_overlaps(s,e,start,end)` (`:109-110`) includes zero-duration
  events at start boundary; all-day end exclusive by date.
- `agenda_for(household, now, days=2, start_date=None, cached_only=False)`
  (`:217-263`): window start local midnight, end +days; for each source computes
  events from cached entry for requested range (refetching out-of-window range via
  `_window` `:95-102` = today-7d..today+8w or start-7d..start+8w); places events on
  each day if `s < day_end && e > day_start || (s==e && s.date()==date)`, sets
  `Event(title,start,end,all_day,color,who,is_past)`; colors member.color else
  `#6E7A86`; `is_past = not all_day and end <= now` then all events on past dates
  marked past (`:259-261`); sorts days all-day first then start then title
  (`:252`); labels Today/Tomorrow/weekday other dates; returns `Agenda(has_sources,
  days, errors)`. Timezones rely on `icalendar` TZID database + `zoneinfo`/IANA;
  tests cover TZID America/Denver, UTC, all-day exclusive end, cancelled, weekly
  recurrence, past flags (`tests/test_calendar_live.py`, `tests/test_week.py`).
- `week_for` (`apps/hub/state.py:217-255`) requests 14 days from Monday and splits
  first 7 (this/offset week) from days 7-13 as next-week peek rows; `peek_rows`
  folds same title/all_day/time into day ranges (`:176-193`).

**Workers replacement**:

- Use a JS iCalendar library with full recurrence expansion: **ical.js** (Mozilla;
  parses VCALENDAR/VEVENT, IANA TZID via `ICAL.TimezoneService`, RRULE, EXDATE,
  RECURRENCE-ID) plus an explicit recurrence/override expansion layer (or a library
  combining RRULE like `rrule`/`@rschedule`; verify exception/overrides and
  floating times). Do not hand-roll RRULE; add a parity corpus of test ICS from
  `tests/test_calendar_live.py`, `tests/test_week.py`, plus EXDATE, RECURRENCE-ID
  moved/cancelled instances, DURATION, all-day multi-day, DST transitions, far
  north/south, malformed feeds, RRULE bombs. If JS parity is not achievable, run
  Python parsing inside a Cloudflare Python Worker (Pyodide — check package
  availability of `icalendar`/`recurring-ical-events`/`zoneinfo`/IANA tzdata) or a
  container service behind a Service Binding; Workers JS is preferred for cold
  start/memory.
- Enforce same caps/timeouts/window/cutoff/slack and `STATUS:CANCELLED`/title
  fallback `(no title)`/all-day exclusive-end/zero-length overlap/past flag/sort
  rules. Streaming fetch with abort at 10 MiB, `User-Agent: vHub calendar`,
  `webcal://` rewrite; SSRF considerations (admin-supplied URLs) in QUESTIONS.
- Time zones: Workers `Intl`/`Temporal` (or Luxon/date-fns-tz with full IANA data)
  for converting occurrences and day boundaries; DST rules must match Python
  `zoneinfo`/IANA version; all-day dates have no timezone shift; TZID with VTIMEZONE
  definitions must be resolved (ical.js handles embedded VTIMEZONE; Edge cases
  where TZID missing/unknown fall back to household tz as current `_as_datetime`
  does for naive; note icalendar library behavior for unknown TZID may differ).
- Cache parsed events in DO/R2/D1 as described; no Python pickle (store JSON with
  ISO timestamps/epochs; preserve aware instants + all_day semantics).

## 6. Sunrise, sunset and dark theme (`astral`)

Current code `apps/hub/daylight.py:14-47`, used by `apps/hub/views.py:17-28`:

- If household has both latitude and longitude, constructs `astral.Observer` and
  computes `dawn(observer, date, tzinfo=household.tz, depression=6)` and `dusk(...,
  depression=6)` — civil twilight sun 6° below horizon — for today and tomorrow in
  household time zone. `ValueError` (no dawn/dusk that day, e.g. polar day/night)
  falls through to fixed hours.
- Without place (or polar fallback): if `night_start == night_end`, returns one
  full-day light span per day (never dark; `SlideshowConfig.is_night` also returns
  False); if `night_end < night_start` (overnight e.g. 21:00–06:00), light spans
  are `(date night_end, date night_start)` each day; otherwise (same-day night
  e.g. 01:00–05:00) light spans are `(date midnight, date night_start)` and
  `(date night_end, next date midnight)`. All datetimes aware in household tz.
- `is_dark(spans, now)` = not any `start <= now < end` (`:46-47`). `views._theme`
  computes spans for `now=timezone.now()` today+tomorrow, converts to
  `[[start_ms,end_ms]]` JSON for `hub.js`; `hub.js:34-45` chooses `light` if any
  span contains `Date.now()`, else `dark`, re-evaluates every 60 s and sets
  `document.documentElement.dataset.theme`. `idle.html` night dimming separately
  uses `SlideshowConfig.is_night` fixed night hours (`photos/models.py:26-32`),
  not astral; keep both. `_hub_context` includes `data-theme` and `data-light` on
  every hub page (tests `tests/test_daylight.py:50-52`).

**Workers replacement**: JS **`suncalc`** or equivalent solar-position library
compute civil dawn/dusk (-6° depression) for local dates today/tomorrow at
household lat/lon with IANA timezone date boundaries; handle polar missing values
(undefined/NaN) by falling back to fixed `night_start/end` logic exactly (same-day
vs overnight and equal-time cases). Compute spans as epoch milliseconds; preserve
"today and tomorrow" based on `now` in household TZ (not UTC), DST transitions and
date crossing. `suncalc` has `getTimes(date, lat, lng)` returning dawn/dusk (civil
-6°), sunrise/sunset etc; ensure it treats `date` as local instant/UTC correctly:
compute local date noon in household TZ (or implement NOAA equations) and verify
against `astral` values for test cases (`tests/test_daylight.py` Denver dates and
polar cases). No cache necessary (cheap), or cache per household/day; keep output
JSON ms pairs identical because `hub.js` consumes it. Or precompute in Worker with
`Intl.DateTimeFormat`/TZ data.

## 7. QR codes (`segno`)

Current `apps/devices/views.py:30-41`: `full = request.build_absolute_uri(reverse
("activate")) + "?code=XXXX-XXXX"`; `segno.make(full, error="m").svg_inline(scale=10,
border=2, dark="#11161D", light="#FFFFFF", omitsize=True)`; rendered with
`{{ qr|safe }}` in `templates/devices/pair.html:14`. Must be inline `<svg>` (no
external image request; phone scans rendered page; `pair.html` displays code as
text too). Error correction M, scale 10 modules, 2-module quiet zone, dark
`#11161D`, light `#FFFFFF`, no explicit width/height (`omitsize=True`; CSS sizes
`.pair-qr`). Works in old Chrome 95 WebView; QR content is absolute activate URL
whose host comes from request (must preserve `https://hub.crowdersoup.com/activate/
?code=...` and `activate_short` text without scheme/trailing slash).

**Workers replacement**: generate inline SVG with a JS QR library (e.g.
`qrcode` npm `toString(text,{type:"svg", errorCorrectionLevel:"M", margin:2,
color:{dark:"#11161D", light:"#FFFFFF"}})` or `qrcode-generator`); exact SVG
structure differs but visual output must scan; preserve error correction M, border
2 modules, dark/light hex, no external `<img>`, and ideally omit fixed width/height
or let CSS control; HTML-escape text; test decode with a QR decoder over generated
PNG/SVG (e.g. `zbarimg`/`jsqr` in test) for several URLs/lengths and Chrome 95
rendering. Be careful `qrcode` `scale` parameter maps module pixels; ensure no
antialiasing blur; inline svg shape-rendering crispEdges maybe. URL host derived
from request (`request.url` origin), same as `build_absolute_uri` using proxy
headers.

## 8. Email

Current `apps/households/invites.py:67-96`, config `config/settings.py:226-241`,
`config/deploy.yml:48-56`:

- `email_enabled()` = `EMAIL_ENABLED` setting; `EMAIL_ENABLED` default is
  `not EMAIL_BACKEND.endswith("smtp.EmailBackend") or bool(EMAIL_HOST_PASSWORD)`
  (`settings.py:239-241`). Production: Django SMTP backend, Resend host
  `smtp.resend.com:587`, STARTTLS (`EMAIL_USE_TLS=True`), user `resend`, password
  `EMAIL_HOST_PASSWORD` (Resend API key), `DEFAULT_FROM_EMAIL` `vHub
  <hub@email.crowder.cloud>`, timeout 10 s (`:236`). Without password/email setup
  nothing sent; Household page shows copyable invite link (`views.py:40-44`, template
  `email_enabled`).
- `send_invite_email(request, invite)` returns `False` without sending if not
  enabled; builds URL `request.build_absolute_uri(reverse("invite", args=[token]))`
  (`:63-64`); body exact:
  `Hi {display_name},\n\n{inviter_name} invited you to {household.name} on vHub,
  the family hub: chores, the grocery lists and photos for the screen downstairs.
  \n\nJoin here (sign in with Pocket ID, as {email}):\n{url}\n\nThe link works until
  {expires_at:%B %-d}.\n`; subject `"{inviter_name} invited you to {household.name}
  on vHub"`; from `None` -> DEFAULT_FROM_EMAIL; to `[invite.email]`; uses
  `send_mail` default fail_silently=False. On any exception logs
  `invite email to household <id> failed`, returns False (does not set `emailed_at`);
  on success sets `emailed_at=now`, saves only that field, returns True. Caller
  flashes `Invited <name>. They'll get an email at <email>.` or `Invited <name>.
  Send them the link below.` and redirects Household with `?link=<invite.pk>` so
  link is selectable/copyable regardless. Token/expiry/URL are secrets; logs don't
  include body/link.

**Workers replacement**: send via **Resend HTTP API** from the Worker
(`POST https://api.resend.com/emails`, `Authorization: Bearer <RESEND_API_KEY>`,
JSON `{from:"vHub <hub@email.crowder.cloud>", to:[invite.email], subject, text}`)
using a Worker secret binding; preserve exact from/subject/body/newlines/link/
expiry formatting. `%B %-d` formatting: Python formats `expires_at` (UTC aware
datetime) month full + day no leading zero in UTC; in JS format month/day from
`new Date(expires_at)` in UTC (`Intl.DateTimeFormat("en-US",{month:"long",
day:"numeric",timeZone:"UTC"})` or manual) to match. Treat non-2xx/network/timeout
as failure: log without token, return false, leave `emailed_at` null; only set
`emailed_at` after successful API call (as current). Use request-scoped timeout
(AbortSignal ~10 s) and don't block retry semantics: current request fails
gracefully with copy-link fallback, no background retry; match. `EMAIL_ENABLED`
becomes `RESEND_API_KEY` configured (and a dev test mode using a fake/memory
binding, never logging invite links in production). If keeping SMTP-compatible
provider/API key rotation, verify domain `email.crowder.cloud` DKIM/SPF in Resend
unchanged. For tests mock HTTP fetch/memory outbox and assert message bytes/to/
subject/emailed_at/fallback behavior as `tests/test_invites.py:17-30`.
