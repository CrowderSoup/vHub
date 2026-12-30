# vHub data model, migration to D1, and durable secrets

Source of truth: Django migrations in `apps/*/migrations`, models, and a migrated
Postgres 17 schema generated from `manage.py migrate` (26 tables in `public`,
including Django built-ins/allauth and `django_migrations`). Counts include all 26;
there are 12 vHub app model tables + `django_admin_log`, 7 Django/auth/session
tables, 5 allauth tables, and `django_migrations` (26 total). `config/settings.py`
uses `AUTH_USER_MODEL = "users.User"` and `DEFAULT_AUTO_FIELD = BigAutoField`.

## Tables (26 after migration, every table, columns, constraints, indexes)

Notation: `!` = NOT NULL, `?` = nullable, defaults in parentheses. PK/unique/FK/index
constraints are listed exactly as Postgres names/definitions; Django creates implicit
indexes for every FK and unique constraint. All timestamps are `timestamptz`; all
JSON columns are `jsonb`. FKs are `DEFERRABLE INITIALLY DEFERRED` in Postgres.

### 1. vHub-owned tables

1. **`households_household`** (`apps/households/models.py:19-44`, migration `households/0001_initial.py` + `0003_weather_place.py`)
   - Columns: `id` bigserial PK; `name` varchar(100) !; `slug` varchar(50) !; `timezone` varchar(64) ! default `'America/Denver'` (validator `_valid_timezone` in Python only); `vtodo_workspace_id` integer? (Check >=0); `vtodo_chore_project_ids` jsonb ! default `[]`; `created_at` timestamptz ! auto_now_add; `fahrenheit` boolean ! default true; `latitude` double precision?; `longitude` double precision?; `place_name` varchar(120) ! default `''`.
   - Constraints/indexes: PK (`id`); unique `slug` (`households_household_slug_key`, plus pattern index); check `vtodo_workspace_id >= 0` (`households_household_vtodo_workspace_id_check`).
   - Python properties: `tz` (`zoneinfo.ZoneInfo(timezone)`), `vupload_owner = "household:<pk>"` (`models.py:37-43`). Timezone validation only runs through Django model validation (admin/forms), not DB; seed/import can insert invalid strings.

2. **`households_householdmember`** (`models.py:46-80`, `0001_initial.py`)
   - Columns: `id` bigserial PK; `household_id` bigint ! FK -> households_household ON DELETE CASCADE; `user_id` bigint? FK -> users_user ON DELETE SET NULL; `display_name` varchar(40) !; `color` varchar(7) ! default `'#0F766E'`; `role` varchar(10) ! default `'member'` (choices admin/member/kid; no DB check); `vtodo_assignee_id` integer? (Check >=0); `sort_order` smallint ! default 0 (Check >=0).
   - Constraints/indexes: PK; unique partial `one_membership_per_user` on `(household_id, user_id) WHERE user_id IS NOT NULL`; implicit indexes on `household_id`, `user_id`; `ordering = ["sort_order", "id"]`.
   - Important for D1: partial unique index maps directly to SQLite partial unique index. Python `is_adult` = role in admin/member.

3. **`households_householdlist`** (`models.py:83-100`, `0001_initial.py`)
   - Columns: `id` bigserial PK; `household_id` bigint ! FK CASCADE; `vjournal_list_id` uuid !; `title_override` varchar(80) ! default `''`; `sort_order` smallint ! default 0 (Check >=0); `is_hidden` boolean ! default false.
   - Constraints/indexes: PK; unique `one_row_per_list` (`household_id`, `vjournal_list_id`); implicit household index; `ordering=["sort_order","id"]`.
   - Python stores UUID values in Postgres `uuid`; vJournal API sends hyphenated UUID strings.

4. **`households_householdinvite`** (`models.py:117-155`, migration `0002_invites.py`)
   - Columns: `id` bigserial PK; `household_id` bigint ! FK CASCADE; `member_id` bigint? FK -> member ON DELETE CASCADE; `display_name` varchar(40) !; `email` varchar(254) !; `role` varchar(10) ! default `'member'` (admin/member/kid choices; create_invite rejects kid); `token` varchar(64) ! unique default `secrets.token_urlsafe(24)` (~32 chars); `invited_by_id` bigint? FK -> users_user ON DELETE SET NULL; `created_at` timestamptz !; `expires_at` timestamptz ! default now+14 days; `emailed_at` timestamptz?; `accepted_at` timestamptz?; `accepted_by_id` bigint? FK -> users_user ON DELETE SET NULL.
   - Constraints/indexes: PK; unique `token` (plus varchar_pattern_ops index); implicit indexes on household/member/invited_by/accepted_by; `ordering=["-created_at"]`. No cleanup of expired rows in code.

5. **`photos_slideshowconfig`** (`apps/photos/models.py:10-33`, `photos/0001_initial.py`)
   - Columns: `household_id` bigint PK/OneToOne FK CASCADE; `idle_after_seconds` integer ! default 300 (Check >=0); `photo_interval_seconds` integer ! default 15 (Check >=0); `night_start` time without tz ! default `21:00:00`; `night_end` time without tz ! default `06:00:00`.
   - Constraints/indexes: PK household_id (= unique). No extra indexes. `for_household` does `get_or_create`; `is_night` compares local time (equal start/end -> false).

6. **`photos_slideshowphoto`** (`models.py:35-53`, `photos/0001_initial.py`)
   - Columns: `id` bigserial PK; `household_id` bigint ! FK CASCADE; `uploaded_by_id` bigint? FK users ON DELETE SET NULL; `file_id` varchar(64) ! unique (vUpload UUID string or local hex); `width` integer ! Check >=0; `height` integer ! Check >=0; `size` integer ! Check >=0; `is_hidden` boolean ! default false; `created_at` timestamptz ! auto_now_add.
   - Constraints/indexes: PK; unique `file_id` (+ pattern index); implicit household/uploaded_by indexes; `ordering=["-created_at"]`.

7. **`devices_pairingrequest`** (`apps/devices/models.py:36-54`, migrations `devices/0001_initial.py`)
   - Columns: `id` bigserial PK; `device_code_hash` varchar(64) ! unique (sha256 hex of 32-byte URL-safe device code); `user_code` varchar(9) ! unique (`XXXX-XXXX`, 8 chars selected from `ABCDEFGHJKMNPQRTUVWXY346789`); `status` varchar(10) ! default `'pending'` (choices pending/approved/denied/claimed, no DB check); `pending_token` varchar(128) ! default `''` (raw device token between approval and claim! see `BUGS.md`); `device_id` bigint? FK -> devices_hubdevice ON DELETE CASCADE; `created_at` timestamptz !; `expires_at` timestamptz ! (now+10 min at creation).
   - Constraints/indexes: PK; unique `device_code_hash`, unique `user_code` (each plus varchar pattern index); implicit index `device_id`. No index/cleanup for expiry; admin excludes secrets.

8. **`devices_hubdevice`** (`models.py:57-74`, `devices/0001_initial.py`)
   - Columns: `id` bigserial PK; `household_id` bigint ! FK CASCADE; `name` varchar(60) !; `token_hash` varchar(64) ! unique (sha256 hex of raw cookie token `secrets.token_urlsafe(32)`); `approved_by_id` bigint? FK users_baseuser ON DELETE SET NULL; `approved_at` timestamptz ! auto_now_add; `last_seen_at` timestamptz?; `revoked_at` timestamptz?.
   - Constraints/indexes: PK; unique `token_hash` (+ pattern index); implicit household/approved_by indexes; `ordering=["-approved_at"]`. `is_active = revoked_at is None`.

9. **`boards_board`** (`apps/boards/models.py:38-54`, `boards/0001_initial.py`)
   - Columns: `id` bigserial PK; `household_id` bigint ! FK CASCADE; `title` varchar(40) ! default `'Board'`; `revision` integer ! default 0 Check >=0; `updated_at` timestamptz ! default now; `sort_order` smallint ! default 0 Check >=0.
   - Constraints/indexes: PK; implicit household index; `ordering=["sort_order","id"]`. **No unique constraint on household**, despite `for_household` using `.first()` and docs saying one shared board (race in `BUGS.md`).

10. **`boards_stroke`** (`models.py:146-176`, `boards/0001_initial.py`)
    - Columns: `id` bigserial PK; `board_id` bigint ! FK CASCADE; `client_id` uuid !; `points` jsonb ! (flat `[x0,y0,...]` ints in 1600×1000 space); `color` varchar(12) ! default `'ink'` (choices ink/teal/success/marigold/copper/danger; no DB check); `width` varchar(8) ! default `'pen'` (choices pen/marker; no DB check); `rev` integer ! Check >=0; `deleted_rev` integer? Check >=0; `deleted_at` timestamptz?; `clear_batch` uuid?; `created_at` timestamptz ! auto_now_add; `member_id` bigint? FK households_householdmember ON DELETE SET NULL; `device_id` bigint? FK devices_hubdevice ON DELETE SET NULL.
    - Constraints/indexes: PK; unique `one_stroke_per_client_id` (`board_id`,`client_id`); indexes `stroke_board_rev` (`board_id`,`rev`), `stroke_board_deleted_rev` (`board_id`,`deleted_rev`), implicit board/device/member indexes.

11. **`calendars_calendarsource`** (`apps/calendars/models.py:6-27`, `calendars/0001_initial.py`)
    - Columns: `id` bigserial PK; `household_id` bigint ! FK CASCADE; `name` varchar(60) !; `url` varchar(1000) ! (https, secret); `member_id` bigint? FK householdmember ON DELETE SET NULL; `created_at` timestamptz !.
    - Constraints/indexes: PK; implicit household/member indexes; `ordering=["name","id"]`. No uniqueness on url per household.

12. **`users_user`** (`apps/users/models.py:4-8`, `users/0001_initial.py`; AbstractUser)
    - Columns: `id` bigserial PK; `password` varchar(128) !; `last_login` timestamptz?; `is_superuser` boolean !; `username` varchar(150) ! unique; `first_name` varchar(150) !; `last_name` varchar(150) !; `email` varchar(254) !; `is_staff` boolean !; `is_active` boolean !; `date_joined` timestamptz !.
    - Constraints/indexes: PK; unique `username` (+ pattern index). M2M join tables below.

13. **`django_admin_log`** (Django contrib admin)
    - Columns: `id` integer PK; `action_time` timestamptz !; `object_id` text?; `object_repr` varchar(200) !; `action_flag` smallint ! Check >=0; `change_message` text !; `content_type_id` integer? FK django_content_type SET NULL?; `user_id` bigint ! FK users_user CASCADE. Indexes implicit/content_type/user. Data exists only if someone used Django admin (`seed_cpu` sets is_staff/is_superuser; admin edits create rows).

### 2. Auth / session / Django / allauth tables

14. **`auth_permission`**: `id` integer PK; `name` varchar(255) !; `content_type_id` integer ! FK django_content_type CASCADE; `codename` varchar(100) !; unique `(content_type_id, codename)`; implicit content_type index. Used by Django admin/groups/ModelBackend permissions; vHub app code doesn't check permissions; only admin/staff.

15. **`auth_group`**: `id` integer PK; `name` varchar(150) ! unique (+ pattern index).

16. **`auth_group_permissions`**: `id` bigint PK; `group_id` integer ! FK auth_group CASCADE; `permission_id` integer ! FK auth_permission CASCADE; unique `(group_id, permission_id)`; implicit indexes both.

17. **`users_user_groups`**: `id` bigint PK; `user_id` bigint ! FK users_user CASCADE; `group_id` integer ! FK auth_group CASCADE; unique `(user_id, group_id)`; implicit both indexes.

18. **`users_user_user_permissions`**: `id` bigint PK; `user_id` bigint ! FK users_user CASCADE; `permission_id` integer ! FK auth_permission CASCADE; unique `(user_id, permission_id)`; implicit both indexes.

19. **`django_content_type`**: `id` integer PK; `app_label` varchar(100) !; `model` varchar(100) !; unique `(app_label, model)`.

20. **`django_session`**: `session_key` varchar(40) PK; `session_data` text ! (base64 URL-safe encoded Django session JSON, signed/handled by session backend); `expire_date` timestamptz !; index on `expire_date` (expiry cleanup); pattern index on `session_key` (Django default `db_index=True` on PK yields a varchar_pattern_ops index in Postgres). Sessions store `_auth_user_id`, `_auth_user_backend`, `_auth_user_hash`, `pairing_device_code` (raw for pairing), `place_results`, messages, allauth auth records/state. **Must migrate if adults stay signed in across cutover**; see below.

21. **`account_emailaddress`** (allauth.account): `id` integer PK; `email` varchar(254) !; `verified` boolean !; `primary` boolean !; `user_id` bigint ! FK users_user CASCADE; unique `(user_id, email)`; partial unique `unique_primary_email` `(user_id, primary) WHERE primary`; implicit user/email indexes + email varchar pattern index. Rows may exist for users (`ACCOUNT_UNIQUE_EMAIL=False`, verification `none`); emails also live on `users_user.email`; adapter updates user email from OIDC claims.

22. **`account_emailconfirmation`** (allauth): `id` integer PK; `created` timestamptz !; `sent` timestamptz?; `key` varchar(64) ! unique (+ pattern index); `email_address_id` integer ! FK account_emailaddress CASCADE; implicit email_address index. Expected empty with `ACCOUNT_EMAIL_VERIFICATION="none"`.

23. **`socialaccount_socialapp`** (allauth): `id` integer PK; `provider` varchar(200) !; `name` varchar(40) !; `client_id` varchar(191) !; `secret` varchar(191) !; `key` varchar(191) !; `provider_id` varchar(200) !; `settings` jsonb !. In this deployment OIDC app is configured via settings (`SOCIALACCOUNT_PROVIDERS`, `config/settings.py:167-183`), not admin-created SocialApp rows; table expected empty but schema present.

24. **`socialaccount_socialaccount`** (allauth): `id` integer PK; `provider` varchar(200) !; `uid` varchar(255) ! (Pocket ID `sub`); `last_login` timestamptz !; `date_joined` timestamptz !; `extra_data` jsonb ! (userinfo/id_token claims); `user_id` bigint ! FK users_user CASCADE; unique `(provider, uid)`; implicit user index. **Must migrate** to preserve Pocket ID linkage (`sub`) for existing users.

25. **`socialaccount_socialtoken`** (allauth): `id` integer PK; `token` text !; `token_secret` text !; `expires_at` timestamptz?; `account_id` integer ! FK socialaccount_socialaccount CASCADE; `app_id` integer? FK socialaccount_socialapp CASCADE; unique `(app_id, account_id)`; implicit account/app indexes. `SOCIALACCOUNT_STORE_TOKENS=False` (`settings.py:161`) means expected empty; safe to drop if no rows (or keep schema if preserving allauth semantics).

26. **`django_migrations`**: `id` bigserial PK; `app` varchar(255) !; `name` varchar(255) !; `applied` timestamptz !; no unique constraint. Django bookkeeping only; drop/replace with Worker migration table.

Count check: 13 app tables above include `django_admin_log` as #13 while users_user is #12; total list numbered 1–26, all Postgres public tables. (Exact resolver-independent table count = 26.)

## What must move, what must survive, what may be dropped

### Must move (application correctness and continuity)

- **Households**: `households_household` fully: all IDs, slug, timezone, vtodo workspace/project JSON, weather fields, fahrenheit; `households_householdmember` all rows/IDs (user_id optional), colors, roles, vtodo assignee ids, sort_order, display_name; `households_householdlist` all rows (vjournal_list_id UUID converted to canonical text), overrides, order, hidden.
- **Invites**: open invites should survive the cutover if any may click links (`token`, expiry, email, member link, invited_by/accepted_by ids, emailed_at/accepted_at); expired/accepted history optional (can archive/drop accepted rows older than retention but keep references if displayed? Household page only shows open invites; `new_link` GET `?link=` can show accepted too but link only shown just after creation; safe to move all).
- **Devices**: all `devices_hubdevice` rows with exact `id`, `household_id`, `name`, `token_hash`, `approved_by_id`, `approved_at`, `last_seen_at`, `revoked_at`. **Critical**: `token_hash = sha256(raw cookie token)`, so copying hashes preserves the `vhub_device` cookie on the kitchen screen without re-pairing. Do **not** re-hash or reset tokens. Pairing requests in flight: at most 10 min; either migrate pending/approved rows (including sensitive `pending_token` handling; better drain pairing before cutover and migrate only pending; approved-but-unclaimed rows need pending_token or force screen restart) or accept that in-progress pairing attempts restart at cutover; no paired screen loses access.
- **Board**: all `boards_board` rows and `boards_stroke` rows (client_id UUID, points JSON numbers, color, width, rev, deleted_rev, deleted_at, clear_batch, member/device IDs, created_at) so visible drawings and Undo (7-day restore) history work across cutover. `updated_at` defaults now on create; keep timestamps.
- **Photos metadata**: `photos_slideshowconfig` all rows; `photos_slideshowphoto` all rows with exact `file_id` (vUpload UUID/local hex), width/height/size, hidden, uploaded_by, created_at. Bytes stay in vUpload storage (Spaces/R2 migration separately; see VUPLOAD.md); `/photos/<pk>.webp` URLs and immutable cache keys rely on row IDs + file_id ETag. ETags change only if file_id changes (must not).
- **Calendars**: `calendars_calendarsource` all rows, URLs (secret), name, member/color association.
- **Users + allauth linkage**: `users_user` all IDs, username, email, first/last, is_staff/is_superuser/is_active, date_joined, last_login, password hash (for local admin/password login if admin is kept; Pocket ID users generally unusable password but preserve hash anyway or state admin login dropped). `socialaccount_socialaccount` (provider=`pocketid`, uid=Pocket ID `sub`, user_id) must move so users matched by `sub` continue to be the same user; `account_emailaddress` rows if allauth login/email records needed; `emailconfirmation` usually empty. `accepted_by`/`invited_by`/`uploaded_by`/`approved_by` references rely on same user IDs.
- **Sessions (for signed-in phones/admins)**: `django_session` rows if existing login cookies must remain valid. To keep them valid the Worker must: use the same `SECRET_KEY` (signing key) and implement Django's signed session cookie format/signer exactly (cookie name `__Host-sessionid` in prod, `Secure`, `HttpOnly`, SameSite=Lax, 1-year max age), decode/encode `session_data` with Django's JSON serializer + base64 format, and preserve `session_key` and `expire_date`. Session `_auth_user_hash` is HMAC of user password field (`get_session_auth_hash`) with SECRET_KEY — needs same algorithm/user password. Allauth state/auth records stored in session must be parseable. If implementing exact Django sessions is too much, the kitchen screen still survives via device cookie, but signed-in phones will be logged out and must sign in again; `QUESTIONS.md` asks whether that is acceptable. Pairing `pairing_device_code` is in a separate session on the screen during pairing only; paired devices don't depend on session.
- **Referential ID continuity**: preserve BigInt primary keys; D1/SQLite integer PKs handle IDs up to 2^63-1. Do not let AUTOINCREMENT reassign IDs; import explicit IDs and advance sequences (`sqlite_sequence` for AUTOINCREMENT tables or track max+1).

### May be dropped (after confirming no admin/allauth feature uses them)

- `django_migrations`: Worker migration bookkeeping replaces it (or keep as metadata only).
- **Django admin** tables if `/admin/` is dropped: `django_admin_log`; `auth_group`, `auth_permission`, `auth_group_permissions`, `users_user_groups`, `users_user_user_permissions`, `django_content_type` can be dropped (keep `auth_*` only if permissions/groups are intentionally retained; app code never queries them). Admin log rows are audit only; export/archive if wanted.
- `socialaccount_socialtoken`: expected empty (`SOCIALACCOUNT_STORE_TOKENS=False`); drop if confirmed zero rows.
- `socialaccount_socialapp`: expected empty because provider app is in settings; drop if zero rows (if any admin-created SocialApp exists, migrate to Worker config/secrets).
- `account_emailconfirmation`: expected empty (`ACCOUNT_EMAIL_VERIFICATION=none`); drop if zero rows.
- `account_emailaddress`: if the Worker implements OIDC login itself and matches on `socialaccount_socialaccount`/users only, may be archived/dropped; if keeping allauth email semantics or templates, migrate it (it is small). Safer to migrate at least the current primary emails or fold into `users_user.email` (already populated by adapter; `_apply_profile` updates user.email).
- Expired/accepted `households_householdinvite` rows and old `devices_pairingrequest` rows (no longer needed; keep open/unexpired invites; keep pairing only if mid-cutover).
- In `boards_stroke`, soft-deleted strokes older than 7 days can be purged at import (same rule `PURGE_AFTER`); keep deleted strokes within 7 days for restore.
- Old `django_admin_log` rows; no need to migrate `django_session` rows that are expired.

### Device pairing tokens/sessions that must survive (details)

- **Cookie name**: `vhub_device` (`apps/devices/pairing.py:13`), raw value from
  `secrets.token_urlsafe(32)` (43 chars, URL-safe base64). Server stores only
  `sha256(raw).hexdigest()` in `devices_hubdevice.token_hash` (64 hex chars,
  unique). Lookup per request: `HubDevice` where `token_hash = sha256(cookie)` and
  `revoked_at IS NULL`; checks `last_seen_at`/updates if null or >=5 min old by
  `LAST_SEEN_RESOLUTION = 5 min` (`pairing.py:17,92-105`). Cookie set at
  `/pair/poll` approved response: `Max-Age=315360000` (10 years), `Path=/`
  (default), `HttpOnly`, `SameSite=Lax`, `Secure` only when `request.is_secure()`
  (prod behind TLS -> true), host-only (no Domain) on `hub.crowdersoup.com`. There
  is no signing of this cookie; the random token is the bearer secret. **Migration
  requirement**: copy `devices_hubdevice` rows verbatim (all fields; especially
  `token_hash`, `household_id`, `revoked_at`), use the same SHA-256 hex lookup and
  cookie name/attributes. Do not change `hash_secret` from
  `sha256(raw.encode()).hexdigest()` (`devices/models.py:22-23`). Then the existing
  kitchen cookie still authenticates after cutover. Preserve device IDs because
  `boards_stroke.device_id` references them and admin/display uses `approved_by`.
- **Re-pairing fallback**: if hashes were lost, a paired screen would get 302 to
  `/pair/` and need a new code entered by an admin; unacceptable for the brief
  cutover goal. Keep a backup/readback check post-import: for a test row, known raw
  token -> same hash lookup works.
- **Session cookie for adults**: name `__Host-sessionid` prod (`sessionid` DEBUG),
  signed value (Django's session key signer; `SESSION_COOKIE_AGE=31536000`;
  `HttpOnly`, `SameSite=Lax`, `Secure` prod). `django_session` rows must be
  imported and signing replicated to preserve phone logins; alternatively accept
  phone re-login while device cookie keeps the kitchen screen. CSRF cookie name
  `__Host-csrftoken` prod; existing CSRF cookies need not survive (tokens are
  per-session/random and pages re-render tokens).

## Proposed D1 schema

Design choices:
- D1 is SQLite: use `TEXT` ISO-8601 UTC timestamps (`YYYY-MM-DDTHH:MM:SS.SSSZ`),
  integers 0/1 for booleans with CHECKs, JSON stored as TEXT (D1 SQLite JSON
  functions available; no jsonb type/key reorder guarantee, so parse/re-serialize in
  Worker consistently). UUID values stored as canonical lowercase hyphenated TEXT
  (convert Postgres `uuid` and Django's SQLite 32-hex storage at import); if a
  compatibility layer expects Django's 32-char form for some field, choose one
  explicitly and keep API output hyphenated where vHub/vJournal already use strings.
- Keep `INTEGER PRIMARY KEY AUTOINCREMENT` for all BigAutoField/`id` tables and
  import explicit IDs; verify `sqlite_sequence` after import (or insert explicit
  max+1 tracking) so new rows don't collide with migrated bigint IDs. Do not use
  `RETURNING` assumptions without checking D1 support; Workers/D1 supports SQLite
  `RETURNING` (SQLite 3.35+). Time fields stored `HH:MM:SS`.
- Foreign keys/cascades declared below for documentation and enforcement where D1's
  SQLite foreign-key setting allows; verify D1 FK enforcement (SQLite `PRAGMA
  foreign_keys`) during implementation and mirror Django's on-delete semantics
  (`CASCADE`/`SET NULL`) in triggers or Worker code if D1 disables them. Triggers
  for `updated_at`/degenerate checks can replace Django `auto_now_add` and app
  logic; app-level defaults are simpler and match current explicit behavior.
- Proposed D1 migration file (application tables plus minimal auth/session tables):

```sql
-- Households
CREATE TABLE households_household (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  slug TEXT NOT NULL UNIQUE,
  timezone TEXT NOT NULL DEFAULT 'America/Denver',
  vtodo_workspace_id INTEGER CHECK (vtodo_workspace_id IS NULL OR vtodo_workspace_id >= 0),
  vtodo_chore_project_ids TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(vtodo_chore_project_ids)),
  created_at TEXT NOT NULL,
  fahrenheit INTEGER NOT NULL DEFAULT 1 CHECK (fahrenheit IN (0,1)),
  latitude REAL,
  longitude REAL,
  place_name TEXT NOT NULL DEFAULT ''
);

CREATE TABLE households_householdmember (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  user_id INTEGER REFERENCES users_user(id) ON DELETE SET NULL,
  display_name TEXT NOT NULL,
  color TEXT NOT NULL DEFAULT '#0F766E',
  role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('admin','member','kid')),
  vtodo_assignee_id INTEGER CHECK (vtodo_assignee_id IS NULL OR vtodo_assignee_id >= 0),
  sort_order INTEGER NOT NULL DEFAULT 0 CHECK (sort_order >= 0)
);
CREATE UNIQUE INDEX one_membership_per_user
  ON households_householdmember(household_id, user_id) WHERE user_id IS NOT NULL;
CREATE INDEX households_householdmember_household_idx ON households_householdmember(household_id);
CREATE INDEX households_householdmember_user_idx ON households_householdmember(user_id);

CREATE TABLE households_householdlist (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  vjournal_list_id TEXT NOT NULL,
  title_override TEXT NOT NULL DEFAULT '',
  sort_order INTEGER NOT NULL DEFAULT 0 CHECK (sort_order >= 0),
  is_hidden INTEGER NOT NULL DEFAULT 0 CHECK (is_hidden IN (0,1)),
  UNIQUE (household_id, vjournal_list_id)
);
CREATE INDEX households_householdlist_household_idx ON households_householdlist(household_id);

CREATE TABLE households_householdinvite (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  member_id INTEGER REFERENCES households_householdmember(id) ON DELETE CASCADE,
  display_name TEXT NOT NULL,
  email TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('admin','member','kid')),
  token TEXT NOT NULL UNIQUE,
  invited_by_id INTEGER REFERENCES users_user(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  emailed_at TEXT,
  accepted_at TEXT,
  accepted_by_id INTEGER REFERENCES users_user(id) ON DELETE SET NULL
);
CREATE INDEX households_householdinvite_household_idx ON households_householdinvite(household_id);
CREATE INDEX households_householdinvite_member_idx ON households_householdinvite(member_id);
CREATE INDEX households_householdinvite_email_idx ON households_householdinvite(email COLLATE NOCASE);

-- Photos (config + metadata; bytes in R2/vUpload)
CREATE TABLE photos_slideshowconfig (
  household_id INTEGER PRIMARY KEY REFERENCES households_household(id) ON DELETE CASCADE,
  idle_after_seconds INTEGER NOT NULL DEFAULT 300 CHECK (idle_after_seconds >= 0),
  photo_interval_seconds INTEGER NOT NULL DEFAULT 15 CHECK (photo_interval_seconds >= 0),
  night_start TEXT NOT NULL DEFAULT '21:00:00',
  night_end TEXT NOT NULL DEFAULT '06:00:00'
);

CREATE TABLE photos_slideshowphoto (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  uploaded_by_id INTEGER REFERENCES users_user(id) ON DELETE SET NULL,
  file_id TEXT NOT NULL UNIQUE,
  width INTEGER NOT NULL CHECK (width >= 0),
  height INTEGER NOT NULL CHECK (height >= 0),
  size INTEGER NOT NULL CHECK (size >= 0),
  is_hidden INTEGER NOT NULL DEFAULT 0 CHECK (is_hidden IN (0,1)),
  created_at TEXT NOT NULL
);
CREATE INDEX photos_slideshowphoto_household_idx ON photos_slideshowphoto(household_id);
CREATE INDEX photos_slideshowphoto_uploaded_by_idx ON photos_slideshowphoto(uploaded_by_id);

-- Devices and pairing
CREATE TABLE devices_hubdevice (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  approved_by_id INTEGER REFERENCES users_user(id) ON DELETE SET NULL,
  approved_at TEXT NOT NULL,
  last_seen_at TEXT,
  revoked_at TEXT
);
CREATE INDEX devices_hubdevice_household_idx ON devices_hubdevice(household_id);

CREATE TABLE devices_pairingrequest (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  device_code_hash TEXT NOT NULL UNIQUE,
  user_code TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','denied','claimed')),
  pending_token TEXT NOT NULL DEFAULT '',
  device_id INTEGER REFERENCES devices_hubdevice(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
CREATE INDEX devices_pairingrequest_device_idx ON devices_pairingrequest(device_id);
CREATE INDEX devices_pairingrequest_expires_idx ON devices_pairingrequest(expires_at);

-- Board
CREATE TABLE boards_board (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  title TEXT NOT NULL DEFAULT 'Board',
  revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
  updated_at TEXT NOT NULL,
  sort_order INTEGER NOT NULL DEFAULT 0 CHECK (sort_order >= 0)
);
-- One board per household is what code assumes; add unique to close race (or use
-- insert-or-ignore in DO). If multiple boards are planned, keep non-unique.
CREATE UNIQUE INDEX boards_board_household_unique ON boards_board(household_id);

CREATE TABLE boards_stroke (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  board_id INTEGER NOT NULL REFERENCES boards_board(id) ON DELETE CASCADE,
  client_id TEXT NOT NULL,
  points TEXT NOT NULL CHECK (json_valid(points)),
  color TEXT NOT NULL DEFAULT 'ink' CHECK (color IN ('ink','teal','success','marigold','copper','danger')),
  width TEXT NOT NULL DEFAULT 'pen' CHECK (width IN ('pen','marker')),
  rev INTEGER NOT NULL CHECK (rev >= 0),
  deleted_rev INTEGER CHECK (deleted_rev IS NULL OR deleted_rev >= 0),
  deleted_at TEXT,
  clear_batch TEXT,
  created_at TEXT NOT NULL,
  member_id INTEGER REFERENCES households_householdmember(id) ON DELETE SET NULL,
  device_id INTEGER REFERENCES devices_hubdevice(id) ON DELETE SET NULL,
  UNIQUE (board_id, client_id)
);
CREATE INDEX stroke_board_rev ON boards_stroke(board_id, rev);
CREATE INDEX stroke_board_deleted_rev ON boards_stroke(board_id, deleted_rev);
CREATE INDEX boards_stroke_member_idx ON boards_stroke(member_id);
CREATE INDEX boards_stroke_device_idx ON boards_stroke(device_id);

-- Calendars (URLs are secrets; encrypt/restrict access considerations below)
CREATE TABLE calendars_calendarsource (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  household_id INTEGER NOT NULL REFERENCES households_household(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  url TEXT NOT NULL,
  member_id INTEGER REFERENCES households_householdmember(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX calendars_calendarsource_household_idx ON calendars_calendarsource(household_id);
CREATE INDEX calendars_calendarsource_member_idx ON calendars_calendarsource(member_id);

-- Auth/user/allauth minimal tables (if preserving allauth/OIDC semantics)
CREATE TABLE users_user (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  password TEXT NOT NULL,
  last_login TEXT,
  is_superuser INTEGER NOT NULL DEFAULT 0 CHECK (is_superuser IN (0,1)),
  username TEXT NOT NULL UNIQUE,
  first_name TEXT NOT NULL DEFAULT '',
  last_name TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '',
  is_staff INTEGER NOT NULL DEFAULT 0 CHECK (is_staff IN (0,1)),
  is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
  date_joined TEXT NOT NULL
);
CREATE INDEX users_user_username_idx ON users_user(username);

-- Keep session rows (exact binary/text compatibility) if existing logins must survive.
CREATE TABLE django_session (
  session_key TEXT PRIMARY KEY,
  session_data TEXT NOT NULL,
  expire_date TEXT NOT NULL
);
CREATE INDEX django_session_expire_date_idx ON django_session(expire_date);

CREATE TABLE socialaccount_socialaccount (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  provider TEXT NOT NULL,
  uid TEXT NOT NULL,
  last_login TEXT NOT NULL,
  date_joined TEXT NOT NULL,
  extra_data TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(extra_data)),
  user_id INTEGER NOT NULL REFERENCES users_user(id) ON DELETE CASCADE,
  UNIQUE (provider, uid)
);
CREATE INDEX socialaccount_socialaccount_user_idx ON socialaccount_socialaccount(user_id);

CREATE TABLE account_emailaddress (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT NOT NULL,
  verified INTEGER NOT NULL DEFAULT 0 CHECK (verified IN (0,1)),
  "primary" INTEGER NOT NULL DEFAULT 0 CHECK ("primary" IN (0,1)),
  user_id INTEGER NOT NULL REFERENCES users_user(id) ON DELETE CASCADE,
  UNIQUE (user_id, email)
);
CREATE UNIQUE INDEX unique_primary_email
  ON account_emailaddress(user_id, "primary") WHERE "primary" = 1;
CREATE INDEX account_emailaddress_email_idx ON account_emailaddress(email);
```

Optional tables if admin/allauth features are retained:
`auth_permission`, `auth_group`, `auth_group_permissions`,
`users_user_groups`, `users_user_user_permissions`, `django_content_type`
(same columns/unique constraints, booleans -> integer, JSON -> text);
`django_admin_log`; `account_emailconfirmation`; `socialaccount_socialapp`
(settings JSON text); `socialaccount_socialtoken`. If they are dropped, update
`INSTALLED_APPS` equivalents: do not ship Django admin routes (Appendix A 46–140)
or allauth templates/routes that reference them; implement only the OIDC/login
routes listed in CONTRACT.md. If keeping Django-compatible session cookies, either
keep `django_session` (as above) and port `SessionStore`/signer/JSON serializer, or
plan a cutover where phones sign in again (device cookie unaffected).

D1 gotchas to handle in migration/implementation:
- **Booleans**: Postgres `boolean` -> SQLite integer 0/1; APIs/templates must
  output/interpret 0/1 consistently (`true`/`false` JSON where the Worker
  serializes).
- **Case-insensitive matching**: Postgres `email__iexact` (`create_invite`,
  `accept_by_email`) and `user__email__iexact` cannot rely on SQLite `=` (ASCII-only
  case-insensitive); either store normalized lowercase email columns or query with
  `COLLATE NOCASE` and fold consistently (Unicode casefold differs; current
  behavior Postgres `ILIKE`/`iexact` uses locale/ICU/DB collation). `normalize` for
  list text is Python `.casefold()` and is outside SQL.
- **Time zones**: timestamps are UTC; time-zone math (household `timezone`,
  `today_for`, `completed_at.astimezone(tz).date()`, all calendar TZID/local day
  boundaries, slide config `night_start/end` local time, daylight spans) must use
  an IANA TZ library in Worker, not `new Date()` local/SQL `now()`. D1 `CURRENT_TIMESTAMP`
  is UTC text without `T`/Z and second precision; use explicit ISO-8601 UTC with
  milliseconds or consistent format expected by comparison/sorting (`strftime`
  or Worker).
- **Unique with NULL**: `one_membership_per_user` and `unique_primary_email` are
  partial unique indexes (SQLite supports `WHERE`), not plain uniques. `HouseholdInvite.token`, `HubDevice.token_hash`, `SlideshowPhoto.file_id`, `Board.client_id` constraints are unique non-null; `client_id` uniqueness is `(board_id, client_id)`. `socialaccount_socialtoken` unique `(app_id, account_id)` allows multiple NULL app_id in Postgres/SQLite (match semantics if retained).
- **JSON**: `jsonb` in Postgres does not preserve object key order/duplicate keys;
  Worker JSON.parse/stringify should preserve semantics for fields the app reads.
  D1 SQLite has a 2 MB default max row/storage? Keep stroke size bounded (`MAX_POINTS=2000` per stroke ~<=40k chars JSON); board changes with up to 3000 strokes can exceed a single response/query result budget — paginate/stream or return delta as now (still potentially large; evaluate D1 result limits).
- **Sequences/IDs**: explicit bigint IDs; keep `INTEGER` range (SQLite signed 64-bit).
  `HouseholdInvite`/`PairingRequest` etc default IDs are auto; preserve.

## Data import/verification plan (for the port)

1. Export all 26 tables from a read-only production snapshot (never live prod per
   RULES; do this at cutover by owner) in a format preserving IDs and timestamps;
   exclude secret files (`config` rules).
2. Import in FK order or with deferred/disabled FK check within D1 batch:
   households -> users (if referenced before members? users first) -> members ->
   lists -> invites -> devices -> pairings (optional) -> photos config/photos ->
   calendars -> boards -> strokes -> auth/allauth/session tables.
3. Normalize: UUIDs lowercase canonical text; booleans 0/1; timestamps UTC ISO
   strings; JSON parse/verify; `night_start/end` to `HH:MM:SS`.
4. Post-import checks: row counts per table, max IDs, sequence/autoincrement
   next IDs > max, FK orphan check, `devices_hubdevice` sha256 lookup test with a
   known test raw token, `/photos/<id>.webp` ETag/file_id matches, board
   revision/visible stroke counts match, open invite tokens/expiry match, user IDs
   in members/invites/photos/boards match.
5. Cutover preserves DNS/TLS and cookies; keep old service read-only until smoke
   tests pass; never reset `SECRET_KEY` if sessions survive.
