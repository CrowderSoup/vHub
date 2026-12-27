# Questions for the owner

Decisions needed before/during the port; each says the current behavior and why
it is ambiguous.

1. **Drop Django admin and unused allauth routes?** `/admin/` currently exposes
   full Django admin (95 of the 140 resolver patterns) with model CRUD for
   Household, Users, Photos, Devices, Calendars, Boards, plus allauth account/
   socialaccount admin. `README.md:80` uses `/admin/login/` locally, and
   `seed_cpu --admin` gives a superuser staff flag; Pocket ID users don't need
   it. Can the port drop `/admin/...` (and auth_group/permission/admin_log/
   socialapp/socialtoken/emailconfirmation tables) and return 404/redirect, or
   must staff admin URLs keep working? If retained, which models/actions are
   actually used? (Also decide whether `/accounts/logout/`, `/accounts/3rdparty/`
   connections/signup pages, and legacy `/accounts/social/...` 301s need porting;
   they are present in the resolver but not linked by vHub's templates.)
2. **Must existing signed-in phone sessions survive cutover?** The kitchen screen
   survives via the raw `vhub_device` cookie + migrated `devices_hubdevice.token_hash`
   (we can guarantee this). Adult web sessions require porting Django's signed
   `__Host-sessionid` cookie, session serializer and `django_session` rows (and
   keeping the exact `SECRET_KEY` and `_auth_user_hash`). Is a one-time re-login
   for phones acceptable, or must `django_session` rows remain valid? This also
   decides whether `account_emailaddress`/password hashes must map into the Worker.
3. **vUpload architecture**: shared Worker (recommended in `VUPLOAD.md`) vs each
   app using its own private R2 bucket directly? If shared Worker, is porting the
   Go service in scope for this project, and should it store files in R2 with a
   Worker-mediated upload/download API or presigned R2 URLs? Does the 30-day
   noncurrent-version retention (Spaces) have to be matched with R2 versioning,
   given vHub promises not to keep originals? Existing bytes in Spaces must be
   migrated (same file ids/keys) for old photos/attachments to remain downloadable.
4. **Photo conversion equivalence**: if Cloudflare Images binding is used, is
   visual equivalence enough, or must output match Pillow's exact WebP encoder/
   quality/size behavior? Also verify/accept Cloudflare Images HEIC support and
   metadata stripping; if it can't decode HEIC, may we keep a small converter
   service/container (or drop HEIC, which changes phone upload behavior)? Songs:
   the 30 MiB per photo and 40-file limits are currently part of the upload form
   message; keep them?
5. **Hidden photos access**: `/photos/<id>.webp` serves hidden photos by id to any
   household adult or paired screen (only slideshow/manage visibility changes).
   Is “hide” meant only to remove from the slideshow, or should hidden photos be
   404/403 from the image endpoint too? Same question for old photos in vUpload
   after deletion (Spaces noncurrent versions kept 30 days; R2 option changes this).
6. **Multi-household membership**: invites accept a user into every household whose
   invite email matches (`accept_by_email`), and `HouseholdMember` allows multiple
   households per user, but `membership_for()` always selects the first
   (`order_by("household_id")`) and there is no switcher. Should vHub remain
   single-household-per-user (reject a second invite / don't join on email), or
   add active-household switching? What should `/invite/<token>/` do if the
   signed-in user already belongs to another household?
7. **Calendar feed URL safety / SSRF**: admins can set any `https://`/`webcal://`
   URL and vHub Worker will fetch it (current Django too), including private/
   internal hostnames. Should the Worker block private IPs/metadata hosts or keep
   admin-trusted arbitrary URLs? Also confirm whether dropping old `icalendar`/
   `recurring-ical-events` behavior for unsupported TZID/DTSTART forms is okay if
   parity corpus passes.
8. **Email transport and retries**: production currently uses Resend SMTP with
   synchronous send and a copy-link fallback on failure; no retries. Plan is
   Resend HTTP API from the Worker with same from/subject/body, `emailed_at` only
   on success, no retry. Is that acceptable, and is there a preferred API key
   binding name/domain? Should invite links be redacted from logs entirely (current
   console backend in dev prints them)?
9. **Retention/cleanup**: should the port add scheduled cleanup for expired pairing
   requests and old invites (current DB grows forever), and what retention for
   accepted invite history and old `django_session` rows? Confirm 7-day board
   restore must stay exact.
10. **Adapter `is_safe_url` strictness**: `apps/accounts/adapters.py:13-14` overrides
    allauth's adapter with `url_has_allowed_host_and_scheme(url, allowed_hosts=None)`,
    which accepts relative URLs but rejects absolute same-host `next` URLs (we
    verified it rejects both evil and `https://hub.crowdersoup.com/x`). It is not an
    open redirect, but `/login/?next=https://hub.crowdersoup.com/...` is accepted by
    `login` then ignored by allauth’s next validation. Should the port use allauth's
    default host-aware check (accept same-host absolute URLs) or preserve relative-
    only behavior? Not a safety bug; needs behavior decision.
