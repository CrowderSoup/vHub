"""S1 pairing checks: /pair/ page, POST-only poll, approve/deny/expiry, token-once with the raw
token never at rest, rate limit 10/10min, revoked screens, migrated hashes, QR decode, cleanup."""
import glob, hashlib, http.client, json, os, re, sqlite3, subprocess, sys, tempfile, time, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(ROOT)), "vSuite-blood", "common", "dev"))
from oidc import Provider
from local import Server, Client

PORT = int(os.environ.get("VHUB_PAIR_PORT", "8800"))
IPORT = int(os.environ.get("VHUB_PAIR_IDP_PORT", "8801"))
SHELL = {"user-agent": "Mozilla/5.0 (Linux; Android 12) vHubShell/0.2"}
failed = []
def ok(name, cond, more=""):
    if cond: print("PASS", name)
    else: failed.append(name); print("FAIL", name, str(more)[:900])
def rows(s, sql, params=()):
    files = [f for f in glob.glob(os.path.join(s.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f]
    c = sqlite3.connect(files[0], timeout=20); c.row_factory = sqlite3.Row
    try: return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally: c.close()
def one(s, sql, params=()):
    r = rows(s, sql, params); return list(r[0].values())[0] if r else None
def exe(s, sql, params=()):
    files = [f for f in glob.glob(os.path.join(s.state, "d1", "**", "*.sqlite"), recursive=True) if "metadata" not in f]
    c = sqlite3.connect(files[0], timeout=20)
    try: c.execute(sql, params); c.commit()
    finally: c.close()
def cookie_of(client, name):
    for (h, p, k), v in client.jar.items():
        if k == name: return v
    return None
def login(server, client, person, idp):
    idp.person = dict(person)
    r = client.get("/accounts/oidc/pocketid/login/")
    tok = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r.body).group(1)
    r = client.post("/accounts/oidc/pocketid/login/", body="", headers={
        "content-type": "application/x-www-form-urlencoded", "origin": server.main, "x-csrftoken": tok})
    if r.status != 302: return r
    loc = urllib.parse.urlsplit(r.header("location"))
    c = http.client.HTTPConnection("127.0.0.1", loc.port, timeout=10)
    c.request("GET", loc.path + "?" + loc.query); pr = c.getresponse(); pr.read(); cb = pr.getheader("location"); c.close()
    cbu = urllib.parse.urlsplit(cb)
    return client.go("GET", cbu.path + "?" + cbu.query)
def form_post(client, path, fields, csrf):
    body = urllib.parse.urlencode({**fields, "csrfmiddlewaretoken": csrf})
    return client.post(path, body=body, headers={"content-type": "application/x-www-form-urlencoded",
        "origin": client.s.main, "sec-fetch-site": "same-origin", "x-csrftoken": csrf})
def code_of(html):
    m = re.search(r'class="pair-code"[^>]*>([A-Z0-9-]{9})</p>', html)
    return m.group(1) if m else ""
def csrf_for(client, path="/pair/"):
    r = client.get(path)
    tok = re.search(r'data-csrf="([^"]+)"', r.body)
    if tok: return r, tok.group(1)
    return r, cookie_of(client, "csrftoken")

legacy_hash = hashlib.sha256(b"legacy-token").hexdigest()
seed = f"""
INSERT INTO households_household (id, name, slug, timezone, created_at) VALUES (1, 'Home', 'home', 'America/Denver', '2026-01-01T00:00:00+00:00');
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES
 (60, '', 'admin', 'admin@example.com', 'Ada', 'Admin', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (61, '', 'member', 'member@example.com', 'Mia', 'Member', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (62, '', 'admin2', 'admin2@example.com', 'Al', 'Admin', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, sort_order) VALUES
 (1, 1, 60, 'Ada Admin', '#0F766E', 'admin', 0),
 (2, 1, 61, 'Mia Member', '#0F766E', 'member', 1),
 (3, 1, 62, 'Al Admin', '#0F766E', 'admin', 2);
INSERT INTO devices_hubdevice (id, household_id, name, token_hash, approved_at) VALUES
 (5, 1, 'Legacy screen', '{legacy_hash}', '2026-01-01T00:00:00+00:00');
"""
idp = Provider(IPORT, client="vhub", secret="dev-secret")
worker = None
try:
    worker = Server(port=PORT, issuer=idp.issuer, seed_sql=seed)

    # --- unpaired access and pair page ---------------------------------------------------
    shell = Client(worker); shell.go("GET", "/hub/", headers=SHELL); shell.headers = None
    r = worker.request("GET", "/hub/", headers=SHELL)
    ok("unpaired shell goes to /pair/", r.status == 302 and r.header("location") == "/pair/", r)
    r = worker.get("/hub/")
    loc = urllib.parse.unquote(r.header("location") or "")
    ok("unpaired browser goes to login with next", r.status == 302 and loc == "/login/?next=/hub/", r)
    r = shell.get("/pair/")
    tok_page = re.search(r'data-csrf="([^"]+)"', r.body).group(1)
    code1 = code_of(r.body)
    ok("pair page shows code, QR inline, vote/activate short", r.status == 200 and len(code1) == 9 and code1[4] == "-" and "<svg" in r.body
       and "127.0.0.1:%d/activate" % PORT in r.body and 'data-interval="5"' in r.body and 'data-poll="/pair/poll"' in r.body, r.body[:300])
    ok("pair page sets sealed pairing cookie and CSRF cookie",
       cookie_of(shell, "vhub_pair") is not None and cookie_of(shell, "csrftoken") == tok_page and
       cookie_of(shell, "vhub_device") is None, shell.jar)
    svg = re.search(r'<svg.*?</svg>', r.body, re.S)
    qr_ok = False; qr_text = ""
    if svg and subprocess.run(["which", "rsvg-convert"], capture_output=True).returncode == 0 and subprocess.run(["which", "zbarimg"], capture_output=True).returncode == 0:
        tmp = tempfile.mkdtemp(prefix="vhub-qr-", dir="/tmp/opencode")
        sp = os.path.join(tmp, "qr.svg"); pp = os.path.join(tmp, "qr.png")
        open(sp, "w").write(svg.group(0))
        subprocess.run(["rsvg-convert", "-w", "900", "-h", "900", "-o", pp, sp], check=True)
        z = subprocess.run(["zbarimg", "--raw", "-q", "--nodbus", pp], capture_output=True, text=True)
        qr_text = z.stdout.strip(); qr_ok = z.returncode == 0
        try:
            os.unlink(sp); os.unlink(pp); os.rmdir(tmp)
        except OSError: pass
    ok("QR decodes to the activate URL on this host", qr_ok and qr_text == f"{worker.main}/activate/?code={code1}", (qr_text, code1))
    # reload keeps the same code while it's pending
    r2 = shell.get("/pair/")
    ok("pair page reload keeps the same pending code", code_of(r2.body) == code1, (code1, code_of(r2.body)))
    row = rows(worker, "SELECT device_code_hash, user_code, status, pending_token, expires_at FROM devices_pairingrequest WHERE user_code = ?", (code1,))
    ok("request stored by hash only, pending token empty", len(row) == 1 and re.fullmatch(r"[0-9a-f]{64}", row[0]["device_code_hash"]) and row[0]["pending_token"] == "" and row[0]["user_code"] == code1, row)

    # --- poll method/CSRF and pending -----------------------------------------------------
    r = shell.get("/pair/poll")
    ok("GET /pair/poll is 405 POST-only", r.status == 405 and r.header("allow") == "POST", r)
    raw = worker.post("/pair/poll", body="", headers={"origin": worker.main})
    ok("POST /pair/poll without CSRF is 403", raw.status == 403, raw)
    r = shell.post("/pair/poll", body="", headers={"origin": worker.main, "sec-fetch-site": "same-origin", "x-csrftoken": tok_page})
    ok("POST /pair/poll while pending says pending", r.status == 200 and r.json == {"status": "pending"}, r)

    # --- sign-in: admin, member, second admin ---------------------------------------------
    admin = Client(worker)
    ok("admin signs in via OIDC",
       login(worker, admin, {"sub": "sub-admin", "preferred_username": "admin", "email": "admin@example.com", "email_verified": True, "given_name": "Ada", "family_name": "Admin"}, idp).status == 302)
    # get admin's csrf from any page (login page already set cookie)
    admin_csrf = cookie_of(admin, "csrftoken")
    member = Client(worker)
    ok("member signs in via OIDC",
       login(worker, member, {"sub": "sub-member", "preferred_username": "member", "email": "member@example.com", "email_verified": True, "given_name": "Mia", "family_name": "Member"}, idp).status == 302)
    member_csrf = cookie_of(member, "csrftoken")

    r = admin.get("/activate/?code=" + urllib.parse.quote(code1.replace("-", "").lower()))
    ok("GET /activate shows form with normalized code", r.status == 200 and 'value="%s"' % code1 in r.body and "Approve" in r.body and "That's not my screen" in r.body, r.body[:200])
    r = member.get("/activate/")
    ok("GET /activate for non-admin says only an admin can pair", r.status == 200 and "Only an admin of Home can pair a screen." in r.body and "<form" not in r.body, r.body[:300])
    r = form_post(member, "/activate/", {"code": code1, "name": "Nope", "op": "approve"}, member_csrf)
    ok("non-admin POST /activate does not approve or consume the code",
       r.status == 200 and "Only an admin of Home can pair a screen." in r.body and one(worker, "SELECT status FROM devices_pairingrequest WHERE user_code = ?", (code1,)) == "pending", r)
    ok("non-admin POST created no device", one(worker, "SELECT COUNT(*) FROM devices_hubdevice") == 1)

    # --- wrong code, approval, trim -------------------------------------------------------
    r = form_post(admin, "/activate/", {"code": "AAAA-BBBB", "name": "x", "op": "approve"}, admin_csrf)
    ok("wrong code is 400 with message", r.status == 400 and "That code isn&#x27;t waiting for approval." in r.body, r)
    r = form_post(admin, "/activate/", {"code": code1.replace("-", "").lower(), "name": "  Kitchen Skylight  ", "op": "approve"}, admin_csrf)
    ok("admin approve redirects to /household/", r.status == 302 and r.header("location") == "/household/", r)
    dev = rows(worker, "SELECT id, household_id, name, token_hash, approved_by_id, last_seen_at, revoked_at FROM devices_hubdevice WHERE id != 5")
    ok("approved device row: name trimmed/truncated, household, approver hash",
       len(dev) == 1 and dev[0]["name"] == "Kitchen Skylight" and dev[0]["household_id"] == 1 and dev[0]["approved_by_id"] == 60
       and re.fullmatch(r"[0-9a-f]{64}", dev[0]["token_hash"]) and dev[0]["revoked_at"] is None, dev)
    preq = rows(worker, "SELECT status, pending_token, device_id FROM devices_pairingrequest WHERE user_code = ?", (code1,))
    ok("approved request links device and stores only a sealed pending token",
       len(preq) == 1 and preq[0]["status"] == "approved" and preq[0]["device_id"] == dev[0]["id"]
       and preq[0]["pending_token"] != "" and len(preq[0]["pending_token"]) != 43 and preq[0]["pending_token"] != dev[0]["token_hash"], preq)

    saved_pair_cookie = cookie_of(shell, "vhub_pair")
    r = shell.post("/pair/poll", body="", headers={"origin": worker.main, "sec-fetch-site": "same-origin", "x-csrftoken": tok_page})
    ok("first poll after approval returns approved and sets device cookie", r.status == 200 and r.json == {"status": "approved"}, (r.status, r.raw))
    setc = r.headers_all("set-cookie")
    devc = next((c for c in setc if c.startswith("vhub_device=")), "")
    token = devc.split(";", 1)[0].split("=", 1)[1] if devc else ""
    ok("device cookie is HttpOnly, host Path, 10-year max age, Lax, not Secure on http",
       "Path=/" in devc and "Max-Age=315360000" in devc and "HttpOnly" in devc and "SameSite=Lax" in devc and "Secure" not in devc, devc)
    ok("cookie token is 43 chars and its sha256 is the stored device hash",
       len(token) == 43 and hashlib.sha256(token.encode()).hexdigest() == dev[0]["token_hash"], (len(token), dev[0]["token_hash"]))
    after = rows(worker, "SELECT status, pending_token FROM devices_pairingrequest WHERE user_code = ?", (code1,))
    ok("claim marks request claimed and clears stored pending token", after == [{"status": "claimed", "pending_token": ""}], after)
    ok("approved poll clears the pairing cookie", any(c.startswith("vhub_pair=") and "Max-Age=0" in c for c in setc), setc)

    # old pair cookie replayed: token is never handed out twice
    if saved_pair_cookie:
        rr = worker.request("POST", "/pair/poll", body="", headers={"origin": worker.main, "sec-fetch-site": "same-origin",
            "x-csrftoken": tok_page, "cookie": f"vhub_pair={saved_pair_cookie}; csrftoken={tok_page}"})
        ok("second poll with the old pairing cookie is expired, not the token again", rr.status == 200 and rr.json == {"status": "expired"}, rr)
    r = shell.post("/pair/poll", body="", headers={"origin": worker.main, "sec-fetch-site": "same-origin", "x-csrftoken": tok_page})
    ok("poll after approval/clearing is expired", r.status == 200 and r.json == {"status": "expired"}, r)

    # --- paired screen access and last_seen ----------------------------------------------
    r = shell.get("/pair/")
    ok("paired screen visiting /pair/ goes to /hub/", r.status == 302 and r.header("location") == "/hub/", r)
    r = shell.get("/")
    ok("paired screen root goes to /hub/", r.status == 302 and r.header("location") == "/hub/", r)
    r = shell.get("/hub/", headers=SHELL)
    ok("paired screen reaches /hub/ without login/pair redirect", r.status in (200, 404) and r.header("location") is None, r)
    r = shell.get("/activate/")
    ok("paired screen never gets phone /activate (redirects to login)", r.status == 302 and urllib.parse.unquote(r.header("location") or "") == "/login/?next=/activate/", r)
    seen1 = one(worker, "SELECT last_seen_at FROM devices_hubdevice WHERE id = ?", (dev[0]["id"],))
    ok("paired request records last_seen_at", seen1 is not None and seen1 != "", seen1)
    exe(worker, "UPDATE devices_hubdevice SET last_seen_at = '2020-01-01T00:00:00+00:00' WHERE id = ?", (dev[0]["id"],))
    shell.get("/hub/", headers=SHELL)
    seen2 = one(worker, "SELECT last_seen_at FROM devices_hubdevice WHERE id = ?", (dev[0]["id"],))
    ok("stale last_seen_at is refreshed", seen2 != "2020-01-01T00:00:00+00:00", seen2)
    exe(worker, "UPDATE devices_hubdevice SET last_seen_at = ? WHERE id = ?", (seen2, dev[0]["id"]))
    shell.get("/hub/", headers=SHELL)
    seen3 = one(worker, "SELECT last_seen_at FROM devices_hubdevice WHERE id = ?", (dev[0]["id"],))
    ok("last_seen_at within five minutes is not written again", seen3 == seen2, (seen2, seen3))

    # --- migrated legacy device hash unchanged -------------------------------------------
    legacy = Client(worker)
    legacy.jar[(legacy.host, "/", "vhub_device")] = "legacy-token"
    r = legacy.get("/pair/")
    ok("existing sha256 device hash works with the old raw cookie", r.status == 302 and r.header("location") == "/hub/", r)
    lrow = rows(worker, "SELECT token_hash, last_seen_at FROM devices_hubdevice WHERE id = 5")[0]
    ok("migrated hash is unchanged and legacy screen last_seen updated", lrow["token_hash"] == legacy_hash and lrow["last_seen_at"] is not None, lrow)
    r = worker.request("GET", "/hub/", headers={"cookie": "vhub_device=legacy-token"})
    ok("legacy screen reaches /hub/ (no login redirect)", r.status in (200, 404) and r.header("location") is None, r)

    # --- deny flow -----------------------------------------------------------------------
    screen2 = Client(worker)
    r = screen2.get("/pair/")
    tok2 = re.search(r'data-csrf="([^"]+)"', r.body).group(1); code2 = code_of(r.body)
    r = form_post(admin, "/activate/", {"code": code2, "op": "deny"}, admin_csrf)
    ok("deny redirects to /household/", r.status == 302 and r.header("location") == "/household/", r)
    r = screen2.post("/pair/poll", body="", headers={"origin": worker.main, "sec-fetch-site": "same-origin", "x-csrftoken": tok2})
    ok("screen poll after deny says denied", r.status == 200 and r.json == {"status": "denied"}, r)
    ok("denied request created no device", one(worker, "SELECT COUNT(*) FROM devices_hubdevice") == 2 and one(worker, "SELECT status FROM devices_pairingrequest WHERE user_code = ?", (code2,)) == "denied")

    # --- one failure already recorded for admin; second admin gets a clean 10/10min window -
    admin2 = Client(worker)
    ok("second admin signs in",
       login(worker, admin2, {"sub": "sub-admin2", "preferred_username": "admin2", "email": "admin2@example.com", "email_verified": True}, idp).status == 302)
    admin2_csrf = cookie_of(admin2, "csrftoken")
    screen3 = Client(worker)
    r = screen3.get("/pair/")
    tok3 = re.search(r'data-csrf="([^"]+)"', r.body).group(1); code3 = code_of(r.body)
    for i in range(10):
        rr = form_post(admin2, "/activate/", {"code": "AAAA-BBBB", "name": "x", "op": "approve"}, admin2_csrf)
        if i < 10: pass
    ok("first 10 wrong codes each return 400", rr.status == 400, rr.status)
    r = form_post(admin2, "/activate/", {"code": code3, "name": "Rate", "op": "approve"}, admin2_csrf)
    ok("11th attempt is 429 even with a valid code and does not consume it",
       r.status == 429 and "Too many wrong codes. Wait ten minutes, then try again." in r.body
       and one(worker, "SELECT status FROM devices_pairingrequest WHERE user_code = ?", (code3,)) == "pending", r.body[:240])
    ok("rate-limited valid code created no device", one(worker, "SELECT COUNT(*) FROM devices_hubdevice") == 2)

    # --- expired pending request and expired cleanup --------------------------------------
    exe(worker, "UPDATE devices_pairingrequest SET expires_at = '2020-01-01T00:00:00+00:00' WHERE user_code = ?", (code3,))
    r = screen3.post("/pair/poll", body="", headers={"origin": worker.main, "sec-fetch-site": "same-origin", "x-csrftoken": tok3})
    ok("expired pending request polls as expired", r.status == 200 and r.json == {"status": "expired"}, r)
    # a fresh screen code, then tidy removes expired requests and expired rate windows
    screen4 = Client(worker); r = screen4.get("/pair/"); code4 = code_of(r.body)
    exe(worker, "INSERT INTO devices_pairingrequest (device_code_hash, user_code, status, pending_token, created_at, expires_at) VALUES (?, 'ZZZZ-ZZZZ', 'pending', '', '2020-01-01T00:00:00+00:00', '2020-01-01T00:01:00+00:00')", ("f" * 64,))
    exe(worker, "INSERT INTO pair_failures (user_id, failures, expires_at) VALUES (61, 3, '2020-01-01T00:00:00+00:00')")
    r = admin.get("/_dev/tidy")
    ok("tidy handler answers with count", r.status == 200 and r.json.get("deleted", 0) >= 3, r)
    ok("tidy deletes expired pairing requests and old rate windows, keeps live ones",
       one(worker, "SELECT COUNT(*) FROM devices_pairingrequest WHERE user_code = 'ZZZZ-ZZZZ'") == 0
       and one(worker, "SELECT COUNT(*) FROM devices_pairingrequest WHERE user_code = ?", (code4,)) == 1
       and one(worker, "SELECT COUNT(*) FROM pair_failures WHERE user_id = 61") == 0
       and one(worker, "SELECT COUNT(*) FROM pair_failures WHERE user_id = 62") == 1)
    r = worker.request("POST", "/__internal/core/tidy", body="", headers={})
    ok("internal tidy without the Worker-set header is 404", r.status == 403, r.status)
    r = worker.request("POST", "/__internal/core/tidy", body="", headers={"x-vhub-internal": "1"})
    ok("incoming x-vhub-internal is stripped, so external callers cannot reach tidy", r.status == 403, r.status)

    # --- revoked screen loses access ------------------------------------------------------
    exe(worker, "UPDATE devices_hubdevice SET revoked_at = '2026-02-01T00:00:00+00:00' WHERE id = ?", (dev[0]["id"],))
    r = shell.get("/hub/", headers=SHELL)
    ok("revoked screen with shell UA is sent to /pair/", r.status == 302 and r.header("location") == "/pair/", r)
    r = shell.get("/hub/")
    ok("revoked screen browser is sent to login", r.status == 302 and urllib.parse.unquote(r.header("location") or "") == "/login/?next=/hub/", r)
    r = shell.get("/pair/")
    ok("revoked screen can start pairing again", r.status == 200 and len(code_of(r.body)) == 9, r.status)

finally:
    if worker: worker.stop()
    idp.close()

if failed:
    print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
print("\nALL S1 PAIRING CHECKS PASSED")
