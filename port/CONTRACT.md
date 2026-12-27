# vHub HTTP, upstream and cookie contract

Reference: the Django app in this worktree (branch `blood`). Line numbers below are
from this checkout. Everything is stated as the Django app behaves, including where
that differs from its README or is a bug (see `BUGS.md`).

## Route count

Django's own resolver (`django.urls.get_resolver().url_patterns`, walking resolvers,
with `config.test_settings`, and 26 migrated tables) reports **140 URL patterns**
(including django.contrib.admin, allauth, and the two shadowed/shadowing
`/accounts/login/` entries). The complete resolver list is in Appendix A. `/healthz`
is additionally intercepted in `config/asgi.py:27-30`, before Django sees the request.
`/static/...` is served by WhiteNoise (`config/settings.py:68-69`, `191-199`) and is
not a URL-pattern route.

## Global request/response behaviour

- Middleware order: `SecurityMiddleware`, `WhiteNoiseMiddleware`, `SessionMiddleware`,
  `CommonMiddleware`, `CsrfViewMiddleware`, `AuthenticationMiddleware`,
  `observability.UserMiddleware`, `MessageMiddleware`, `XFrameOptionsMiddleware`,
  `allauth.account.middleware.AccountMiddleware`, `observability.profiling.ProfileMiddleware`
  (`config/settings.py:67-81`).
- Production (DEBUG=False): HTTPS redirect (301) for HTTP, HSTS 1 year
  (`SECURE_HSTS_SECONDS=31536000`, `config/settings.py:35-39`), secure session/CSRF
  cookies (`:36-37`). DEBUG: session cookie `sessionid`, CSRF cookie `csrftoken`;
  production: `__Host-sessionid`, `__Host-csrftoken` (`:26-27`, `:42-43`).
  `SESSION_COOKIE_HTTPONLY=True`, `SESSION_COOKIE_SAMESITE=Lax`,
  `CSRF_COOKIE_SAMESITE=Lax` (`:28-30`), and `SESSION_COOKIE_AGE=31536000` (1 year,
  `:32`). CSRF cookie is readable by JS unless Django default changes (the templates
  emit the token into markup/data attributes). CSRF failures are Django `403` HTML;
  POST/PUT/PATCH/DELETE require a valid CSRF token/cookie (all POST routes below do
  unless marked exempt; none are exempt).
- `X-Content-Type-Options: nosniff`, `Referrer-Policy:
  strict-origin-when-cross-origin`, `X-Frame-Options: DENY` (Django defaults from
  `config/settings.py:33-34` and middleware).
- `MessageMiddleware` stores flash messages in the signed session; responses render
  them into HTML (`notice ...`) and do not set a separate cookie.
- Signed-in identity is a standard Django session (`django_session`), set by
  allauth/Pocket ID or local admin login. `request.user` is the custom `users.User`
  (`apps/users/models.py:4-8`), resolved to the household by
  `apps/households/access.py:25-34`.
- Access decorators:
  - `household_required` (`apps/households/access.py:37-52`): unauthenticated ->
    `302 /login/?next=<full path>`; authenticated with no adult (`admin`/`member`)
    membership -> render `hub/no_household.html` with **403**; otherwise sets
    `request.household`, `request.membership`, `request.device=None`.
  - `hub_access` (`apps/households/access.py:59-80`): authenticated adult goes
    through `household_required`; otherwise looks up `vhub_device` cookie via
    `apps/devices/pairing.py:92-105`. No valid device: if User-Agent contains
    `vHubShell/` -> `302 /pair/`, else `302 /login/?next=<full path>`. Valid device:
    sets `request.device`, `request.household=device.household`,
    `request.membership=None`; sets Sentry user `{id: "device:<pk>", username: name}`.
  - `admin_required` (`apps/households/access.py:83-90`): after `household_required`,
    non-admin membership -> **404**.
- The reusable partial/template responses are server-rendered HTML; HTMX sends normal
  POST/GET form requests (`hx-boost`, `hx-post`, `hx-get`, `HX-Request` etc. are not
  branched on). Success is HTML unless the table says JSON/204.
- Sentry/Pyroscope (`observability/`) don't affect client responses.

## Application routes (not Django admin)

All paths are exact; trailing slashes matter. “Auth” is the decorator/check actually
applied. “Who calls” is the template/JS/shell or upstream service in this repo.

### Sign-in, root, health

| Route (Django path) | Method(s) | Auth | Inputs / limits | Success / headers | Errors / side effects / who calls |
|---|---|---|---|---|---|
| `/healthz` | GET (HEAD) | none | none | `200`, `Content-Type: text/plain`, body `ok`; ASGI interception avoids DB | `config/asgi.py:24-30`; also Django view `config/urls.py:24-26`. Called by kamal-proxy healthcheck (`config/deploy.yml:18-19`), no cookies/DB. |
| `/` | GET (function accepts any; effectively GET) | none | none | `302` `Location: /hub/` if `is_shell(request)` (`User-Agent` contains `vHubShell/`, `access.py:55-56`) or `vhub_device` cookie present or not authenticated; else `302 Location: /photos/` | `config/urls.py:10-21`; no body. Called by shell/browsers. |
| `/login/` | GET (view has no method guard) | none | `?next=` optional; only kept if `url_has_allowed_host_and_scheme(next, allowed_hosts={request.get_host()})`; otherwise dropped | If authenticated: `302 /` (`LOGIN_REDIRECT_URL`); else `200` `accounts/login.html` with `start_url=/accounts/oidc/pocketid/login/` (+`?next=` URL-encoded when safe) and `configured` (bool: configured OIDC APPS) | `apps/accounts/views.py:9-19`, `config/settings.py:149-181`. Template renders POST form to Pocket ID when configured, else local-dev message (`templates/accounts/login.html:1-20`). Sets CSRF cookie/token if rendered. Called by access redirects, invite page, templates. |
| `/logout/` | POST only (`@require_POST`) | none required (works anonymous) | no body fields; CSRF | `auth_logout(request)` flushes session, then `302 /login/` (`LOGOUT_REDIRECT_URL`) | `apps/accounts/views.py:22-25`; GET -> `405`. Does not clear `vhub_device`. Called by `templates/_account_nav.html`, `templates/hub/no_household.html`, tests. |
| `/accounts/login/` | GET | none | query preserved | `302 /login/?<original query>` (RedirectView, not permanent; `config/urls.py:32`) | Shadows allauth’s `account_login` route in the resolver (both appear in Appendix A). |
| `/accounts/logout/` | GET (confirmation when authenticated; anonymous redirect) / POST (logout) | session | CSRF for POST | POST: logs out via allauth and `302` to `LOGOUT_REDIRECT_URL` (`/login/`); GET authenticated: allauth logout confirmation template; GET anonymous: redirect to logout URL with next handling | `allauth/account/views/_logout.py:19-42`; `ACCOUNT_LOGOUT_ON_GET=False` (`config/settings.py:166`). Our templates don’t override `account/logout.html`; if ported, this route should still log out on POST. |
| `/accounts/inactive/` | GET | none | none | `200` allauth inactive page (template extends `allauth/layouts/base.html` if default template) | allauth `account_inactive`. |
| `/accounts/3rdparty/login/cancelled/` | GET | none | none | `200` `socialaccount/login_cancelled.html` | Template `templates/socialaccount/login_cancelled.html`. |
| `/accounts/3rdparty/login/error/` | GET | none | none | `401` `socialaccount/authentication_error.html` | `allauth/socialaccount/views.py:120-139`; template ours. |
| `/accounts/3rdparty/signup/` | GET, POST | none | allauth SocialSignupForm | GET form / POST creates account; redirects to `/accounts/3rdparty/` or `/accounts/login/` if no pending sociallogin; `SOCIALACCOUNT_AUTO_SIGNUP=True` makes this rare | `allauth/socialaccount/views.py:33-111`; adapter allows signup (`apps/accounts/adapters.py:17-19`). |
| `/accounts/3rdparty/` | GET, POST | login required | DisconnectForm | GET connections page; POST disconnect and redirect | allauth `ConnectionsView`; template not overridden by us. |
| `/accounts/social/login/cancelled/`, `/accounts/social/login/error/`, `/accounts/social/signup/`, `/accounts/social/connections/` | GET | none | none | `301` permanent redirects to the corresponding `/accounts/3rdparty/...` route | `allauth/urls.py:43-63` legacy routes. |
| `/accounts/oidc/<provider_id>/login/` | GET shows POST form `socialaccount/login.html`; POST starts OIDC redirect | none (login_not_required) | `?next=` optional (validated by `AccountAdapter.is_safe_url` — see `QUESTIONS.md`); provider must exist (`Pocket ID` is configured in `SOCIALACCOUNT_PROVIDERS["openid_connect"]["APPS"]`, `config/settings.py:167-183`), else `404` | GET `200` form; POST `302` to Pocket ID authorization endpoint (PKCE enabled, scopes `openid profile email`, `config/settings.py:168-181`), state/PKCE saved in session | `allauth/socialaccount/providers/openid_connect/views.py:171-178`, `templates/socialaccount/login.html`. The form includes CSRF and posts to same URL (`templates/socialaccount/login.html:7-9`). Called by `/login/` form and invite login card. |
| `/accounts/oidc/<provider_id>/login/callback/` | GET (callback query `code`,`state`,`error`) | none | OIDC callback; state must resolve in session; callback URL configured in Pocket ID is `https://hub.crowdersoup.com/accounts/oidc/pocketid/login/callback/` (`README.md:99-100`) | On success: creates/updates `SocialAccount`/`User` (`userinfo` email, `given_name`, `family_name`, username=`preferred_username` or `pocketid-<sub>`, `adapters.py:21-34`), logs user in, fires `user_logged_in` -> accepts email invites (`apps/households/signals.py:10-25`), `302` to `next` (from state) or `/`; errors: cancelled -> `302` to `login_cancelled`; unknown/error -> `401` authentication_error; missing/expired state -> `401` (or strict-SameSite `_redir` GET). | `allauth/socialaccount/providers/openid_connect/views.py:52-128`, `apps/accounts/adapters.py`. `SOCIALACCOUNT_STORE_TOKENS=False` (`settings.py:161`) so no long-lived token intended; `SOCIALACCOUNT_EMAIL_AUTHENTICATION=False`, `ACCOUNT_UNIQUE_EMAIL=False`. |

### Hub screens and partials (`/hub/`)

All of these use `@hub_access` unless noted. A paired screen gets `request.device` and
no `request.membership`; a signed-in adult gets membership and device None.

| Route (name) | Method | Inputs / limits | Success response | Errors / side effects / who calls |
|---|---|---|---|---|
| `/hub/` (`hub:home`) | GET | `?idle=<int>` optional (unvalidated `int()`! `apps/hub/views.py:42`; non-int/blank -> 500, see `BUGS.md`) | `200` `hub/home.html`; context: household, theme (`light`/`dark`), `light_spans` JSON ms pairs, weather (or None), config, `idle_after`, `undo_seconds` (settings `CHORE_UNDO_SECONDS`, default 10, `settings.py:211`), today, tiles, visible lists (or [] on SourceError), agenda (today+tomorrow), board and visible strokes, error text if chores SourceError | Calls vTodo chores (cached 30 s), vJournal lists (cached 30 s), calendar agenda (cached per feed), weather (cached), `Board.for_household` (creates board on GET if missing), `SlideshowConfig.for_household` via context (get_or_create), Open-Meteo if needed. Chore error text: `Couldn't reach vTodo. Chores will be back shortly.` (`views.py:48-55,59-79`). Refresh attributes on `#main` (`templates/hub/_hub_base.html:18-24`). Called by shell, `/`, links, tests. |
| `/hub/week/` (`hub:week`) | GET | `?w=` optional; `int()`, clamped `0..4`, invalid/null -> 0 (`apps/hub/views.py:86-89`) | `200` `hub/week.html`: `week` with 7 days (Monday–Sunday for today+offset), each day’s events/chores, next-week peek rows, `has_calendars`, `calendar_errors`, `chores_error`; same hub context | Agenda fetched for 14 days starting Monday; chores today + upcoming due `>today` through Sunday; `SourceError` from chores is shown as `Couldn't reach vTodo, so chores aren't shown.` (`state.py:217-255`), calendar failures counted (`agenda.py:230-247`). Called by Home agenda link and week step arrows (`templates/hub/week.html`). |
| `/hub/day/everyone/` (`hub:day-everyone`) and `/hub/day/<int:member_id>/` (`hub:day`) | GET | Path int member id (must be a member of `request.household` or **404**; `everyone` special) | `200` `hub/day.html` with one `Tile` and chores; if no chores, tile still rendered with empty list | `member_id` from another household or nonexistent -> 404; `EVERYONE` tile aggregates chores assigned to nobody in household. Uses cached chores. Called by home tile links and tests. |
| `/hub/chores/<int:task_id>/done` (`hub:complete-chore`) | POST only | Path int task id; no body fields; CSRF | `204` empty | If task not among today’s chores (cached), re-reads fresh; still absent -> **404**. Calls `source.complete_chore(household, task_id)` (vTodo PATCH) inside try; `SourceError` -> **502** body `vTodo didn't take it. Try again.`, logs error. Always `forget_reads(household)` in `finally` (bumps generation so next screen read is fresh). Called by `static/hub/hub.js:78-99` after Undo timer expires; `pagehide` sendBeacon also posts (form body with CSRF). |
| `/hub/lists/<uuid:list_id>/` (`hub:list`) | GET | Path UUID list id; list must be in household’s visible lists (configured & not hidden, or all source lists when none configured) | `200` `hub/list.html` with tabs of all visible lists and `current` list partial; HubList has open/checked items | `SourceError` while reading -> logged and **404**; unknown/hidden list -> **404** (`views.py:142-162`). Calls vJournal lists (or fixture) cached 30 s. |
| `/hub/lists/<uuid:list_id>/items` (`hub:add-item`) | POST only | Path UUID list id; POST `text` (form field), stripped and truncated to 200 chars; empty text is a no-op returning partial | `200` `hub/_list_body.html` for current list; includes error `<p>` if write failed | Lookup via `_find_list` and refresh after write are **not** protected against `SourceError` -> 500 if vJournal unavailable (`views.py:168,178`; `BUGS.md`). Calls `source.add_to_list(household, list_id, text)`: vJournal GET list + POST ops (add or uncheck same normalized text), retry once on 409; fixture logs write. `forget_reads` after write. Returned HTML shows open items, quick-add chips for checked items; never checks off or removes. Called by HTMX add form/chips (`templates/hub/_list_body.html:1-17`). |
| `/hub/board/` (`hub:board`) | GET | none | `200` `hub/board.html`; `board_data` JSON script `{revision, strokes:[{id,p,c,w,r}], restorable: bool}`; colors swatches | Creates board if missing; no board mutation otherwise. Called by Home board card, shell, tests. |
| `/hub/board/strokes` (`hub:board-add`) | POST only | POST `stroke` JSON: `{id: UUID, p: number[] (even length 2..4000, finite numbers, not bool), c in ink/teal/success/marigold/copper/danger, w in pen/marker}`; points rounded and clamped to x 0..1600 / y 0..1000; missing c/w default ink/pen; invalid -> **400** text `Not a stroke.` | `200` JSON `{"rev": <int revision>}` | Idempotent per board+client_id: existing returns its existing rev without bumping revision (unique constraint `(board_id, client_id)`). Board full (>=3000 visible) -> **409** text `The board is full. Clear it or rub some out to keep drawing.`. Stores `member=request.membership` for signed-in adults or `device=request.device` for paired screen. Called by `static/hub/board.js:302-320` outbox and beacon. |
| `/hub/board/strokes/delete` (`hub:board-delete`) | POST only | POST `ids` comma-separated strings; UUID parses kept; invalid/empty or >500 ids -> **404** | `204` | Soft-deletes matching visible strokes: sets `deleted_rev` to new board revision, `deleted_at=now`, `clear_batch=NULL`; no revision bump if no matches. Ignored unknown ids. Called by board.js eraser/undo. |
| `/hub/board/strokes/restore` (`hub:board-restore`) | POST only | POST `ids` as above | `204` | Restores soft-deleted strokes (any deleted, even from clear? update clears deleted_rev/deleted_at/clear_batch and sets new rev) — if visible count >=3000 -> **409** same full text; if no matches no revision bump. Called by board.js undo erase. |
| `/hub/board/clear` (`hub:board-clear`) | POST only | `upto` from query string or POST form, required integer; missing/non-int -> **400** text `Which revision?` | `204` | Soft-deletes visible strokes with `rev <= upto`, tags batch UUID, sets `deleted_rev`, `deleted_at`, `clear_batch`; bumps revision; returns no body; also calls `purge()` deleting strokes with `deleted_at < now-7d`. Called by board.js after Clear Undo window (`board.js:454-464`). |
| `/hub/board/restore-cleared` (`hub:board-restore-cleared`) | POST only | no fields | `204` | Restores strokes from last clear batch (`last_cleared()`: highest `deleted_rev` with clear_batch) up to visible room 3000; if no room -> **409**; `clear_batch=NULL`; bumps rev. Called by board.js `Bring back the last board` button. |
| `/hub/board/changes` (`hub:board-changes`) | GET only | `?since=<int>` optional invalid -> 0 | `204` if `since == board.revision` (no body); else `200` JSON `{revision:int, added:[stroke as_json...], deleted:[client_id str...], full:bool, restorable:bool}` | `full=true` when since > revision (server reset); then treats since=0. `added`: visible strokes with `rev > since` ordered rev,id; `deleted`: all strokes with `deleted_rev > since` (including ones later restored? restored nulls deleted_rev, so no). `restorable` = bool(last_cleared()). Called by board.js every 2 s while visible (`POLL_MS=2000`). |
| `/hub/idle/` (`hub:idle`) | GET | `?idle=<int>` same unvalidated parsing in `_hub_context` | `200` `hub/idle.html`; context: config (get_or_create), photos (household, not hidden, `-created_at`), `night` (`config.is_night(household)` fixed night hours), `next_up` first open chore, `open_count`, `board_strokes` if board `updated_at` within 1 day, plus hub context (`idle_after`, theme, weather) | Photos are referenced via `/photos/<pk>.webp`; first photo gets eager `src`; board slide if recent. `idle.js` advances every `photo_interval_seconds` (default 15), reloads page every 10 min, returns home on tap/key. Called after idle timer in hub.js (`data-idle-url`), shell. |
| `/hub/events` (`hub:events`) | GET (stream) | none | `200` `Content-Type: text/event-stream`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`; immediately yields `retry: 5000\n\n`; every 10 s yields `event: changed\ndata: 1\n\n` when fingerprint changed, else comment `: still here\n\n`; closes after 30 min (browser EventSource reconnects) | `@hub_access`. Calls `close_old_connections()` before streaming; computes fingerprint via `sync_to_async` (thread) at start and each 10 s; exceptions logged and stream continues. Fingerprint fields (`live.py:36-60`): fresh chores sorted `(id,status,done,assignee_id)` or `"chores?"`; fresh visible lists `[(list id, [(item id,text,checked)])]` or `"lists?"`; visible photo pks; boards `(pk,revision)`; cached-only agenda day events `(date, [(title,start,end)])`; sha256(repr) hex. Cache TTL 10 s per household (`FINGERPRINT_TTL`), per-household threading lock. Called by hub.js `new EventSource(first.dataset.events)` on every hub page (`_hub_base.html:9`, `hub.js:229-232`). |
| `/hub/weather` (`hub:weather`) | GET | none | `200` `hub/_weather.html` partial; renders empty div when no location/weather | `@hub_access`; calls weather_for; partial `hx-get` itself every 900 s (`templates/hub/_weather.html:2`). |

### Photos (`/photos/`)

| Route (name) | Method | Auth | Inputs / limits | Success / headers | Errors / side effects / who calls |
|---|---|---|---|---|---|
| `/photos/` (`photos:manage`) | GET, POST | `@household_required` | POST multipart `photos` multiple files (up to Django `DATA_UPLOAD_MAX_NUMBER_FILES=40`, `settings.py:224`); each file <= `PHOTO_MAX_UPLOAD_BYTES` default 30 MiB (`settings.py:219`); accepted by Pillow formats JPEG/PNG/WEBP/HEIF/MPO (`apps/photos/processing.py:21`), max pixels 64M; no files -> flash `Pick at least one photo.` redirect | GET `200` `photos/manage.html` (all household photos including hidden, with `can_change`; `max_mb`); POST always `302 /photos/` with success/error flash messages | GET lists photos (any member can see all household photos); `can_change` = admin OR `photo.uploaded_by_id == request.user.pk` (`photos/views.py:27-28`). POST per file: size check -> `display_copy` (Pillow HEIF registered; draft JPEG/MPO, exif_transpose, thumbnail max edge 1920 LANCZOS, convert RGBA if alpha else RGB, WebP quality 82 method 4, no exif/icc) -> `store.put(owner=household:<pk>, filename=photo-<unix>.webp, content_type=image/webp, data)` -> creates `SlideshowPhoto(household, uploaded_by, file_id, width, height, size=len(data))`. Failures flash; quota_exceeded stops remaining with household message; orphan risk described in `BUGS.md`. Called by account nav (`templates/_account_nav.html`) and phone UI upload form. |
| `/photos/<int:photo_id>.webp` (`photos:image`) | GET (view has no method guard; HEAD works; unsafe methods hit CSRF if POST) | `@hub_access` (adult of household or paired screen) | Path photo id; `If-None-Match` optional exact ETag | Found: `200`, `Content-Type: image/webp`, `ETag: "<file_id>"`, `Cache-Control: private, max-age=31536000, immutable`; `Content-Length` if store knows length; body streamed chunked through `<int:photo_id>.webp`; matching `If-None-Match` -> `304` with same ETag/Cache-Control (no body) | Photo lookup restricted to `request.household` -> **404** if another household/unknown; store not found (404 or `not_found`) -> **404**; other store error -> logged, **502**. Streams from vUpload presigned GET (5 min URL internal) or local file; never redirects client to vUpload/Spaces. Hidden photos are still served by id. Called by `idle.html`, `manage.html`, tests. |
| `/photos/<int:photo_id>/hide` (`photos:toggle-hidden`) | POST only | `@household_required` | Path photo id; CSRF | `302 /photos/` | Photo must belong to household and caller `_can_change` else **404** (`photos/views.py:180-188`); toggles `is_hidden`, saves only that field. Called by manage page form. |
| `/photos/<int:photo_id>/delete` (`photos:delete`) | POST only | `@household_required` | Path photo id; CSRF | `302 /photos/`; success flash `Photo deleted.` | `_can_change` else **404**; calls `store.delete(file_id)` (vUpload DELETE 404 treated ok; local unlink missing ok); on `StoreError` logs, flash error, leaves row, **302**; on success deletes `SlideshowPhoto` row, flash success. Called by manage page form. |

### Household, settings, invites

| Route (name) | Method | Auth | Inputs / limits | Success | Errors / side effects / who calls |
|---|---|---|---|---|---|
| `/household/` (`household`) | GET, POST | `@household_required` (any adult can GET; POST only admin) | POST fields `op` and values below; all forms CSRF. Non-admin POST -> flash `Only an admin can invite people.` redirect; unknown op redirect silently. | GET `200` `households/household.html` with household, members (with pending invites), other open invites, calendars, active devices, new link if admin `?link=<invite pk>` belongs household, `email_enabled`, adult roles. POST `302 /household/` (or `?link=<pk>` after invite). | POST admin ops (`apps/households/views.py:19-80`): `invite` -> `invites.create_invite` (email validated, role must admin/member else error `Only adults are invited; kids don't sign in.`, member must be same household & unjoined, duplicate member email `iexact` refused, replaces old open invites for same household+email case-insensitively, 14-day expiry, random token 24 bytes); sends email if enabled (records `emailed_at`), redirect `?link=<invite.pk>`; `add_calendar` -> `webcal://` rewritten to `https://`, URLValidator https only, name trimmed 60 default `Calendar`, member optional within household, creates `CalendarSource`; `remove_calendar` -> deletes source by pk within household; `revoke_device` -> sets `HubDevice.revoked_at=now` by pk within household, device loses access; `revoke` -> deletes unaccepted `HouseholdInvite` by pk within household. Called by menu, settings links, email invite links, device/calendar forms. |
| `/household/settings/` (`hub-settings`) | GET, POST | `@household_required` + `@admin_required` (non-admin authenticated -> 404; unauthenticated -> login; no membership -> 403) | GET `?workspace=<int>` optional preview; POST ops listed in `settings_views.py:274-283`: `save_chores`, `save_people`, `add_member`, `remove_member`, `save_lists`, `find_place`, `set_place`, `save_weather`; CSRF all forms. | GET `200` `households/settings.html` with vTodo workspaces/projects/people, members, roles, palette, vJournal lists merged with rows (including missing), `place_results` popped from session, errors; POST `302` to `/household/settings/` or fragment/query URLs as coded, flash messages. | `save_chores`: validates workspace in vTodo `workspaces()` and every chosen project in `projects(workspace)`, rejects no workspace/projects/no offered (messages errors), saves `vtodo_workspace_id`, sorted unique `vtodo_chore_project_ids`; warning about remapping people when workspace changes. `save_people`: atomic loop over POST `member` order; `m<pk>-name` trimmed 40 (kept if nonempty), `m<pk>-color` only if `^#[0-9A-Fa-f]{6}$` (uppercased), `m<pk>-assignee` int or None, sets sort_order; no validation assignee is offered. `add_member`: name required trimmed 40, role in Role values else `kid`, color valid hex else palette cycling by member count, assignee int optional, sort_order last+1 (or 0), creates member; hint to invite if adult. `remove_member`: refuses self (`You can't remove yourself.`) and last admin (`The household needs another admin first.`); deletes member (cascades invites member fk). `save_lists`: offered list index from source; when vJournal fails (`offered=None`) only rows already in `household.lists` are kept/updated, new ids skipped; only ids in offered (or existing) processed; `shown` list determines `is_hidden`; names trimmed 80; sort_order = POST order; creates rows for newly shown; atomic. `find_place`: `weather.find_places(query)` posts to Open-Meteo geocoding, stores max 5 results in `request.session["place_results"]`; on RequestException flash error; no results error. `set_place`: `latitude`/`longitude` floats, range -90..90 / -180..180 else redirect no message; label first 120 chars trusted from POST; saves `latitude,longitude,place_name`. `save_weather`: if `clear` truthy clears place/coords/name; else `fahrenheit = POST["unit"] != "C"`; saves. `places` session is popped on GET. Called by Household `Hub settings` link. |
| `/invite/<str:token>/` (`invite`) | GET (view accepts other methods identically; side-effecting GET) | none | Path token string (up to path no slash); matches `HouseholdInvite.token` unique; must be `accepted_at is None` and `expires_at > now` (`is_open`). | Invalid/expired/accepted -> `404` render `households/invite_gone.html`. Valid + already authenticated -> `invites.accept(found, request.user)` (atomic, locks invite row), flash `Welcome to <household.name>!`, `302 /household/`. Valid + anonymous -> `200` `accounts/login.html` with invite context (`Join <household name>`, inviter name) and `start_url=/accounts/oidc/pocketid/login/?next=/invite/<token>/` (URL-encoded). | `apps/households/views.py:107-120`, `invites.py:99-132`. Accept adds user to household: reuses existing membership for user+household; else claims `invite.member` row if present and `user_id is None` (sets user+role) else creates new `HouseholdMember` with invite display_name/role and next sort_order. Marks `accepted_at`/`accepted_by`; does **not** require sign-in email to match invite email. Invite email link from `invites.send_invite_email`; called from email/copy link. |
| `/pair/` (`pair`) | GET (any method; no method guard; intended GET) | none | session key `pairing_device_code`; `vhub_device` cookie checked | If valid active device cookie (`device_for`) -> `302 /hub/`; else if session’s device_code maps to a pending, unexpired request reuse it; else `pairing.start()` creates new `PairingRequest` (8-char user code `XXXX-XXXX` from unambiguous alphabet, random device_code 32 bytes, expires now+10 min; retries collision up to 5) and stores raw device_code in session | `apps/devices/views.py:22-42`, `pairing.py:20-34`, `models.py:18-33`. Renders `devices/pair.html` with code, `activate_short` (host/path without scheme/trailing slash), inline SVG QR of `https://<host>/activate/?code=XXXX-XXXX` via segno (`error="m"`, scale 10, border 2, dark `#11161D`, light `#FFFFFF`, omitsize) and poll interval 5 s. `pair.html` script `fetch(data-poll, {method:"POST", headers X-CSRFToken...})` every 5 s; on approved redirects hub, on expired/denied reloads. Called by unpaired shell redirect and phone/browser. |
| `/pair/poll` (`pair-poll`) | POST only (`@require_POST`, `apps/devices/views.py:45`; GET/other -> **405**) | none (session cookie) | session key `pairing_device_code`; CSRF token/header required on POST | `200` JSON `{"status": "pending"|"approved"|"denied"|"expired"}` always; when approved also `Set-Cookie: vhub_device=<raw token>; Max-Age=315360000; Path=/; HttpOnly; SameSite=Lax` plus `Secure` when `request.is_secure()` (production behind TLS; local HTTP no Secure); removes `pairing_device_code` from session | `pairing.claim(device_code)` atomic + row lock: unknown/expired/claimed -> `expired`; pending -> `pending`; denied -> `denied`; approved -> returns `pending_token`, sets status `claimed`, clears `pending_token` (raw token handed over once; second poll -> expired); `approve` stored raw token in `pending_token` until this poll (see `BUGS.md`). Called by `devices/pair.html` script with method POST and X-CSRFToken. |
| `/activate/` (`activate`) | GET, POST | `@household_required` (any signed-in adult; admin required for approve/deny POST effect) | GET `?code=` optional; POST `code` (normalized: uppercase, keep only `CODE_ALPHABET`, needs exactly 8 -> `XXXX-XXXX`, else empty), `name` (form maxlength 60; server strips/truncates 60, default `Kitchen screen`), `op` (`approve` or anything else is treated as approve unless `deny`), CSRF | GET `200` `devices/activate.html` showing whether admin, normalized code, name default; non-admin sees `Only an admin of <household> can pair a screen.` and Back. POST admin `approve`: valid open code -> creates `HubDevice(household, name, token_hash=sha256(token), approved_by=user)`, request status approved, stores raw pending token, flash `Paired <name>. It'll switch to the hub in a few seconds.`, `302 /household/`; `deny` -> status denied, flash, `302 /household/`. | Rate limit cache key `pair-fail:<user pk>`: 10 failures per 10-minute window (cache `set` resets expiry on each failure); when `>=10`, returns `429` with error `Too many wrong codes. Wait ten minutes, then try again.` before validating code; wrong/expired/unknown code -> increments counter, returns `400` render activate with error `That code isn't waiting for approval. Check the screen: codes last ten minutes.`; successful approve/deny does not reset counter. Non-admin POST ignores action and renders page (no error status). `open_request` requires status pending and not expired; denies expired. Called by QR link / typed activate URL on phone; household page `Pair a screen` link. |

### Details of route methods for function views

Because several Django function views lack `require_GET`/`require_POST`, HTTP methods
not listed in their code path still reach the view (subject to CSRF middleware for
unsafe methods and Django’s method dispatch only where class views are used):
`root`, `login`, `pair`, `household`, `settings`, `invite`, `hub:home`,
`week`, `day`, `list_detail`, `board`, `idle`, `weather`, `events`, `photos:manage`,
`photos:image` and `photos:hide/delete`/hub posts as annotated. Routes marked
POST-only use `@require_POST` (including `pair_poll`, `logout`, complete-chore,
add-item, board mutations, photo hide/delete); `changes` uses `@require_GET`.

## Calls vHub makes to vTodo

Source file `apps/sources/live.py`, wrapped by `apps/sources/__init__.py:139-162`.
`HUB_SOURCE=fixture` uses `apps/sources/fixtures/cpu.json` and never calls vTodo.
Live mode requires non-empty `VTODO_API_TOKEN` (constructor raises `SourceError` if
empty), base URL `VTODO_API_URL` default `https://vtodo.crowdersoup.com` (rstrip `/`).
All calls use `requests.Session` with headers `Authorization: Token <VTODO_API_TOKEN>`,
`Accept: application/json`, timeout 5 s (per request); workspace-scoped calls add
`X-Workspace-Id: <household.vtodo_workspace_id>`. Paths are under `/api/v1/`.
A response >=400 raises `SourceError("vTodo <METHOD> <path>: <status> <text[:200]>")`;
network `RequestException` raises `SourceError("vTodo unreachable: ...")`; empty body
returns `None`; non-empty is JSON. `_results` accepts either a raw list or an object
with `"results"` list (`live.py:48-50`).

| When | Request | Fields / shape relied on | Use / side effect |
|---|---|---|---|
| `done_status(household)` on almost every read/write; cached in Django cache key `vtodo-done:<workspace_id>` for 1 h (`live.py:52-60`) | `GET statuses/` (no workspace header) | response list/envelope of objects; uses `slug` (string), `is_done` (bool truthy); picks first `is_done`, fallback literal `"done"` if none | Determines done status slug for filtering tasks and for PATCH target. |
| `chores(household, today)` (Home/day/idle/week/complete validation/fingerprint) | `GET tasks/` for each id in `household.vtodo_chore_project_ids` (parallel via `fetch_all`, max 8 threads); each call `?project=<id>`; if project list empty, one `GET tasks/` with no `project` param (`live.py:62-70,72-102`) | Each task object: `id` int, `title` str, `status` str, `assignee` int|null (optional), `due_date` ISO date string `YYYY-MM-DD`|null (optional), `completed_at` ISO datetime string (supports `Z` replaced with `+00:00`; optional), `is_archived` truthy optional, `recurrence_days` int|null optional, `recurrence_from` str optional (default "") | Filters: skip `is_archived`; `is_done = status == done_slug`; if done: skip if no `completed_at`; include only if `completed_at.astimezone(household.tz).date() == today`; if open: skip if `due_date` is None or `due_date > today` (overdue/today included). Output `Chore(id,title,assignee_id=assignee,due_date,status,done,recurrence_days,recurrence_from)`, sorted `(done, due_date or today, id)`. `title` displayed in hub HTML; `status` only used for done matching/fingerprint; `recurrence_days`/`recurrence_from` used by `Chore.subtitle` (`sources/__init__.py:34-49`): 1 Daily, 7 Weekly, other `Every N days`, due lateness `since yesterday`/`since <weekday>`. |
| `upcoming_chores(household, today, until)` (Week screen) | Same `GET tasks/` per project as above | Same task fields (`id,title,status,assignee,due_date,is_archived,recurrence_days,recurrence_from`) | Skips archived, done (`status == done_slug`), missing due_date; includes only `today < due_date <= until`; returns Chore with same fields and `done=False`, sorted `(due_date, id)`. |
| `complete_chore(household, task_id)` (POST `/hub/chores/<id>/done`) | `PATCH tasks/<task_id>/` with workspace header; JSON body `{"status": <done_slug>}` | Only status code matters; any 2xx returns None (body ignored) | Marks task done. vHub validates task id was in today’s chores first (`hub/views.py:122-139`). `log.info("vTodo: task %s done", task_id)`. No retry; 5 s timeout. |
| `workspaces()` (Hub settings GET / save_chores validation) | `GET workspaces/` (no workspace header) | list/envelope objects with `id` int, `name` str | Offered workspace select and validation set; ignores other fields (e.g. `kind`). |
| `projects(workspace_id)` (Hub settings GET preview/save_chores validation) | `GET projects/` with `X-Workspace-Id: workspace_id` | list/envelope objects: `id`, `name`, `color` optional (empty string if null/missing), `is_archived` truthy skipped | Offered projects with color swatch; validation set for save_chores. |
| `assignees(workspace_id)` (Hub settings GET) | `GET assignees/` with `X-Workspace-Id: workspace_id` | list/envelope objects: `id`, `name`, `kind` optional default `"person"`; entries with `kind == "agent"` skipped | Offered vTodo people select for mapping members. |

No other vTodo endpoints are called (no attachments, no workspaces membership, no task
writes other than status PATCH). `fetch_all` propagates the first exception from
`pool.map`; callers wrap `SourceError` into user-visible messages or fallback.

## Calls vHub makes to vJournal

Source `apps/sources/vjournal.py`, used when `VJOURNAL_API_TOKEN` is non-empty (in
either HUB_SOURCE mode; otherwise fixture lists). Base URL `VJOURNAL_API_URL`
default `https://vjournal.crowdersoup.com`; prefix `/api/v1/`; session headers
`Authorization: Bearer <token>`, `Accept: application/json`; timeout 5 s. A
`RequestException` -> `SourceError("vJournal unreachable: ...")`. Status >=400:
tries `resp.json()["error"]` (`code`, `message`) and raises
`SourceError("vJournal <METHOD> <path>: <status> <code>: <message>")`; malformed
error body falls back `{"code":"error","message":<text[:200]>}`. Success always
`resp.json()` (even for empty body would raise JSON error, which is not wrapped).

| When | Request | Fields / shape relied on | Use / side effect |
|---|---|---|---|
| `list_index(household)` (Hub settings GET/save_lists validation; `visible_lists` when household has no `HouseholdList` rows) | `GET lists` | object `{"lists": [ ... ]}`; each entry `id` str, `path` str (human title = `path.rsplit("/",1)[-1].removesuffix(".list")`), `owner` optional str (default "") | Returns `[{id,title,owner}]` for settings list chooser and fallback list set. |
| `get(list_id)` / `lists(household, ids)` (Home, list page, add_item lookup/refresh, fingerprint, settings preview via list_index only) | One or more `GET lists/<list_id>` (parallel `fetch_all`, max 8); `lists()` without ids first GETs index then fetches each id; per-list `SourceError` is logged and that list omitted, others kept (`vjournal.py:58-70`) | Object: `id` str, `title` str, `revision` int, `items` list of `{id: str, text: str, checked: bool}` (bool() coerced) | Builds `HubList(id,title,items)`; `revision` read only by `get` used in add op `base_revision`. `open_items` = not checked, `checked_items` = checked; UI shows open items and checked items as quick-add chips. |
| `add_to_list(household, list_id, text)` (POST `/hub/.../items`) | First `GET lists/<list_id>` (via `get`) to read current `items` and `revision`; then `POST lists/<list_id>/ops` JSON `{"ops":[{"op":"uncheck","id":<item id>}], "base_revision": <revision>}` if a case/whitespace-normalized matching item exists and is checked; or `{"ops":[{"op":"add","text": <normalized whitespace text>}], "base_revision": <revision>}` if no match; if matching item already unchecked, returns it with **no POST**. On POST 409 only (`" 409 "` substring in SourceError string), retries once from fresh GET; second 409 raises. | GET as above; POST response expected full updated list object `{id,title,revision,items:[...]}` plus `results` array; for `add`, reads `data["results"][0].get("id")`; for uncheck uses matched item id; finds returned item in parsed list by id to return `ListItem(id,text,checked)`; fallback `ListItem(new_id or "", text, False)` | Text normalized `" ".join(text.split())` (empty raises `SourceError`; hub already limits POST text to 200 chars, but source method itself no length cap); matching key `normalize` = `" ".join(text.casefold().split())` (`sources/__init__.py:90-91`). Never checks off or deletes anything. Fixture equivalent logs and mutates in memory. |

## Calls vHub makes to vUpload (for completeness; detailed in VUPLOAD.md)

`apps/photos/store.py`: when `VUPLOAD_URL` and `VUPLOAD_APP_KEY` set, `VUploadStore`
uses base URL (prod `http://vupload:8080`, `config/deploy.yml:62-63`) with
`Authorization: Bearer <key>` for vUpload API, 10 s timeout (60 s for PUT, 30 s for
download); retries once on `ConnectionError` for API calls; bare `requests.Session`
(no auth) for Spaces presigned URL. Calls:
1. `POST /v1/uploads` JSON `{owner, filename, content_type, size}` -> reads `file.id`, `upload_url`, `upload_method` (default PUT), `upload_headers`.
2. `PUT upload_url` raw bytes with upload headers (only if 2xx accepted; >=300 -> `StoreError("Spaces refused the upload: <status>", "upload_failed", status)`).
3. `POST /v1/files/<id>/complete` no body; expects JSON (ignored by `put`).
4. `GET /v1/files/<id>/url?disposition=inline` -> reads `url`; then bare GET `url` with `Accept-Encoding: identity`, `stream=True`, 30 s timeout; checks status 200; streams chunks 64 KiB; `Content-Length` used only if no `Content-Encoding` header and digits.
5. `DELETE /v1/files/<id>` (treats 404 as success).
`get`/`usage` exist but vHub only uses `put`, `open`, `delete`.
Local fallback (`PHOTO_LOCAL_DIR`) names files random 16-byte hex (`secrets.token_hex(16)`), stores in directory, serves with stat size.

## Calls vHub makes to external services

- **Pocket ID** via allauth OIDC: discovers endpoints from configured `server_url` (`https://id.crowdersoup.com` prod), token and userinfo calls during login/callback; scopes `openid profile email`, PKCE enabled (`settings.py:167-183`); `SOCIALACCOUNT_STORE_TOKENS=False` means tokens not stored in `socialaccount_socialtoken`. Callback path fixed above.
- **Open-Meteo weather** (`apps/hub/weather.py:84-106`): `GET https://api.open-meteo.com/v1/forecast` params `latitude`/`longitude` rounded 3 decimals, `current=temperature_2m,weather_code,is_day`, `daily=weather_code,temperature_2m_max,temperature_2m_min`, `temperature_unit=fahrenheit|celsius`, `timezone=<household.timezone>`, `forecast_days=1`; timeout 4 s; expects current/daily arrays; rounds temperatures to int; maps WMO codes to emoji+words (moon swapped for phase; southern-hemisphere phase mirror at lat<0); timezone is household IANA string. Geocoding `GET https://geocoding-api.open-meteo.com/v1/search` params `name` (collapsed whitespace <=80 chars, min 2 else no request), `count=5`, `language=en`, `format=json`; timeout 4 s; reads results `name,admin1,country_code|country,latitude,longitude,timezone`; label `name, admin1, country_code or country`.
- **Calendar feeds** (`apps/calendars/agenda.py:75-84`): `GET <url>` (webcal:// rewritten https://) timeout 10 s, `User-Agent: vHub calendar`, stream, abort >10 MiB; accepts ICS including RRULE/recurrence exceptions/all-day/TZID.
- **Email**: SMTP (`smtp.resend.com:587`, STARTTLS, user `resend`, password `EMAIL_HOST_PASSWORD`, default from `vHub <hub@email.crowder.cloud>`, timeout 10 s) when `EMAIL_BACKEND=smtp` and password set/`EMAIL_ENABLED`; exact invite message in `apps/households/invites.py:71-96`.

## Test suite as run in this task

Environment: Python 3.13.15, Django 6.1.3, allauth 65.22.1, pytest 9.2.0, uv-managed
`.venv`; Postgres 17 throwaway Docker container on port 55441/database vhub, removed
afterwards. CI runs `uv sync --locked`, `uv run python manage.py makemigrations --check
--dry-run`, `uv run pytest -q` with `DATABASE_URL` pointing at Postgres
(`.forgejo/workflows/ci.yml:27-38`). Single process/one worker; no xdist, no browser.

Commands actually run (with `DATABASE_URL=postgres://postgres:postgres@127.0.0.1:55441/vhub`):

- `uv run python manage.py makemigrations --check --dry-run` -> **No changes detected**.
- `uv run pytest -q -p no:xdist` -> **167 tests collected: 166 passed, 1 failed**
  in ~6 s. Failure: `tests/test_caching.py::test_the_fingerprint_never_parses`
  (`tests/test_caching.py:118-131`). Reason: the fixture ICS event is dated
  2026-11-25 and `fp()` uses real `timezone.now()` (today 2026-12-26); the calendar
  part of the fingerprint is empty both before and after refresh, so `warm != cold`
  fails. This is a time-bomb test, not a current app behavior failure; re-running
  on 2026-11-25 would pass. (Also `test_hub_needs_sign_in` etc all passed.)
- Throwaway reproduction tests (created under `tests/` and deleted, never committed)
  verified `?idle=abc` and `?idle=` raising 500 in `_hub_context`; POST add-item
  raising uncaught `SourceError`; `PairingRequest.pending_token` holding a raw token;
  old deleted board strokes not purged on ordinary board requests; photo upload
  not calling delete on `store.put` failure. A check of `AccountAdapter.is_safe_url`
  found it returns **False** for absolute evil hosts (so no open-redirect finding).

## Appendix A — all 140 URL-resolver patterns

Format: `N  /pattern  name=...  callback`. Patterns 46–140 are Django admin/
allauth-account generated routes; 1–45 include the client-facing routes above.
Some names show `None` for included/unnamed patterns; the count is the resolver
walk including shadowed `/accounts/login/`.

```text
1 /healthz name=None config.urls.healthz
2 / name=root config.urls.root
3 /login/ name=login apps.accounts.views.login
4 /logout/ name=logout apps.accounts.views.logout
5 /accounts/login/ name=None django.views.generic.base.view
6 /accounts/login/ name=account_login allauth.account.views._login.view
7 /accounts/logout/ name=account_logout allauth.account.views._logout.view
8 /accounts/inactive/ name=account_inactive allauth.account.views._account.view
9 /accounts/3rdparty/login/cancelled/ name=socialaccount_login_cancelled allauth.socialaccount.views.view
10 /accounts/3rdparty/login/error/ name=socialaccount_login_error allauth.socialaccount.views.view
11 /accounts/3rdparty/signup/ name=socialaccount_signup allauth.socialaccount.views.view
12 /accounts/3rdparty/ name=socialaccount_connections allauth.socialaccount.views.view
13 /accounts/social/login/cancelled/ name=None django.views.generic.base.view
14 /accounts/social/login/error/ name=None django.views.generic.base.view
15 /accounts/social/signup/ name=None django.views.generic.base.view
16 /accounts/social/connections/ name=None django.views.generic.base.view
17 /accounts/oidc/^(?P<provider_id>[^/]+)/login/ name=openid_connect_login allauth.socialaccount.providers.openid_connect.views.login
18 /accounts/oidc/^(?P<provider_id>[^/]+)/login/callback/ name=openid_connect_callback allauth.socialaccount.providers.openid_connect.views.callback
19 /hub/ name=home apps.hub.views.home
20 /hub/week/ name=week apps.hub.views.week
21 /hub/day/everyone/ name=day-everyone apps.hub.views.day
22 /hub/day/<int:member_id>/ name=day apps.hub.views.day
23 /hub/chores/<int:task_id>/done name=complete-chore apps.hub.views.complete_chore
24 /hub/lists/<uuid:list_id>/ name=list apps.hub.views.list_detail
25 /hub/lists/<uuid:list_id>/items name=add-item apps.hub.views.add_item
26 /hub/board/ name=board apps.boards.views.board
27 /hub/board/strokes name=board-add apps.boards.views.add_stroke
28 /hub/board/strokes/delete name=board-delete apps.boards.views.delete_strokes
29 /hub/board/strokes/restore name=board-restore apps.boards.views.restore_strokes
30 /hub/board/clear name=board-clear apps.boards.views.clear
31 /hub/board/restore-cleared name=board-restore-cleared apps.boards.views.restore_cleared
32 /hub/board/changes name=board-changes apps.boards.views.changes
33 /hub/idle/ name=idle apps.hub.views.idle
34 /hub/events name=events apps.hub.live.events
35 /hub/weather name=weather apps.hub.views.weather
36 /photos/ name=manage apps.photos.views.manage
37 /photos/<int:photo_id>.webp name=image apps.photos.views.image
38 /photos/<int:photo_id>/hide name=toggle-hidden apps.photos.views.toggle_hidden
39 /photos/<int:photo_id>/delete name=delete apps.photos.views.delete
40 /household/ name=household apps.households.views.household
41 /household/settings/ name=hub-settings apps.households.settings_views.hub_settings
42 /pair/ name=pair apps.devices.views.pair
43 /pair/poll name=pair-poll apps.devices.views.pair_poll
44 /activate/ name=activate apps.devices.views.activate
45 /invite/<str:token>/ name=invite apps.households.views.invite
46–140 /admin/... Django admin generated routes (site index/login/logout/password_change/autocomplete/jsi18n/view_on_site, model changelist/add/history/delete/change/catch-all, app_list, admin logout);
   exact list of patterns in the resolver dump is:
/admin/ name=index
/admin/login/ name=login
/admin/logout/ name=logout
/admin/password_change/ name=password_change
/admin/password_change/done/ name=password_change_done
/admin/autocomplete/ name=autocomplete
/admin/jsi18n/ name=jsi18n
/admin/r/<path:content_type_id>/<path:object_id>/ name=view_on_site
/admin/auth/group/ name=auth_group_changelist
/admin/auth/group/add/ name=auth_group_add
/admin/auth/group/<path:object_id>/history/ name=auth_group_history
/admin/auth/group/<path:object_id>/delete/ name=auth_group_delete
/admin/auth/group/<path:object_id>/change/ name=auth_group_change
/admin/auth/group/<path:object_id>/ name=None
/admin/users/user/<id>/password/ name=auth_user_password_change
/admin/users/user/ name=users_user_changelist
/admin/users/user/add/ name=users_user_add
/admin/users/user/<path:object_id>/history/ name=users_user_history
/admin/users/user/<path:object_id>/delete/ name=users_user_delete
/admin/users/user/<path:object_id>/change/ name=users_user_change
/admin/users/user/<path:object_id>/ name=None
/admin/households/household/ name=households_household_changelist
/admin/households/household/add/ name=households_household_add
/admin/households/household/<path:object_id>/history/ name=households_household_history
/admin/households/household/<path:object_id>/delete/ name=households_household_delete
/admin/households/household/<path:object_id>/change/ name=households_household_change
/admin/households/household/<path:object_id>/ name=None
/admin/photos/slideshowconfig/ name=photos_slideshowconfig_changelist
/admin/photos/slideshowconfig/add/ name=photos_slideshowconfig_add
/admin/photos/slideshowconfig/<path:object_id>/history/ name=photos_slideshowconfig_history
/admin/photos/slideshowconfig/<path:object_id>/delete/ name=photos_slideshowconfig_delete
/admin/photos/slideshowconfig/<path:object_id>/change/ name=photos_slideshowconfig_change
/admin/photos/slideshowconfig/<path:object_id>/ name=None
/admin/photos/slideshowphoto/ name=photos_slideshowphoto_changelist
/admin/photos/slideshowphoto/add/ name=photos_slideshowphoto_add
/admin/photos/slideshowphoto/<path:object_id>/history/ name=photos_slideshowphoto_history
/admin/photos/slideshowphoto/<path:object_id>/delete/ name=photos_slideshowphoto_delete
/admin/photos/slideshowphoto/<path:object_id>/change/ name=photos_slideshowphoto_change
/admin/photos/slideshowphoto/<path:object_id>/ name=None
/admin/devices/hubdevice/ name=devices_hubdevice_changelist
/admin/devices/hubdevice/add/ name=devices_hubdevice_add
/admin/devices/hubdevice/<path:object_id>/history/ name=devices_hubdevice_history
/admin/devices/hubdevice/<path:object_id>/delete/ name=devices_hubdevice_delete
/admin/devices/hubdevice/<path:object_id>/change/ name=devices_hubdevice_change
/admin/devices/hubdevice/<path:object_id>/ name=None
/admin/devices/pairingrequest/ name=devices_pairingrequest_changelist
/admin/devices/pairingrequest/add/ name=devices_pairingrequest_add
/admin/devices/pairingrequest/<path:object_id>/history/ name=devices_pairingrequest_history
/admin/devices/pairingrequest/<path:object_id>/delete/ name=devices_pairingrequest_delete
/admin/devices/pairingrequest/<path:object_id>/change/ name=devices_pairingrequest_change
/admin/devices/pairingrequest/<path:object_id>/ name=None
/admin/calendars/calendarsource/ name=calendars_calendarsource_changelist
/admin/calendars/calendarsource/add/ name=calendars_calendarsource_add
/admin/calendars/calendarsource/<path:object_id>/history/ name=calendars_calendarsource_history
/admin/calendars/calendarsource/<path:object_id>/delete/ name=calendars_calendarsource_delete
/admin/calendars/calendarsource/<path:object_id>/change/ name=calendars_calendarsource_change
/admin/calendars/calendarsource/<path:object_id>/ name=None
/admin/boards/board/ name=boards_board_changelist
/admin/boards/board/add/ name=boards_board_add
/admin/boards/board/<path:object_id>/history/ name=boards_board_history
/admin/boards/board/<path:object_id>/delete/ name=boards_board_delete
/admin/boards/board/<path:object_id>/change/ name=boards_board_change
/admin/boards/board/<path:object_id>/ name=None
/admin/boards/stroke/ name=boards_stroke_changelist
/admin/boards/stroke/add/ name=boards_stroke_add
/admin/boards/stroke/<path:object_id>/history/ name=boards_stroke_history
/admin/boards/stroke/<path:object_id>/delete/ name=boards_stroke_delete
/admin/boards/stroke/<path:object_id>/change/ name=boards_stroke_change
/admin/boards/stroke/<path:object_id>/ name=None
/admin/account/emailaddress/ name=account_emailaddress_changelist
/admin/account/emailaddress/add/ name=account_emailaddress_add
/admin/account/emailaddress/<path:object_id>/history/ name=account_emailaddress_history
/admin/account/emailaddress/<path:object_id>/delete/ name=account_emailaddress_delete
/admin/account/emailaddress/<path:object_id>/change/ name=account_emailaddress_change
/admin/account/emailaddress/<path:object_id>/ name=None
/admin/socialaccount/socialapp/ name=socialaccount_socialapp_changelist
/admin/socialaccount/socialapp/add/ name=socialaccount_socialapp_add
/admin/socialaccount/socialapp/<path:object_id>/history/ name=socialaccount_socialapp_history
/admin/socialaccount/socialapp/<path:object_id>/delete/ name=socialaccount_socialapp_delete
/admin/socialaccount/socialapp/<path:object_id>/change/ name=socialaccount_socialapp_change
/admin/socialaccount/socialapp/<path:object_id>/ name=None
/admin/socialaccount/socialtoken/ name=socialaccount_socialtoken_changelist
/admin/socialaccount/socialtoken/add/ name=socialaccount_socialtoken_add
/admin/socialaccount/socialtoken/<path:object_id>/history/ name=socialaccount_socialtoken_history
/admin/socialaccount/socialtoken/<path:object_id>/delete/ name=socialaccount_socialtoken_delete
/admin/socialaccount/socialtoken/<path:object_id>/change/ name=socialaccount_socialtoken_change
/admin/socialaccount/socialtoken/<path:object_id>/ name=None
/admin/socialaccount/socialaccount/ name=socialaccount_socialaccount_changelist
/admin/socialaccount/socialaccount/add/ name=socialaccount_socialaccount_add
/admin/socialaccount/socialaccount/<path:object_id>/history/ name=socialaccount_socialaccount_history
/admin/socialaccount/socialaccount/<path:object_id>/delete/ name=socialaccount_socialaccount_delete
/admin/socialaccount/socialaccount/<path:object_id>/change/ name=socialaccount_socialaccount_change
/admin/socialaccount/socialaccount/<path:object_id>/ name=None
/admin/^(?P<app_label>auth|users|households|photos|devices|calendars|boards|account|socialaccount)/$ name=app_list
/admin/(?P<url>.*)$ name=None
```

Admin model routes have Django admin’s standard auth (staff/superuser; any active
staff with appropriate model permissions; `is_staff`/`is_superuser`), standard
GET/POST CRUD forms, delete confirmation POST (`?`/POST), and history lists. The
affected model admins are registered in `apps/users/admin.py:6`,
`apps/households/admin.py:16-20`, `apps/photos/admin.py:6-15`,
`apps/devices/admin.py:5-13`, `apps/calendars/admin.py:5-9`,
`apps/boards/admin.py:6-16`; `HouseholdInvite`/`HouseholdList`/`HouseholdMember`
are inline on Household, `PairingRequest` excludes `pending_token`/
`device_code_hash` in admin. This admin surface is a candidate to drop in the port
(see `QUESTIONS.md`).
