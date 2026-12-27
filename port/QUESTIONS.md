# Questions for the owner

Only decisions the code cannot make. Current behavior is in `CONTRACT.md`,
`DATA.md` and `HARD-PARTS.md`; choices are below.

1. **Drop Django admin and unused allauth routes/tables?** `/admin/...` is 95 of
   the 140 resolver routes (staff model CRUD; `README.md:80` uses `/admin/login/`
   locally, `seed_cpu --admin` grants superuser). Allauth adds connected-apps,
   signup, inactive, cancelled/error pages and legacy redirects that vHub's own
   templates never link (only `/login/`, `/logout/`, OIDC login/callback and
   `/accounts/logout/` are used). Can the port return 404/redirect for `/admin/`
   and the unused allauth routes and drop `django_admin_log`, `auth_group`,
   `auth_permission`, join tables, `socialaccount_socialapp`,
   `socialaccount_socialtoken`, `account_emailconfirmation`? If admin must stay,
   which models/actions are actually used?

2. **Must existing signed-in phone sessions survive cutover?** Paired screens
   survive via the `vhub_device` cookie + migrated `devices_hubdevice.token_hash`
   (no re-pairing). Adult web sessions need Django-compatible signed
   `__Host-sessionid` cookies, session JSON/base64 encoding and migrated
   `django_session` rows (same `SECRET_KEY`, `_auth_user_hash`). Is one-time
   phone re-login acceptable (only device tokens/sessions must survive), or must
   migrated sessions keep working without re-auth?

3. **vUpload architecture** (`VUPLOAD.md`): shared vUpload Worker reached by a
   service binding (recommended; preserves one implementation of type/magic/
   OOXML/ODF checks, quota locking, sweeper and API) vs each app using its own
   private R2 bucket directly (duplicates those protections)? Also confirm porting
   vUpload is in scope, whether R2 lifecycle/versioning should match the 30-day
   noncurrent-version retention, and who owns moving existing Spaces objects
   (same file ids/keys) to R2.

4. **Photos with Cloudflare Images**: docs say HEIC is supported, 100 MP area,
   and the Images binding accepts at most **20 MB** input
   ([limits](https://developers.cloudflare.com/images/get-started/limits/),
   [binding](https://developers.cloudflare.com/images/optimization/binding/)),
   while vHub accepts **30 MiB** (`PHOTO_MAX_UPLOAD_BYTES`, 64 MP own cap via
   Pillow). Which cap should vHub keep/change — lower to 20 MB, convert/downsize
   oversized files client-side before upload, or keep 30 MiB with a fallback
   converter for 20–30 MB inputs? Also the [binding `.output()`](https://developers.cloudflare.com/images/optimization/binding/#outputoptions)
   does not expose the `metadata` parameter; the
   [Features `metadata`](https://developers.cloudflare.com/images/optimization/features/#metadata)
   default (`copyright`) preserves C2PA/EXIF copyright while `none` removes
   everything, so is a `cf.image`/URL transform with `metadata=none` (or verified
   binding output with no EXIF) required, or is leftover copyright metadata
   acceptable? (Visual equivalence is sufficient; byte equality is not needed.)

5. **Hidden photos access**: `/photos/<id>.webp` currently serves a hidden photo to
   any household adult/paired screen who knows the id; `is_hidden` only removes it
   from the idle slideshow and marks it in manage. Should hiding also make the
   image URL 404/403, or is slideshow-only hiding intended?

6. **Multi-household membership**: invites accept a user into every household
   whose invite email matches (`accept_by_email`), and `HouseholdMember` permits
   multiple households per user, but `membership_for()` always selects the first
   household and there is no switcher. Should vHub stay one-household-per-user
   (and what should a second invite do), or add active-household switching?

7. **Calendar feed URL safety**: an admin can add any `https://`/`webcal://` URL
   and the Worker will fetch it (including private/internal hostnames). Should the
   port block private/link-local/metadata addresses and redirects, or continue
   allowing any admin-entered URL?

8. **Email transport**: current production sends invites via Resend SMTP
   synchronously, no retry, and falls back to showing the copyable link on failure.
   Is Resend HTTP API from the Worker with same from/subject/body, `emailed_at`
   only on success, no retry and copy-link fallback acceptable? Which secret
   binding name should hold the API key, and must invite links/tokens be kept out
   of all logs (including dev)?

9. **Cleanup/retention**: the Django app never deletes expired `PairingRequest`
   rows, expired/accepted invites, old `django_session` rows, or rejected/expired
   evidence. Should the port add scheduled cleanup (cron/DO alarm), and what
   retention for accepted invite history and sessions? (Board 7-day restore is a
   documented requirement, not a question.)

10. **`next` URL handling**: `apps/accounts/adapters.py:13-14` uses
    `url_has_allowed_host_and_scheme(url, allowed_hosts=None)`, which accepts
    relative URLs and rejects absolute same-host `next` (verified: `/hub/` true,
    `https://hub.crowdersoup.com/x` false, evil hosts false). Should the port keep
    relative-only `next`, or use allauth's host-aware default that accepts
    same-host absolute URLs?
