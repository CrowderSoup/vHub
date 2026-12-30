# vUpload: API, guarantees, current users, and Worker options

Sources read: `vUpload/API.md`, `vUpload/README.md`, `vUpload/AGENTS.md`,
`vUpload/cmd/vupload/main.go`, `vUpload/internal/api/api.go`,
`vUpload/internal/db/db.go`, `vUpload/internal/db/migrations/0001_init.sql`,
`vUpload/internal/filetype/filetype.go`, `vUpload/internal/blob/blob.go`;
`vTodo-blood/apps/attachments/{models,vupload,services,signals,tasks,views,urls}.py`,
`vTodo-blood/apps/api/{serializers,views}.py`, `vHub-blood/apps/photos/store.py`,
`vHub-blood/config/deploy.yml`. This file is descriptive (vUpload is read-only here).

## 1. What vUpload is

One internal Go service (static binary, Postgres `vupload` database, one private
versioned DigitalOcean Spaces bucket `crowdersoup-vupload`, object key
`<app>/<file id>`), listening on `:8080` inside the droplet's Docker network
(`http://vupload:8080`). No public hostname/route; apps authenticate with per-app
bearer keys (`vupload apps ...`), keys stored as sha256 hashes; apps only see their
own files. Record schema `apps` and `files`
(`internal/db/migrations/0001_init.sql:2-28`): `apps(id, name unique, key_hash,
max_file_bytes, max_owner_bytes, allowed_types text[], created_at, key_rotated_at)`;
`files(id uuid, app_id, owner text, filename, content_type, size, status
'pending'|'ready', created_at, completed_at)`, indexes `files_app_owner(app_id,
owner)` and partial `files_pending_created(created_at) WHERE status='pending'`.
All JSON responses set `Content-Type: application/json` and `Cache-Control:
no-store` (`api.go:497-502`); all errors have shape
`{"error":{"code":"...","message":"..."}}` (`api.go:504-511`). Request bodies for
JSON endpoints are capped at 16 KiB and unknown fields are rejected
(`api.go:485-495`). Serve timeouts: ReadHeader 5 s, Read 15 s, Write 60 s, Idle 90 s
(`main.go` serve).

## 2. Complete HTTP API

All `/v1/*` routes require `Authorization: Bearer <app key>`; missing/unknown key ->
**401** `{"error":{"code":"unauthorized","message":"missing app key"|"unknown app key"}}`
(`api.go:67-88`). Unknown paths fall through `/` -> **404** `not_found` `no such
endpoint` (`:57-59`). File ids in path are lowercased and must be hyphenated UUID
regex; malformed id -> **404** `not_found` `no such file` (`:421-428`). Lookup is
always scoped to the authenticated app, so another app's file id is **404**
(`:430-445`).

| Method/path | Request | Success | Errors / semantics |
|---|---|---|---|
| `POST /v1/uploads` | JSON `{owner, filename, content_type, size}`; `owner` 1–200 chars `[A-Za-z0-9:._@-]`; `filename` required (cleaned: trim, drop U+2028/U+2029/control/U+FFFD, `/` and `\` -> `_`, max 255 runes, `.`/`..` -> empty -> 400); `content_type` normalized lowercase without `;` params and must be in app `allowed_types`; `size` required integer >=0 (`json` pointer allows 0; negative -> 400). | **201**, JSON: `{"file": {id, owner, filename, content_type, size, status:"pending", created_at, completed_at:null}, "upload_url": "<presigned Spaces PUT>", "upload_method":"PUT", "upload_headers":{"Content-Type": "<normalized type>"}, "expires_at": <created_at+15m>}` (`api.go:102-166`). | **400** `invalid_request` for bad owner/filename/missing or negative size/bad JSON/unknown field; **415** `unsupported_type` if not in app allowlist; **413** `file_too_large` if `size > app.max_file_bytes`; **409** `quota_exceeded` if owner total (all rows including pending) + size > `max_owner_bytes` (advisory lock per app+owner); **500** internal (if presign fails after row insert, deletes the pending row first). `upload_url` expires in 15 min (`UploadTTL`, `api.go:29`), presigned with exact `Content-Type` and `Content-Length` (`blob.go:64-79` checks the signed Content-Length is present). Spaces rejects any other size/type with 403. Pending upload reserves quota until complete or sweep. |
| `POST /v1/files/{id}/complete` | No body. | **200** with the `file` JSON (`status:"ready"`, `completed_at` set); calling again on an already ready file returns **200** without rechecking (`api.go:189-197,238-240`). | Runs in transaction (`pgx.BeginFunc`), row locked `SELECT ... FOR UPDATE OF f` scoped to app (`db.go:333-337`). `HEAD` object: missing -> **409** `upload_missing` `nothing has been uploaded to this file yet` (row stays pending; retry after PUT). Checks `obj.Size == declared size`, `Normalize(obj.ContentType) == declared content type`, then `filetype.Check` on ranged bytes. Any mismatch -> deletes object, deletes row, **422** `upload_rejected` `the upload was deleted: <reason>`. **404** unknown file. On success `MarkReady` sets status ready/completed_at. |
| `GET /v1/files/{id}` | none | **200** file JSON for this app | **404** unknown/other app; no status restriction (pending or ready returned). |
| `GET /v1/files/{id}/url?disposition=inline\|attachment` | Query `disposition` optional; default `attachment`. `inline` is honored **only** if file ready and `filetype.Inline(content_type)` = `image/jpeg`, `image/png`, `image/webp`, `image/gif`; otherwise disposition is `attachment` (even if inline requested). | **200** `{"url": "<presigned Spaces GET>", "disposition": "attachment"|"inline", "expires_at": +5m}` (`api.go:245-274`, `DownloadTTL=5m`). Presign signs response `Content-Type` (text types get `; charset=utf-8` per `IsText`), `Content-Disposition` RFC 6266 with ASCII filename fallback + UTF-8 filename* (`api.go:473-483`), and `Cache-Control: private, no-store` (`blob.go:81-93`). | **409** `not_ready` if status != ready; **404** unknown. Callers must not store URLs; redirect or fetch promptly. |
| `DELETE /v1/files/{id}` | none | **204** empty | **404** unknown/other app (lookup first; note vTodo/vHub delete clients pass ok statuses `(404,)` / treat 404 ok). Deletes object first (`Blob.Delete`; deleting missing object not error), then row (`api.go:278-288,333-340`). If object delete fails, row stays so retry can finish; no orphan row without object. Spaces bucket versioning keeps noncurrent version 30 days (README:75-78). |
| `GET /v1/owners/{owner}/usage` | owner path validated same regex; invalid -> **400** `invalid_request` `invalid owner` | **200** `{"bytes": n, "files": ready_count, "limit_bytes": app.max_owner_bytes}` (`db.go:360-365`). `bytes` sums all rows (pending + ready); `files` counts ready only (`COUNT(*) FILTER (WHERE status='ready')`). | None beyond auth/validation/500. |
| `DELETE /v1/owners/{owner}` | valid owner path | **200** `{"deleted": n}` (`api.go:304-331`). Loops `OwnerFiles` batches of 200 (all statuses) and removes them 8 at a time (`RemoveAll`), repeats until none left; safe to retry; only this app's rows/objects. | Invalid owner -> **400**; if an object delete fails after some removals, returns **500** with partial deletion; retry continues with remaining rows (object-first, row retained on failure). |
| `GET /healthz` | No auth | **200** `{"status":"ok"}` if DB Ping succeeds within 2 s | **503** `{"error":{"code":"unavailable","message":"database unreachable"}}` if ping fails (`api.go:90-98`). Used by Docker HEALTHCHECK. |
| `GET /v1/...` unknown | auth wrapper not applied to `/` fallback? `/` catch-all returns 404 `not_found` without auth check (no key needed to get 404). | | |

`owner` is opaque per app (vTodo `workspace:<id>`, vHub `household:<id>`).

## 3. Type and size guarantees (`complete`, `filetype`)

Constants from `API.md`, `filetype.go`, `api.go`, `blob.go`, README:

- **Auth/app isolation**: keys are 32 random bytes encoded `vu_<app>_<base64url>`;
  DB stores `sha256(key)` only; app lookup compares hash; key rotation replaces hash
  immediately (old key stops working); one app cannot read/delete another's file
  (lookup scopes `app_id`). Only keys with app name in CLI known list? `apps` DB
  table; app `allowed_types` must come from `filetype.Known` (`Known` = jpeg, png,
  webp, gif, heic, heif, pdf, text/plain, text/markdown, text/csv, docx, xlsx,
  pptx, odt, ods, odp; `filetype.go:34-40`, `main.go` presets vtodo=Known; vHub
  config uses `--types image/webp`).
- **Limits**: per app `max_file_bytes` and `max_owner_bytes`, enforced on `create
  upload`; `max_owner_bytes` check is serialized by `pg_advisory_xact_lock(
  app_id, hashtext(owner))` over sum of all rows for app+owner (pending and ready)
  in one transaction (`db.go:299-334`); pending rows reserve quota until completed
  or swept. `CreateApp`/`UpdateApp`/`RotateKey` CLI (README:64-77) manage limits
  (`--max-file`, `--max-owner`, `--types` or `--preset vtodo`).
- **Presigned PUT pinning**: URL lasts 15 min and is signed with exact
  `Content-Type` + `Content-Length`; `blob.go:64-79` refuses to return a URL if
  SignedHeader lacks Content-Length; Spaces rejects wrong length/type at upload
  with 403 (verified by vUpload's live `spacesprobe`, per README/AGENTS).
- **Upload scheduler/sweeper**: pending rows not completed within 24 h (`PendingTTL`)
  are deleted by `api.Server.Sweep` (`api.go:376-389`) in batches of 200 using
  `StalePending(cutoff, 200)` (`db.go:374`); `Serve` runs `RunSweeper` every 15 min
  (`main.go` serve; README:51-52), pings optional GlitchTip heartbeat
  `HEARTBEAT_SWEEP_URL` after successful sweep; also `vupload sweep` CLI one-shot.
  Sweep deletes objects then rows, same `RemoveAll` partial-retry semantics.
- **`complete` verification** (`api.go:178-241`, `filetype.go`):
  1. `HEAD` confirms object exists, size exactly equals declared `size`, and
     normalized `Content-Type` equals declared normalized type. Size/type mismatch
     -> `upload_rejected` (object + row deleted).
  2. Content bytes must match type (`filetype.Check`):
     - PNG: `\x89PNG\r\n\x1a\n`; JPEG: `FF D8 FF`; GIF: `GIF87a` or `GIF89a`;
       WebP: `RIFF....WEBP`; HEIC/HEIF: ISO-BMFF `ftyp` with major/compatible brand
       in `heic,heix,hevc,hevx,heim,heis,mif1,msf1`; PDF: `%PDF-` anywhere in first
       1024 bytes; text (`text/*`): **first 64 KiB** must be valid UTF-8, contain no
       NUL byte (trailing partial char at prefix cut tolerated), no check of later
       bytes (`textPrefix=64<<10`, `checkText` only gets head/prefix). (README
       says text is UTF-8 with no NULs; implementation only checks prefix — note
       for parity/security.)
     - OOXML (docx/xlsx/pptx): valid ZIP (`zip.NewReader` over ranged ReaderAt);
       `[Content_Types].xml` must exist and contain the expected main content type
       (`wordprocessingml.document.main+xml`, `spreadsheetml.sheet.main+xml`,
       `presentationml.presentation.main+xml`); main part (`word/document.xml`,
       `xl/workbook.xml`, `ppt/presentation.xml`) must exist; reject any zip entry
       ending `vbaproject.bin`/`vbadata.xml` or content-types containing
       `macroenabled`/`vbaproject`; each read part is capped at 1 MiB decompressed
       (`maxPart`).
     - ODF (odt/ods/odp): valid ZIP; must contain `mimetype` entry whose trimmed
       content exactly equals declared type; reject any entry starting `Basic/` or
       `Scripts/`.
     - ZIP directory/ranged reads use `blob.NewReaderAt` with `maxCheckReads=64`
       blocks of 64 KiB (max 4 MiB read from Spaces); too many reads is treated as
       rejection. `ErrMismatch` reasons are included in the 422 message.
     - Images are checked by magic bytes only, not decoded; PDF by header only.
  3. Rejection deletes Spaces object then row inside the transaction; missing
     object returns 409 `upload_missing` and leaves pending row; ready file
     `complete` is idempotent 200.
- **Download guarantees**: presigned GET valid 5 min, app-scoped lookup, ready
  required, `attachment` default, `inline` only raster images, response headers
  signed (content type, disposition, `Cache-Control: private, no-store`); Spaces
  holds private bucket; object key never includes user filename; filenames cleaned
  and encoded safely in Content-Disposition.
- **Deletion guarantees**: object deleted before row; if object delete errors row
  remains (retry safe); if `DELETE /v1/files` succeeds returns 204; bucket
  versioning retains noncurrent versions 30 days; owner delete loops and is
  resumable; there is no transaction across object+DB, so a crash between object
  delete and row delete leaves row (object missing) which is retryable; a crash
  after row insert before presign cleans row; pending sweep cleans abandoned
  uploads.
- **Not in v1** (README:98-102): image moderation, thumbnails, EXIF stripping,
  virus scanning, billing usage reporting, sha256 on files, public files,
  multipart/resumable uploads.
- **Commands/ops**: `vupload serve` migrates (advisory lock `7461002` on direct
  connection, schema_migrations table) then serves and starts sweeper;
  `vupload migrate`, `sweep`, `healthcheck`, `apps list|create|update|rotate-key`;
  env `DATABASE_URL` (PgBouncer mode when port 25061 / `PGBOUNCER`, uses
  `QueryExecModeExec`), `SPACES_ENDPOINT`, `SPACES_REGION`, `SPACES_ACCESS_KEY_ID`,
  `SPACES_SECRET_ACCESS_KEY`, `SPACES_BUCKET` default `crowdersoup-vupload`,
  `LISTEN_ADDR`, optional telemetry `DATABASE_URL`/Sentry/Pyroscope secrets.
  `apps create` returns the key once; keys looked up by hash.

## 4. Which parts vTodo uses (`vTodo-blood/apps/attachments`, read-only)

- **Configuration**: `VUPLOAD_URL` (prod `http://vupload:8080`) and
  `VUPLOAD_APP_KEY`; `vupload.get_client()` returns `None` and attachments are
  switched off if either is empty (`apps/attachments/vupload.py:84-89`). Client
  `_call` sends `Authorization: Bearer <key>`, retries once on connection refused
  (vUpload restarts in place) with 5 s API timeout; maps >=400 to `VUploadError(
  status, code, message)` parsing error envelope; treats 204/empty as None.
- **Endpoints used by production code**:
  - `POST /v1/uploads` via `services.start_upload` (`services.py:120-140`) with
    `owner="workspace:<task.workspace_id>"`, `filename`, guessed/declared
    `content_type`, `size`; returns `{file_id, upload_url, upload_method,
    upload_headers, expires_at}` to the web/API/MCP client. `services.upload_bytes`
    (`:192-203`) does `start_upload` + server-side `requests.put` to `upload_url`
    with `upload_headers` + `finish_upload` for callers already holding bytes
    (API multipart/base64 fallback). Web modal POSTs start JSON, browser PUTs
    directly to Spaces, then POSTs finish (`attachments/views.py:51-89`); API
    serializer/view uses services + returns download url (`api/serializers.py`,
    `api/views.py:830-875`).
  - `GET /v1/files/<id>` via `finish_upload` (`services.py:160-168`) to read
    `owner`, `filename`, `content_type`, `size`, then verifies
    `info["owner"] == "workspace:<task.workspace_id>"` before calling `complete`
    (vUpload only guarantees app = vTodo, so vTodo checks workspace ownership;
    `services.py:162-167`). `POST /v1/files/<id>/complete` (`:167`) marks ready and
    returns fields copied into `Attachment`.
  - `GET /v1/files/<id>/url?disposition=inline|attachment` via
    `services.download_url` (`services.py:206-212`): `inline=inline and
    is_image` (only raster images inline); web download view redirects 302 with
    `Cache-Control: private, no-store` and `Referrer-Policy: no-referrer`
    (`attachments/views.py:92-110`); API action redirects or returns `{url}` and
    `Cache-Control: private, no-store` (`api/views.py:830-860`).
  - `DELETE /v1/files/<id>` (`delete_file`, 404 ok) and
    `DELETE /v1/owners/<owner>` (`delete_owner`) through `PendingDeletion` outbox:
    `Attachment` model (`models.py:14-52`) has `file_id UUID unique`,
    `vupload_owner` snapshot (owner at upload; stays if task moves workspace),
    `workspace/task/comment/uploaded_by/original_name/content_type/size/created_at`.
    `PendingDeletion` (`:55-91`) kinds `file`/`owner`, attempts/error/created_at.
    `signals.py`: `post_delete Attachment` queues `KIND_FILE` unless cascade origin
    is a `Workspace` or user; `pre_delete Workspace` (`:36-57`) queues individual
    file deletions for files whose `vupload_owner != workspace:<id>` (moved in) and
    for files under this owner that moved away, otherwise queues one `KIND_OWNER`
    for `workspace:<id>`; `process_pending_deletions` runs on_commit and in
    `purge_vupload_deletions` beat job every 10 min (`tasks.py`,
    `config/settings.py:364`), locks rows `select_for_update(skip_locked=True)`
    batch 200, translates errors/attempts, stops on unreachable (status 0),
    deletes row on success (`services.py:224-264`). This outbox is the pattern
    vHub lacks.
  - `GET /v1/owners/{owner}/usage` is implemented in `vupload.py:80-81` and the
    test fake/API, but **no production caller found** in `vTodo-blood/apps` (grep
    for `.usage(` only definitions/tests). `get_file`/complete/delete used as above.
- **Type/limits mirroring in vTodo**: `services.py:23-47` `MAX_BYTES = 25 MiB`,
  `ALLOWED_TYPES` 16 types equal to vUpload `--preset vtodo` (`Known`), `ACCEPT`
  for file pickers, `guess_type` extension fallback for md/heic/unknown browser
  MIME; early `_check_declared` raises friendly `AttachmentError` statuses 415/
  413/400; `_translate` maps vUpload error codes to messages/statuses
  (`file_too_large` 413, `unsupported_type` 415, `quota_exceeded` 409 "This
  workspace is out of attachment storage (1 GB).", `upload_missing` 409,
  `upload_rejected` 422, `not_found` 404, fallback 503). vTodo app key configured
  `--max-file 25MiB --max-owner 1GiB --preset vtodo` (README example; can be
  updated to 2 GiB).
- **Attachment rules**: `can_delete`: uploader while they can still write, or
  workspace owner/admin (`services.py:215-221`); `delete_attachment` deletes row
  in atomic, signal queues vUpload delete after commit; moving task to another
  workspace keeps old `vupload_owner`; workspace deletion avoids deleting moved
  files (`signals.py`). `Attachment` metadata is vTodo's authorization record;
  vUpload only enforces app isolation, workspace isolation is vTodo's check.
- **Attachment views/API**: `apps/attachments/urls.py:8-12` routes start/finish/
  download/delete; views check login + task/workspace permissions; API exposes
  attachments with download_url endpoint and delete permission; no bytes pass
  through vTodo except `upload_bytes` fallback.

## 5. Which parts vHub uses

`apps/photos/store.py` (`VUploadStore`, only when `VUPLOAD_URL` and
`VUPLOAD_APP_KEY` both set; otherwise `LocalStore` under `PHOTO_LOCAL_DIR`):

- `POST /v1/uploads` with `owner=household:<household pk>` (from
  `Household.vupload_owner`, `households/models.py:41-43`), `filename=
  photo-<unix_seconds>.webp`, `content_type=image/webp` (the converted display
  copy, never original), `size=len(data)`; reads `file.id`, `upload_url`,
  `upload_method` (default PUT), `upload_headers`; then bare `PUT` bytes to URL
  with headers (60 s timeout); then `POST /v1/files/<id>/complete`; returns file id
  used as `SlideshowPhoto.file_id` (`photos/views.py:64-84`, `store.py:77-97`).
- `GET /v1/files/<id>/url?disposition=inline` then bare streaming GET of the
  presigned URL with `Accept-Encoding: identity` (30 s timeout, 64 KiB chunks), to
  serve `/photos/<id>.webp` through vHub with immutable cache and ETag = file id
  (`store.py:99-123`, `photos/views.py:151-177`). It does **not** redirect clients
  to the 5-minute vUpload URL and does not cache bytes in vHub.
- `DELETE /v1/files/<id>` when a photo is deleted (`store.py:125-126`,
  `photos/views.py:191-205`), treating 404 as success. No pending-deletion outbox
  exists in vHub, and deleting a Household through admin cascades photo rows
  without deleting `household:<id>` files in vUpload; no `usage` call.
- App config per README: `vupload apps create vhub --max-file 5MiB --max-owner
  1GiB --types image/webp` (`README.md:101-103`, `config/deploy.yml:81-82`).
  Note vHub accepts source uploads up to 30 MiB before conversion, but the
  converted WebP is capped by app `5MiB`; `photos/views.py` only special-cases
  `quota_exceeded`, so other vUpload codes show generic "That photo didn't save".
- Types: only `image/webp` allowed; `photos.image` always sets response
  `Content-Type: image/webp`; complete verifies WebP magic bytes; vHub strips
  EXIF/ICC during Pillow conversion before upload; the original is dropped.

## 6. Two options for the Cloudflare port

### Option A — each app uses its own private R2 bucket directly

`vTodo` and `vHub` Workers each get their own R2 bucket + binding (and perhaps
their own R2 S3 API token for presigning), reimplement upload/download/delete
logic in each app, and drop the shared vUpload service.

- **Pros**: no extra internal service to port/operate; direct R2 binding is fast
  and avoids an extra network hop; natural per-app isolation (separate buckets);
  Worker can stream objects straight from R2 (`ReadableStream`) without a second
  HTTP fetch; R2 has lifecycle/versioning controls; no `apps`/`files` shared DB or
  sweeper service. vHub only needs one type (`image/webp`) and small display
  copies, easy to manage.
- **Cons**: every app must reimplement the security-critical guarantees:
  per-app allowlists and magic/archive-content checks (`filetype.go`: OOXML/ODF
  macro rejection, HEIC brands, PDF/text nuance), exact quota accounting including
  pending reservations with atomic locking (D1/SQLite has no advisory lock; needs
  Durable Object per owner or careful conditional SQL), pending upload sweeper
  (cron/DO alarm) so abandoned uploads free quota after 24 h, deletion flow
  object-then-row with retryable failure handling, presigned upload/download URL
  signing with exact content-type/length enforcement, and download headers
  (`Content-Disposition`, cache-control, inline-only raster images). Duplicating
  this across vTodo and future apps risks drift and security bugs; existing vTodo
  clients expect `upload_url` direct PUT to Spaces/S3 semantics, so each app must
  issue compatible presigned URLs (R2 S3 presign via `aws4fetch` with R2 access
  keys; verify whether R2 presigned PUT can pin Content-Length — if not, `complete`
  must reject size/type mismatches and callers may upload wrong bytes then receive
  422). Each app needs its own R2 credentials/bucket migration; vUpload's 30-day
  versioned noncurrent retention and `owner usage`/`delete owner` behavior must be
  rebuilt or intentionally changed; migration of existing Spaces objects (same
  file ids/keys) into each app's bucket and updating URLs/clients.
- vHub specifically: could move to R2 binding trivially; vTodo (25 MiB files,
  16 types, many clients incl installed apps/API/MCP) bears the larger burden.

### Option B — vUpload becomes a shared Worker (recommended)

Port vUpload's API and guarantees to a Worker (could be a single Worker with R2
binding + D1/DO, or a Worker with an R2 S3 presign path), reachable only via
internal Service Binding from vTodo/vHub Workers (no public route/domain),
keeping the same `/v1` API, `Authorization: Bearer` app keys, owner conventions
(`workspace:<id>`, `household:<id>`), limits, error envelope, and file id/object
keys (`<app>/<id>`).

- **Implementation shape**: R2 private bucket(s) with versioning/lifecycle matching
  vUpload retention policy; D1 tables `apps`, `files` plus `schema_migrations` (D1
  migrations); per-owner quota via Durable Object per `(app, owner)` (or transaction
  in DO) to replace `pg_advisory_xact_lock`; `complete` via DO/batch locking row,
  HEAD object (`R2.head`), exact size/type checks, content check (port
  `filetype.ts`: magic bytes, prefix text UTF-8, OOXML/ODF zip checks via ranged
  reads within 64 blocks × 64 KiB, reject macros) and delete object+row on
  rejection; sweeper via Cron Trigger every 15 min (or DO alarm) deleting pending
  >24 h; `DELETE /files` object then D1 row; `DELETE /owners` looped; usage query;
  healthz DB ping; key rotation CLI/admin script/worker admin endpoint—keep
  `apps` CLI semantics (or an admin-only internal route/script). **Presigned
  uploads**: Workers R2 binding has no browser-presign API; either (a) use R2 S3
  API credentials in the vUpload Worker with `aws4fetch` presign (pin Content-Type
  and Content-Length if R2 supports signing; verify), or (b) keep API compatibility
  with an `upload_url` pointing to a one-time signed vUpload Worker endpoint
  (`/v1/upload/<id>?token=...`) that enforces exact size/type while streaming the
  PUT body into R2 (vTodo client PUTs 25 MiB; Worker memory/body streaming limits
  and 100 MB request limit need testing), or (c) vHub/vTodo switch to Worker-side
  upload for small files. Presigned GET 5 min URLs can use S3 presign with R2
  access keys (response headers signed), or vUpload Worker proxy download URLs
  signed with HMAC short-lived tokens; keep 5 min expiry and no-store semantics.
  vHub can use its existing HTTP client unchanged (base URL becomes service
  binding/Worker URL) and continue streaming through itself with immutable cache;
  vTodo's outbox/client unchanged except base URL; existing file ids preserved by
  copying objects to same `<app>/<id>` keys in R2 and importing `apps`/`files`
  rows (regenerate app keys or store hashes from current keys; simplest create app
  with same name and rotate key, then update app secret). Note `complete` text
  check only first 64 KiB — decide whether to fix (see QUESTIONS).
- **Pros**: preserves one implementation of security checks/limits/sweeping/error
  semantics; existing vTodo/vHub code and clients keep the same API contract with
  minimal changes; future apps reuse it; central audit and quota; internal Service
  Binding avoids public exposure and gives fast cross-Worker calls; one bucket/key
  layout; mirrors current architecture and operational model (ops CLI/tests can be
  translated). Direct-to-storage uploads can still be preserved with R2 presign or
  a signed relay endpoint.
- **Cons**: must port Go vUpload checks and Postgres advisory-lock quota semantics
  to Worker/D1/DO/R2 without weakening guarantees; R2 presigning/header pinning and
  versioned bucket retention differences need verification; Worker request/stream
  limits for 25 MiB PUTs and 10 MiB calendar/photo flows; single shared service
  remains a dependency (use service binding, alarms/cron, monitoring); one-time
  data/object migration from DigitalOcean Spaces to R2 (both vTodo attachments and
  vHub photos) with same file ids/keys/owner records; `complete`/zip checking in
  Workers needs range reads and CPU budget.

### Recommendation

**Option B — keep vUpload as a shared Worker** (with R2 storage, D1 records and
a Durable Object per app/owner for quota/single-flight, Cron Trigger sweeper, and
a service binding from vTodo/vHub). Reasons: vUpload's main value is the
centralized, tested security boundary (type/magic/OOXML/ODF checks, presigned
header pinning, app isolation, quota reservations including pending uploads,
retryable deletion) and both existing apps already speak its exact API; Option A
would duplicate and drift those protections, and vTodo has the more complex
client-side expectations (25 MiB direct browser uploads, 16 types, API/MCP
clients). vHub's photo needs are a small subset that can sit unchanged behind the
same API. If timeline forces a split, vHub-only photos could temporarily use R2
direct with a minimal type/quota check, but long-term vTodo attachments should not
reimplement the archive checks. Confirm the open decisions in `QUESTIONS.md`
(#3, #4, #9) before building; test R2 presign Content-Length behavior and Worker
body streaming limits first because those are the two assumptions that can break
existing vTodo browser uploads.
