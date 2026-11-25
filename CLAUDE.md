# vHub

Django 6 on uvicorn, HTMX, Python 3.13, uv. Read README.md first; the design
is the vJournal note "vHub Design" (its "Build decisions (2026-11-25)" section
overrides the rest where they differ).

- Checks: `uv run pytest -q` and `uv run python manage.py makemigrations --check --dry-run`.
- Screens read chores and lists only through `apps.sources.get_source()`; never
  call vTodo or vJournal from a view.
- The hub never checks off, removes or clears list items, and never reopens a
  chore: completing a recurring vTodo task creates its next copy. A tap waits
  out its Undo window in the browser (`static/hub/hub.js`) before it's sent.
- Photos: only display copies (WebP, no EXIF) go to vUpload, through
  `apps.photos.store`. Serve them from vHub with immutable caching, never by
  handing out vUpload's short-lived URLs.
- Kiosk UI: nothing tappable under 64px; colours from the vSuite tokens in
  `static/vendor/vsuite-theme` (copied from vJournal's packages/theme; don't edit).
- Merges to main deploy. Claude may merge and deploy vHub alone.
