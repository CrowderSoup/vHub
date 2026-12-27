# Screenshot comparison (S11 D)

`cd worker && ../.venv/bin/python dev/check_screens.py` starts the fake OIDC provider, seeds the
same made-up household/users/invite/board/device/pairing request into Worker D1 and Django SQLite,
and captures 18 pages at phone (390x844), laptop (1366x768) and kitchen screen (1920x1080) in both
versions with the same fixed instant/timezone and fixed pairing code. The server port is reused
for Django after the Worker stops, so origins (and therefore the QR URL) are identical. Images are
written to `/tmp/opencode/vhub-shots/{old,new}/<size>/<page>.png`; pixels are compared exactly
with Pillow.

Pages captured: login, login with next, hub home (admin and paired), hub week, personal day,
everyone day, list, board, idle, photos, household, household settings, invite, invite gone, pair,
activate, no-household outsider.

## Pixel differences and reasons

| Page | Difference | Reason / fix |
|---|---|---|
| login, login-next, invite | antialiased text area only (≈1.5k pixels at each size) | `RULES.md`: button says Antigen instead of Pocket ID. All layout, colors and CSS pixels are identical. |
| no-household | text area only (≈570 pixels) | `RULES.md`: copy says Antigen instead of Pocket ID. |
| photos | text area only (883–2107 pixels) | `port/QUESTIONS.md` #4: Worker shows 20 MB instead of Django's 30 MB (Images binding cap). |
| pair | QR square only (28k–52k pixels) | Django uses segno, Worker uses `qrcode.mjs`; the QR encodes the identical `http://127.0.0.1:8870/activate/?code=ABCD-EFGH` URL and decodes identically with `zbarimg` in both versions at all three sizes. Page layout is otherwise identical. |

All other pages are pixel-identical in both versions at all three sizes. No unexplained
difference remains.
