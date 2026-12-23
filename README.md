# vHub

The family hub for vSuite: the shared touch screen in the kitchen (replacing
the Skylight's software, keeping its hardware) and the web pages that set it
up. The design and phases are in the vJournal note **vHub Design**.

This is **Phase 0**: a browser prototype of `/hub` against real CPU data, plus
the idle photo slideshow, which stores its photos in vUpload.

| Screen | URL | What it does |
|---|---|---|
| Home | `/hub/` | Clock, a tile per person (plus **Everyone** for chores nobody here has), list cards |
| My Day | `/hub/day/<member>/`, `/hub/day/everyone/` | Big chore cards. A tap shows done with a 10 s Undo; only then does it reach vTodo |
| List | `/hub/lists/<vjournal list id>/` | Open items, an Add box, and quick-add chips from checked items (re-adding unchecks) |
| Board | `/hub/board/` | A whiteboard everyone shares: draw with a finger (6 colours, pen, marker, eraser, undo). Clear waits out a 10 s Undo, and "Bring back the last board" undoes it later. Shown on Home as a card, and first in the slideshow for a day after it's drawn on |
| Idle | `/hub/idle/` | Photos, clock, Next up. Shown after `idle_after_seconds` without a touch; a dim clock at night |
| Photos | `/photos/` | Adults add, hide and delete slideshow photos from a phone |
| Household | `/household/` | Who's in it; admins invite adults by email (they join when they sign in with Pocket ID) |

## How it works

- **Django 6 on uvicorn** (ASGI), HTMX, no build step. The screens refresh
  every 30 s (SSE comes with pairing in Phase 1), and the refresh waits while
  a chore tap is pending or someone is typing.
- **Sign-in** is Pocket ID. Until device pairing (RFC 8628, Phase 1) the hub
  screens need an adult (Admin or Member) signed in.
- **Chores** come from `apps/sources`: `HUB_SOURCE=fixture` reads
  `apps/sources/fixtures/cpu.json` and only logs writes; `HUB_SOURCE=live`
  reads vTodo's API (`VTODO_API_TOKEN`, `X-Workspace-Id`). A chore is shown
  when it's in the household's chore projects and open and due today or
  earlier, or was completed today (in the household's time zone).
- **Lists** come from vJournal's lists API (its `docs/LISTS-API.md`) as a
  vJournal agent, with `VJOURNAL_API_TOKEN`; without it, from the fixture.
  Adding unchecks a matching checked item, or adds; nothing is ever checked
  off or removed. A write sends the revision it read, and retries once if
  someone else edited the list in between.
- **Board** (`apps/boards`): strokes are kept as vectors in vHub's own database, in a
  1600×1000 space with colours as vSuite token names, so they're sharp at any size and
  redraw in the dark theme. `static/hub/board.js` draws on a canvas, sends each stroke
  from an outbox that retries, and asks every 2 s what changed since the revision it
  last saw. The hub's refresh leaves the Board screen alone. Erased and cleared
  strokes can be brought back for 7 days, then they're purged.
- **Photos**: an upload (JPEG, PNG, WebP, HEIC) becomes a WebP of at most
  1920 px on its long side, turned upright, with all EXIF dropped; the original
  isn't kept. It's stored in vUpload as owner `household:<id>` and served from
  `/photos/<id>.webp` with `Cache-Control: immutable`, so the kitchen screen
  downloads each photo once rather than on every loop (vUpload's own links last
  5 minutes). Without `VUPLOAD_URL`/`VUPLOAD_APP_KEY` photos go to `var/photos`.

## The kitchen screen (android/)

The Skylight runs `android/`, the vHub shell: a full-screen WebView on
`/hub/`, set as the home screen, screen kept on. Everything on it is served
by vHub, so it changes by deploying vHub, not by reinstalling the app. Build
it on an x86_64 machine with Docker (the NUC): `cd android && ./build-apk.sh`,
then `adb install -r dist/vhub-shell.apk`. The Skylight's WebView is Chrome
95, so keep the CSS working there (e.g. a `100vh` line before each `100dvh`).

The signing key is never in git. The build reads `android/keystore.properties`
(`storeFile`, `storePassword`, `keyAlias`, `keyPassword`; `storeFile` is
relative to `android/`), and git ignores it and the keystore. An APK signed
with a different key won't install over the old one: uninstall that first.

`adb shell am start -n com.crowdersoup.vhub/.HubActivity -d <url>` opens an
https URL on hub.crowdersoup.com or id.crowdersoup.com in it, e.g. a Pocket ID
one-time sign-in link. How the Skylight was opened up (backup, debug boot,
restore) is in the vJournal note "vHub Design".

## Local development

```sh
cp .env.example .env
uv sync
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py seed_cpu --file apps/households/seed.example.json --admin <that username>
uv run uvicorn config.asgi:application --port 8040 --reload
```

Sign in at `/admin/login/?next=/hub/` (Pocket ID isn't needed locally). Add
`?idle=5` to a hub URL to see the slideshow after 5 seconds.

Tests: `uv run pytest -q`, and `uv run python manage.py makemigrations --check --dry-run`.

## Deploying

Pushes to `main` deploy with Kamal from Forgejo once the tests pass (`.forgejo/workflows/ci.yml`),
built on the droplet. Repository secrets: `KAMAL_REGISTRY_PASSWORD`,
`CROWDER_CLOUD_SSH_KEY`, `SECRET_KEY`, `DATABASE_URL`, `POCKET_ID_CLIENT_ID`,
`POCKET_ID_CLIENT_SECRET`, `VTODO_API_TOKEN`, `VUPLOAD_APP_KEY`, and optionally
`SENTRY_DSN` and `PYROSCOPE_PASSWORD`.

`scripts/set-secrets.sh` sets them from your environment without printing them.

Before the first deploy:

1. crowder-cloud Terraform: the `vhub` database, login and PgBouncer pool, and
   the `hub` A record.
2. Pocket ID: an OIDC client with callback
   `https://hub.crowdersoup.com/accounts/oidc/pocketid/login/callback/`.
3. vUpload (in the vUpload repo):
   `kamal app exec --reuse "/vupload apps create vhub --max-file 5MiB --max-owner 1GiB --types image/webp"`.
4. vTodo: an API token for a "vHub" agent that can change CPU's tasks, and
   vJournal: a "vHub" agent (Agents and API) for `VJOURNAL_API_TOKEN`.
5. GlitchTip: a `vhub` project for `SENTRY_DSN`.
6. After the first deploy, sign in once. Copy `apps/households/seed.example.json`
   to `household.json` (git ignores it), put your household in it, get it into
   the app container, and run there:
   `python manage.py seed_cpu --file household.json --admin <username>`.
