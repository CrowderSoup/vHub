# Allowed differences from Django (from `worker/dev/check_contract.py`)

`dev/check_contract.py` starts Django (uvicorn ASGI) and the Worker with the same made-up
household, users (admin/member/outsider), invite, board and device. It requests all 140
addresses in `CONTRACT.md` Appendix A (139 unique; `/accounts/login/` appears twice) as
signed-out, outsider, member, admin and paired screen, comparing status, client headers,
set-cookie attributes, redirects and normalized HTML/JSON/bytes. Any difference not listed
here fails the check. The run's full path list is printed by the check; categories:

| Path(s) | Difference | Why allowed |
|---|---|---|
| all 95 `/admin/...` addresses | Worker 404; Django renders admin/login/password pages | `RULES.md` "Also decided": Django admin pages go; daily work is `port/ADMIN.md` commands |
| `/login/`, `/accounts/oidc/pocketid/login/`, signed-out `/invite/<token>/`, outsider `/hub/**` no-household page | Button/copy says Antigen or differs from Pocket ID/allauth form | `RULES.md` "People and signing in, decided 2026-12-26": Pocket ID/Google buttons go, Antigen is the sign-in; sign-in target wording changes |
| `/accounts/oidc/pocketid/login/callback/` error (stale/missing state) | Worker uses sealed trip cookie and 401 error page instead of allauth session/template details | `RULES.md` Antigen sign-in replaces Pocket ID/allauth session handling; callback still answers at both addresses |
| `/pair/` | Pairing request remembered in sealed `vhub_pair` cookie instead of Django session; QR vector markup from `qrcode.mjs` vs segno | `port/QUESTIONS.md` #2 (sessions do not move) and `port/BUGS.md` #3 (never store raw pending token; sealed cookie holds the device code). Both QR images decode to the identical activate URL (verified by `check_screens.py`). |
| `/invite/<token>/` as admin | Worker stores flash in its session/DB; Django set a separate `messages` cookie | `RULES.md` / "Website sessions don't move" (latest owner instruction): Worker sessions and flash storage replace Django sessions |
| `/photos/` as admin/member | Helper text says 20 MB instead of 30 MB | `port/QUESTIONS.md` #4: Images binding accepts 20 MB input; Worker displays its actual 20 MB limit |

Environment note: the check runs Django under uvicorn (the production ASGI entrypoint) so
`/healthz` has no middleware headers and `/hub/events` streams; Django's DEBUG technical
404/405 pages are not compared byte-for-byte (status and headers are).
