# Ideas (do not build without Aaron's approval)

Not bugs, not required for parity.

- **Scheduled cleanup**: add cron/DO alarms to delete expired `PairingRequest` rows
  and expired/accepted `HouseholdInvite` rows (and soft-deleted board strokes: that
  part is tracked as a bug). Keeps D1 small and reduces stale secrets.
- **Multi-household switching**: `HouseholdMember` and invite acceptance support a
  user in multiple households, but `membership_for()` always picks the lowest
  `household_id` (`apps/households/access.py:25-34`) and there is no switcher. A
  household picker / active-household preference would make invites between
  households useful.
- **Photo orphan outbox**: if vUpload stays an HTTP service, add a `PendingDeletion`
  outbox style queue (as vTodo has) for photo deletes/orphans and expose household
  storage usage (`GET /v1/owners/<owner>/usage`) on the Photos page/settings.
- **SSE Last-Event-ID / named revisions**: include a revision id in SSE `id:` and
  mark `changed` events so reconnects can skip duplicate reloads. (Client currently
  only reloads on event, so this is additive.)
- **Better photo bandwidth path**: optional client-side pre-resize/EXIF-strip for
  JPEG/PNG/WebP in browsers that support WebP encode (HEIC still server), keeping
  server verification; reduces upload time for large phone photos.
- **Board thumbnails/cheap polls**: `changes` currently returns full added strokes
  every poll; for 3000 large strokes this can be megabytes. A compact summary /
  compression / board DO push could reduce kitchen-screen bandwidth while keeping
  JSON shape for old clients.
- **Accessibility/visual polish**: Skylight/Chrome 95 fallbacks (e.g. `dvh` already
  handled in README) and larger text; only if owner wants changes beyond parity.
- **Admin replacement**: a small staff-only Worker page for household/settings
  inspection (read-only) could replace Django admin if `/admin/` is dropped; do not
  build until asked.
