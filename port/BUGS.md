# Bugs in the current vHub app

Each is something the Django app does that is clearly wrong. The port fixes these
unless an owner decision in `QUESTIONS.md` says a client might rely on it. Verified
status says what was run vs only read.

## 1. Non-integer `?idle=` makes every hub screen return 500 — Verified

- Where: `apps/hub/views.py:42` (`_hub_context`):
  `int(request.GET.get("idle", 0)) or config.idle_after_seconds` with no
  `try/except ValueError`.
- Show: as a signed-in adult (or paired screen), `GET /hub/?idle=abc` or
  `GET /hub/?idle=` raises `ValueError` and returns HTTP 500. Reproduced with a
  throwaway Django test using the `signed_in` fixture (both variants returned 500);
  `/hub/idle/?idle=abc` goes through the same helper.
- Right behaviour: invalid/blank `idle` query is ignored and falls back to
  `SlideshowConfig.idle_after_seconds`; also reject negative values or clamp to a
  sane range (README only documents `?idle=5`). Never 500 on a query parameter.

## 2. Adding to a list returns 500 when vJournal is unavailable instead of the error partial — Verified

- Where: `apps/hub/views.py:168` (`source, lists, current = _find_list(...)`
  before any try) and `apps/hub/views.py:178` (`_find_list(..., fresh=True)` after
  the `except SourceError` branch), through `apps/hub/state.py:77,127`.
- Show: POST `/hub/lists/<uuid>/items` when vJournal fails on the initial
  read/lookup (or fails again on the post-write refresh). Throwaway test with
  `get_source().lists = Mock(side_effect=SourceError("vJournal down"))` produced an
  uncaught `SourceError` traceback/500 at `views.py:168`; the same kind of exception
  at `views.py:178` is outside the `try` and is not handled either. `hub/list.html`
  catches `SourceError` for GET (`views.py:153-157`), so the GET is a 404 while the
  POST is a 500.
- Right behaviour: catch `SourceError` around both lookups, render/log the existing
  `That didn't save. Try again.` partial (or a clear error with a non-500 status),
  and never leak a traceback. `forget_reads` should still run.

## 3. Raw device pairing token is stored in clear text in the DB — Verified

- Where: `apps/devices/pairing.py:53-63` creates `token = secrets.token_urlsafe(32)`
  then writes it verbatim to `PairingRequest.pending_token`; cleared only on
  `claim()` (`:79-83`). Model docstring promises “only its hash is stored”
  (`apps/devices/models.py:4-6`), and `HubDevice.token_hash` does hash it
  (`:57-59`). Admin excludes `pending_token` (`apps/devices/admin.py:12`) but the
  table column is plaintext and old rows are never deleted.
- Show: throwaway test called `pairing.start()` then `pairing.approve(...)` and read
  `req.pending_token` before polling: non-empty raw 43-char token (it is the exact
  value later set as the `vhub_device` cookie). A DB/snapshot/log backup exposes an
  unclaimed screen token; an approved request that is never polled keeps it
  forever (row has no cleanup).
- Right behaviour: never persist the raw token at rest. Derive/encrypt it with a
  server secret (e.g. encrypt `pending_token` with `SECRET_KEY` or derive token
  from device code + HMAC and store only its hash), expire/delete PairingRequest
  rows after a short TTL, and ensure claim still hands it out once. If an existing
  code client only cares about the cookie, this is transparent.

## 4. `/pair/poll` accepts GET and mutates pairing state/sets the device cookie — Read

- Where: `apps/devices/views.py:45-59` has no `@require_POST` (unlike
  `is_post`-style guarded views elsewhere); `pairing.claim()` (`pairing.py:73-89`)
  changes status to `claimed`, clears `pending_token`, and the view sets the
  `vhub_device` cookie on `approved`. CSRF middleware only protects unsafe methods;
  a top-level cross-site GET navigates with cookies (SameSite=Lax) and can trigger
  claim/cookie setting. The browser template always POSTs with CSRF
  (`templates/devices/pair.html:22`).
- Show (by inspection/repro): with a session containing an approved request, GET
  `/pair/poll` executes the same `claim()` branch and returns `{"status":
  "approved"}` plus `Set-Cookie: vhub_device=...`; only POST sends `X-CSRFToken`.
  No test currently asserts GET is rejected.
- Right behaviour: require POST + CSRF on `/pair/poll` (return 405 on GET), as the
  template intended; keep JSON shape/cookie for POST.

## 5. Erased/cleared board strokes and old clear batches are only purged when someone presses Clear — Verified

- Where: `apps/boards/models.py:141-143` defines `purge()` deleting strokes with
  `deleted_at < now-7d`, but the only caller is `Board.clear()` at `:115`. There is
  no management command, cron, or call in `delete_strokes`/`restore`/page reads.
  `last_cleared()` (`:118-125`) looks at any `deleted_rev`-ordered stroke with a
  `clear_batch`, regardless of its `deleted_at` age.
- Show: throwaway test created a stroke with `deleted_at = now - 8 days` on a board,
  requested `/hub/board/` and other board endpoints: the old row remained. Clearing
  another board was the only way the test saw it removed
  (`tests/test_board.py:168-177` relies on that). If a board is never cleared
  again, deleted strokes accumulate forever and `changes` keeps reporting old
  deletions; `Bring back the last board` can resurrect a batch older than 7 days if
  no later clear happened.
- Right behaviour: purge old soft-deleted strokes on a schedule (cron/DO alarm/D1
  batch) and/or at read/change time, and make `last_cleared()` ignore batches older
  than `PURGE_AFTER` (verify `deleted_at` of batch). Keep the 7-day restore guarantee.

## 6. Board creation and board-limit checks have race conditions — Read

- Where: `apps/boards/models.py:51-54` `Board.for_household` does
  `filter(household=...).first()` then `create(household=...)` with no uniqueness
  constraint on `household_id`; two simultaneous first requests (Home/Board/idle
  all call it) can create two `Board` rows, after which `.first()` silently picks
  one and the other is orphaned. Also `add_stroke` checks `MAX_STROKES` at `:77`
  and `restore_strokes` at `:99` **before** acquiring the row lock in
  `_next_revision()` (`:63`), so concurrent requests can both pass the count check
  and exceed 3000 visible strokes; a concurrent retry with same `client_id` can
  pass the `existing` check and then hit the unique constraint as an uncaught
  `IntegrityError` (500) instead of returning the existing stroke.
- Show (reasoned; not reproduced in a thread test): anonymous/authorized concurrent
  GET `/hub/` on a new household can both create boards (no unique constraint in
  Postgres schema); interleave two `add_stroke` calls with visible count 2999 and
  both can insert. Tests only run sequentially.
- Right behaviour: enforce at most one board per household (unique index/insert-or-
  ignore/DO) or lock; perform idempotency and limit checks inside the same
  serialized transaction/DO after acquiring the board lock; catch unique conflict
  and return existing. The proposed D1 schema in `DATA.md` adds a unique index as a
  suggestion.

## 7. Uploaded photo can be orphaned in vUpload (quota leak) if complete or DB save fails — Verified (failure path)

- Where: `apps/photos/views.py:63-84` calls `store.put(...)`; `store.py:77-97`
  performs create → PUT to Spaces → `POST complete`, and only returns `file_id`
  after all three succeed. If the PUT succeeds and `complete` fails/times out,
  `put` raises `StoreError` with no file id handed back (and even if known there is
  no delete retry), so vHub cannot delete the stored/pending object; vUpload’s
  sweeper only removes pending uploads after 24 h, and a completed-but-response-
  lost upload stays ready forever because no `SlideshowPhoto` row exists. Similarly
  if `SlideshowPhoto.objects.create` fails after `put` returns, nothing deletes the
  vUpload object. Limits mean the household’s real usage can exceed what the
  photos page shows.
- Show: throwaway test replaced `get_store()` with a store whose `put` raises
  `StoreError` (simulating a post-upload failure) and posted a valid PNG: response
  redirected with error message, no `SlideshowPhoto` row, and `delete` was never
  called (`st.deleted == []`). The real `VUploadStore.put` path loses the file id on
  `complete` failure at `store.py:96` / `VUploadStore._call` raise.
- Right behaviour: have `put` attempt `DELETE /v1/files/<id>` on any failure after
  `POST /v1/uploads` created an id (best effort, log failure), and delete the file
  if the DB row insert fails; or write a pending photo row/outbox first and purge
  orphans. Preserve user-facing flash message text.
