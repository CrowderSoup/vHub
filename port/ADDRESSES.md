# vHub addresses (S0)

Decision 2026-12-26: vHub's main address is **`https://hub.crowder.cloud`** and its old address is
**`https://hub.crowdersoup.com`**. Both are settings (`MAIN_ORIGIN`, `OLD_ORIGIN`, see
`cloudflare.config.ts`), never code. The same Worker answers at both. `worker.js` strips internal
headers, serves `/static/` at both, and S0's `core_dispatch` (using `vsuite.addresses`) decides per
request.

## Rules

- **Redirect** means an unpaired browser's `GET`/`HEAD` for an HTML page at the old address gets
  `302` to the same path and query on `https://hub.crowder.cloud` (one setting `permanent: false`;
  set true to use `301` once the old server retires). Redirects are built only from the configured
  main origin and a relative path+query; `//evil.example`, backslashes and control characters fall
  back to `/`.
- **A paired screen is never redirected.** A request at the old address with a `vhub_device`
  cookie (its cookies are host-only, so it belongs to the old address) is answered there. The
  Android kitchen shell (`User-Agent` contains `vHubShell/`, see
  `android/app/src/main/java/com/crowdersoup/vhub/HubActivity.java:57`, built with the old
  `HUB_URL`) is also never redirected. If a screen can't be paired at the old address it stays
  there to pair; `/pair/`, `/pair/poll` and `/activate/` are always answered at both.
- **Answer at both** means the old address works with no redirect: APIs, streams, static files,
  pairing, OAuth callbacks/metadata, emailed invite links, health and images.
- Program calls (any non-GET/HEAD method, and GET streams/JSON/images) are always answered at both.

## Redirect at the old address (unpaired browser GET/HEAD only)

| Route | Notes |
|---|---|
| `/` | Sends to main `/`; paired screen/shell answers at old (then root redirects to `/hub/` there). |
| `/login/` | Browser sign-in page (GET/HEAD); non-GET answer. Query `next` kept relative-only. |
| `/accounts/login/` | Compatibility redirect to `/login/` (old gets sent to main first). |
| `/hub/`, `/hub/week/`, `/hub/day/everyone/`, `/hub/day/<member_id>/`, `/hub/lists/<uuid>/`, `/hub/board/`, `/hub/idle/`, `/hub/weather` | Hub screens (paired/shell answered at old). |
| `/photos/` | Photos management HTML page (paired/shell answered at old; POST uploads answered at both). |
| `/household/`, `/household/settings/` | Phone pages (paired/shell answered at old; POSTs answered at both). |

## Answer at both addresses

| Route | Notes |
|---|---|
| `/healthz` | Health check `ok` at both. |
| `/static/**` | All copied static files, byte-identical, at both. |
| `/.well-known/**` (incl. `/.well-known/assetlinks.json`) | Metadata/asset links; never redirected (assetlinks must be served at both, not redirected). |
| `/logout/`, `/accounts/logout/` | Both addresses: POST logout answered (GET 405 answered; CSRF required). |
| `/accounts/oidc/pocketid/login/`, `/accounts/oidc/pocketid/login/callback/` | OAuth/OIDC start and callback (old callbacks/links already out keep working). |
| `/invite/<token>/` | Emailed invite links already out keep working at the old address. |
| `/pair/`, `/pair/poll`, `/activate/` | Pairing pages and POST endpoints answered at both. |
| `/hub/events` | SSE stream (S10); program endpoint answered at both. |
| `/hub/board/changes` | Board JSON delta endpoint; answered at both. |
| `/hub/chores/<task_id>/done`, `/hub/lists/<uuid>/items`, `/hub/board/strokes`, `/hub/board/strokes/delete`, `/hub/board/strokes/restore`, `/hub/board/clear`, `/hub/board/restore-cleared` | POST program/form endpoints answered at both (CSRF). |
| `/photos/<photo_id>.webp` | Photo image bytes (not HTML), answered at both. |
| `/photos/<photo_id>/hide`, `/photos/<photo_id>/delete` | POST endpoints answered at both. |
| Non-GET/HEAD methods on any route | Answered at both (CSRF applies); only GET/HEAD HTML pages redirect. |
| `/admin/**`, unused allauth routes (`/accounts/3rdparty/**`, `/accounts/inactive/`, `/accounts/social/**`, `/accounts/3rdparty/...`) | Dropped by owner decision: `404` at both addresses, never redirected. |
| `/__internal/**` | Worker-internal scheduled dispatch only (`x-vhub-internal` set by `worker.js`); incoming header stripped. |

Static is served before the app for `/static/` at both hosts. Pairing/live/`/static/` and health are
kept at the old address per RULES; S1/S10 will fill the stubbed handlers, and this file stays the
route sort for them.
