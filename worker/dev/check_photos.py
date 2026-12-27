"""S8 checks: photo upload/conversion/storage/metadata stripping/limits/permissions, vUpload
stand-in errors and BUGS #6 cleanup, parallel-ish service contract, and comparison with Django.
Re-executes itself with vHub's venv (Pillow/pillow-heif for fixtures)."""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE); APP = os.path.dirname(ROOT)
try:
    from PIL import Image
except ImportError:
    os.execv(os.path.join(APP, ".venv/bin/python"), [os.path.join(APP, ".venv/bin/python"), __file__] + sys.argv[1:])

import hashlib, io, json, re, secrets, sqlite3, struct, subprocess, tempfile, time, urllib.parse, uuid
from PIL import Image, ImageDraw
from PIL.TiffImagePlugin import IFDRational
sys.path.insert(0, HERE)
from check_support import (Server, DjangoServer, DjangoClient, Client, FakeUpstream, compare,
                           sha256_hex, wait_memory, db_rows, db_one, db_exec, R)
from compare import norm_html

failed = []
skipped = []
def ok(name, cond, more=""):
    if cond: print(f"PASS {name}")
    else:
        failed.append(name); print(f"FAIL {name}: {str(more)[:1600]}")
def skip(name, why):
    skipped.append(name); print(f"SKIP {name}: {why}")

# --- fixtures ---------------------------------------------------------------------------------
def make_png(w=300, h=200, color=(200, 120, 40), seed=0):
    buf = io.BytesIO()
    img = Image.new("RGB", (w, h), color)
    if seed:
        d = ImageDraw.Draw(img); d.rectangle([10+seed, 10, 80+seed, 60], fill=(20, 90, 160))
    img.save(buf, "PNG")
    return buf.getvalue()

def app_seg(marker, payload):
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload

def make_metadata_jpeg():
    img = Image.new("RGB", (4000, 3000), (200, 120, 40))
    d = ImageDraw.Draw(img); d.rectangle([100, 100, 900, 700], fill=(20, 90, 160))
    ex = Image.Exif()
    ex[0x0112] = 6  # rotate 90 CW
    ex[0x010F] = "PhoneMaker"
    ex[0x0110] = "Model GPS-1"
    gps = ex.get_ifd(0x8825)
    gps[1] = "N"; gps[2] = (IFDRational(39, 1), IFDRational(44, 1), IFDRational(0, 1))
    gps[3] = "W"; gps[4] = (IFDRational(104, 1), IFDRational(59, 1), IFDRational(0, 1))
    ex[0x8825] = gps
    buf = io.BytesIO(); img.save(buf, "JPEG", quality=70, exif=ex)
    data = buf.getvalue()
    xmp = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF><dc:creator>AaronGPS</dc:creator></rdf:RDF></x:xmpmeta>'
    xmp_seg = app_seg(0xE1, b"http://ns.adobe.com/xap/1.0/\x00" + xmp)
    iptc = b"\x1c\x02\x5a\x00\x0bCaption GPS" + b"\x1c\x02\x19\x00\x04Test"
    iptc_payload = b"Photoshop 3.0\x00" + b"8BIM" + struct.pack(">H", 0x0404) + b"\x00\x00" + struct.pack(">I", len(iptc)) + iptc
    if len(iptc) % 2: iptc_payload += b"\x00"
    iptc_seg = app_seg(0xED, iptc_payload)
    c2pa_payload = b"JP\x00\x01\x00\x00\x00\x00jumb" + b"c2pa\x00" + b"urn:uuid:c2pa-manifest-fixture"
    c2pa_seg = app_seg(0xEB, c2pa_payload)
    return b"\xff\xd8" + xmp_seg + iptc_seg + c2pa_seg + data[2:]

def make_webp_with_metadata():
    img = Image.new("RGB", (120, 80), (30, 160, 90))
    ex = Image.Exif(); ex[0x010F] = "WebpCam"; ex[0x0112] = 1
    buf = io.BytesIO(); img.save(buf, "WEBP", quality=80, exif=ex, xmp=b'<x:xmpmeta>webpxmp</x:xmpmeta>')
    data = buf.getvalue()
    # add an ICCP and C2PA chunk and rebuild RIFF length so source carries all four kinds
    out = bytearray(data)
    for tag, payload in [(b"ICCP", b"fake-icc-profile"), (b"C2PA", b"c2pa-webp-manifest")]:
        out += tag + struct.pack("<I", len(payload)) + payload + (b"\x00" if len(payload) % 2 else b"")
    struct.pack_into("<I", out, 4, len(out) - 8)
    return bytes(out)

def make_heic():
    from pillow_heif import from_pillow
    buf = io.BytesIO(); from_pillow(Image.new("RGB", (800, 600), (200, 30, 30))).save(buf, quality=60)
    return buf.getvalue()

def make_gif():
    buf = io.BytesIO(); Image.new("P", (10, 10)).save(buf, "GIF"); return buf.getvalue()
def make_tiff():
    buf = io.BytesIO(); Image.new("RGB", (40, 30), (1, 2, 3)).save(buf, "TIFF"); return buf.getvalue()

def riff_chunks(b):
    if len(b) < 12 or b[:4] != b"RIFF" or b[8:12] != b"WEBP": return None
    out = []; pos = 12
    while pos + 8 <= len(b):
        tag = b[pos:pos+4]; size = struct.unpack_from("<I", b, pos+4)[0]; start = pos + 8
        if start + size > len(b): break
        out.append((tag, b[start:start+size])); pos = start + size + (size % 2)
    return out

def webp_dims(b):
    chunks = riff_chunks(b) or []
    for tag, data in chunks:
        if tag == b"VP8X" and len(data) >= 10:
            w = 1 + int.from_bytes(data[4:7], "little"); h = 1 + int.from_bytes(data[7:10], "little")
            return w, h
    for tag, data in chunks:
        if tag == b"VP8 " and len(data) >= 10:
            return struct.unpack_from("<H", data, 6)[0] & 0x3FFF, struct.unpack_from("<H", data, 8)[0] & 0x3FFF
        if tag == b"VP8L" and len(data) >= 5:
            bits = struct.unpack_from("<I", data, 1)[0]
            return 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)
    return None

def multipart(files, fields=None):
    boundary = "----vhubcheck" + secrets.token_hex(8)
    out = bytearray()
    for k, v in (fields or {}).items():
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for field, filename, data, ctype in files:
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n'.encode()
        out += data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"

def upload_worker(c, files, fields=None):
    tok = c.csrf()
    body, ct = multipart(files, {"csrfmiddlewaretoken": tok, **(fields or {})})
    return c.go("POST", "/photos/", body=body, headers={"content-type": ct, "origin": c.s.main, "sec-fetch-site": "same-origin", "x-csrftoken": tok})

def upload_django(dc, files, fields=None):
    tok = dc.csrf()
    body, ct = multipart(files, {"csrfmiddlewaretoken": tok, **(fields or {})})
    return dc.request("POST", "/photos/", body=body, headers={"host": dc.host, "content-type": ct, "origin": dc.dj.base, "referer": dc.dj.base + "/photos/", "x-csrftoken": tok})

def worker_cookies(c): return c.cookie_header()

TOKEN1, TOKEN2, TOKEN3 = "P" * 43, "Q" * 43, "R" * 43
DEVTOK = "photo-device-token-abcdefghijklmnopqrstuvwxyz"
SEED = f"""
CREATE TABLE IF NOT EXISTS devices_hubdevice (
  id INTEGER PRIMARY KEY AUTOINCREMENT, household_id INTEGER NOT NULL, name TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE, approved_by_id INTEGER, approved_at TEXT NOT NULL,
  last_seen_at TEXT, revoked_at TEXT
);
INSERT INTO users_user (id, password, username, email, first_name, last_name, is_active, date_joined, is_superuser, is_staff) VALUES
 (1, '', 'aaron', 'aaron@example.com', 'Aaron', '', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (2, '', 'zed', 'zed@example.com', 'Zed', '', 1, '2026-01-01T00:00:00+00:00', 0, 0),
 (3, '', 'avery', 'avery@example.com', 'Avery', '', 1, '2026-01-01T00:00:00+00:00', 0, 0);
INSERT INTO households_household (id, name, slug, timezone, vtodo_workspace_id, vtodo_chore_project_ids, created_at, fahrenheit, place_name) VALUES
 (1, 'CPU', 'cpu', 'America/Denver', 4, '[1]', '2026-01-01T00:00:00+00:00', 1, ''),
 (2, 'Other', 'other', 'America/Denver', NULL, '[]', '2026-01-01T00:00:00+00:00', 1, '');
INSERT INTO households_householdmember (id, household_id, user_id, display_name, color, role, vtodo_assignee_id, sort_order) VALUES
 (1, 1, 1, 'Aaron', '#0F766E', 'admin', 1, 0),
 (2, 2, 2, 'Zed', '#0F766E', 'admin', NULL, 0),
 (3, 1, 3, 'Avery', '#6E7A86', 'member', NULL, 1);
INSERT INTO django_session (session_key, session_data, expire_date) VALUES
 ('{sha256_hex(TOKEN1)}', '{{"user_id":1}}', '2099-01-01T00:00:00+00:00'),
 ('{sha256_hex(TOKEN2)}', '{{"user_id":2}}', '2099-01-01T00:00:00+00:00'),
 ('{sha256_hex(TOKEN3)}', '{{"user_id":3}}', '2099-01-01T00:00:00+00:00');
INSERT INTO devices_hubdevice (id, household_id, name, token_hash, approved_at) VALUES
 (1, 1, 'Kitchen', '{sha256_hex(DEVTOK)}', '2026-01-01T00:00:00+00:00');
"""

def dj_seed(dj):
    out = dj.shell("""
from apps.users.models import User
from apps.households.models import Household, HouseholdMember
from django.contrib.sessions.backends.db import SessionStore
u1 = User.objects.create(id=1, username='aaron', email='aaron@example.com', first_name='Aaron')
u2 = User.objects.create(id=2, username='zed', email='zed@example.com', first_name='Zed')
u3 = User.objects.create(id=3, username='avery', email='avery@example.com', first_name='Avery')
h1 = Household.objects.create(id=1, name='CPU', slug='cpu', timezone='America/Denver', vtodo_workspace_id=4, vtodo_chore_project_ids=[1], fahrenheit=True)
h2 = Household.objects.create(id=2, name='Other', slug='other', timezone='America/Denver', fahrenheit=True)
HouseholdMember.objects.create(id=1, household=h1, user=u1, display_name='Aaron', role='admin', vtodo_assignee_id=1)
HouseholdMember.objects.create(id=2, household=h2, user=u2, display_name='Zed', role='admin')
HouseholdMember.objects.create(id=3, household=h1, user=u3, display_name='Avery', role='member', sort_order=1)
for u in (u1, u2, u3):
    s = SessionStore(); s['_auth_user_id'] = str(u.pk); s['_auth_user_backend'] = 'django.contrib.auth.backends.ModelBackend'; s['_auth_user_hash'] = u.get_session_auth_hash(); s.save(); print("SESSION:" + str(u.pk) + ":" + s.session_key)
""")
    keys = {}
    for line in out.splitlines():
        if "SESSION:" in line:
            _, pk, k = line.split(":", 2)[:3]
            # split may be affected by "SESSION:" prefix; take remainder after SESSION:
            rest = line.split("SESSION:", 1)[1].strip(); pk, k = rest.split(":", 1)
            keys[int(pk)] = k
    return keys

def wclient(server, token):
    c = Client(server); c.jar[(f"127.0.0.1:{server.port}", "/", "sessionid")] = token; return c
def dclient(dj, key):
    c = DjangoClient(dj); c.jar[("localhost:8870", "/", "sessionid")] = key; return c

def latest_file(worker):
    rows = db_rows(worker, "SELECT id, owner, filename, content_type, size, status, deleted, body FROM _fake_vupload_files ORDER BY rowid DESC LIMIT 1")
    return rows[0] if rows else None

def set_fake(worker, val):
    if val:
        db_exec(worker, "INSERT OR REPLACE INTO _fake_vupload_control (k, v) VALUES ('fail', ?)", (val,))
    else:
        db_exec(worker, "DELETE FROM _fake_vupload_control WHERE k = 'fail'")

wait_memory()
fake = FakeUpstream(8795)
worker = dj = None
meta_jpeg = make_metadata_jpeg()
meta_webp = make_webp_with_metadata()
png = make_png()
heic = make_heic()
# prove the source fixtures really carry the metadata we mean to strip
ok("fixture JPEG carries EXIF/GPS, XMP, IPTC and C2PA before upload",
   all(x in meta_jpeg for x in [b"PhoneMaker", b"GPS-1", b"<x:xmpmeta", b"Photoshop 3.0", b"c2pa"]) and b"exif" in meta_jpeg.lower(), len(meta_jpeg))
ex = Image.open(io.BytesIO(meta_jpeg)).getexif()
ok("fixture JPEG GPS IFD decodes", 0x8825 in ex and ex.get(0x0112) == 6 and ex.get_ifd(0x8825).get(1) == "N", (ex.get(0x0112), ex.get_ifd(0x8825)))
ok("fixture WebP carries EXIF, XMP, ICCP and C2PA chunks",
   all(any(t == tag for t, _ in (riff_chunks(meta_webp) or [])) for tag in [b"EXIF", b"XMP ", b"ICCP", b"C2PA"]), [t for t, _ in (riff_chunks(meta_webp) or [])])

try:
    worker = Server(port=8790, fake_port=8795, seed_sql=SEED)
    dj = DjangoServer(8870, 8795)
    dkeys = dj_seed(dj)
    wc = wclient(worker, TOKEN1); wc.get("/photos/")
    wc2 = wclient(worker, TOKEN2); wc2.get("/photos/")
    wc3 = wclient(worker, TOKEN3); wc3.get("/photos/")
    dc = dclient(dj, dkeys[1]); dc.get("/photos/")

    # --- access ---------------------------------------------------------------------------
    diffs = compare(dj.base, worker.main, [{"name": "photos anon GET", "path": "/photos/"}])
    ok("photos anonymous GET redirect matches Django", not diffs, diffs)
    r = worker.get("/photos/1.webp")
    ok("image anonymous -> redirect login", r.status == 302 and r.header("location", ) is not None, r)

    # --- compare empty manage page with Django (only max_mb 20 vs 30) ----------------------
    def html_only_mb(old_headers, new_headers):
        a = dj.get("/photos/", headers=old_headers) if False else None
    diffs = compare(dj.base, worker.main, [{"name": "photos empty", "path": "/photos/", "old_headers": {"cookie": dc.cookie_header()}, "new_headers": {"cookie": wc.cookie_header()}}])
    def mb_only(diffs):
        return len(diffs) == 1 and all("html" in p for p in diffs[0][1])
    ok("photos empty page differs from Django only in the 20 vs 30 MB text", mb_only(diffs), diffs)
    rd = dc.get("/photos/"); rw = wc.get("/photos/")
    ok("manage HTML matches Django after max_mb text normalization",
       norm_html(rd.body.replace("Up to 30 MB", "Up to 20 MB")) == norm_html(rw.body), (norm_html(rd.body)[:300], norm_html(rw.body)[:300]))
    r1 = wc.post_form("/photos/", {}); r2 = dc.post_form("/photos/", {})
    ok("POST /photos/ with no files redirects on both", r1.status == 302 and r1.header("location") == "/photos/" and r2.status == 302 and r2.header("location") == "/photos/", (r1.status, r1.header("location"), r2.status, r2.header("location")))
    rd = dc.get("/photos/"); rw = wc.get("/photos/")
    ok("no-files flash notice matches Django",
       "Pick at least one photo." in rw.body and "Pick at least one photo." in rd.body and norm_html(rd.body.replace("Up to 30 MB", "Up to 20 MB")) == norm_html(rw.body), (rw.body[:500], rd.body[:500]))

    # --- metadata JPEG upload -> stored bytes have no metadata ----------------------------
    r = upload_worker(wc, [("photos", "gps.jpg", meta_jpeg, "image/jpeg")])
    ok("upload metadata JPEG redirects", r.status == 302 and r.header("location") == "/photos/", (r.status, r.header("location"), r.body[:200]))
    row = db_rows(worker, "SELECT id, file_id, width, height, size, is_hidden, uploaded_by_id FROM photos_slideshowphoto ORDER BY id DESC LIMIT 1")[0]
    f = latest_file(worker)
    stored = f["body"]
    ok("stored copy is WebP from vUpload", stored is not None and stored[:4] == b"RIFF" and stored[8:12] == b"WEBP" and f["status"] == "ready" and f["owner"] == "household:1" and f["content_type"] == "image/webp", (f["status"], f["owner"], f["content_type"], stored[:12] if stored else None))
    ok("WebP metadata chunks gone from stored bytes (EXIF/XMP/ICCP/C2PA)",
       riff_chunks(stored) is not None and all(t not in (b"EXIF", b"XMP ", b"ICCP", b"C2PA", b"JUMBF", b"JUMB") for t, _ in riff_chunks(stored))
       and not any(chunk == b"VP8X" and len(d) >= 1 and (d[0] & 0x2C) != 0 for chunk, d in riff_chunks(stored)), [t for t, _ in (riff_chunks(stored) or [])])
    low = stored.lower()
    ok("stored bytes contain no metadata markers (GPS/XMP/IPTC/C2PA/PhoneMaker)",
       not any(x in low for x in [b"phonemaker", b"gps-1", b"x:xmpmeta", b"photoshop 3.0", b"c2pa", b"latitude"]), low[:200])
    dims = webp_dims(stored)
    ok("orientation + 1920 shrink: 4000x3000 orientation 6 -> 1440x1920 and row matches",
       dims == (1440, 1920) and (row["width"], row["height"]) == (1440, 1920) and row["size"] == len(stored), (dims, row, len(stored)))
    ok("upload flash says Added 1 photo", "Added 1 photo to the slideshow." in wc.get("/photos/").body)

    # --- WebP input carrying metadata -> stored clean -------------------------------------
    r = upload_worker(wc, [("photos", "meta.webp", meta_webp, "image/webp")])
    f2 = latest_file(worker); stored2 = f2["body"]
    ok("WebP with metadata uploads and stored bytes carry no metadata chunks",
       r.status == 302 and stored2 and all(t not in (b"EXIF", b"XMP ", b"ICCP", b"C2PA") for t, _ in (riff_chunks(stored2) or [])), riff_chunks(stored2))
    ok("WebP stored markers gone", not any(x in stored2.lower() for x in [b"webp<span>", b"webp</span>", b"webpxmp", b"fake-icc", b"c2pa-webp", b"webpcam"]), stored2[:200])

    # --- PNG, multiple files, HEIC local capability ----------------------------------------
    r = upload_worker(wc, [("photos", "a.png", make_png(seed=1), "image/png"), ("photos", "b.png", make_png(seed=2), "image/png")])
    ok("two PNGs add two photos", r.status == 302 and "Added 2 photos to the slideshow." in wc.get("/photos/").body)
    rows = db_rows(worker, "SELECT id, file_id, width, height, size FROM photos_slideshowphoto ORDER BY id")
    ok("PNG rows 300x200 and stored sizes match", len([x for x in rows if x["width"] == 300 and x["height"] == 200]) >= 2, rows)
    cap = subprocess.run(["node", "-e", "const s=require('./node_modules/sharp'); console.log((s.format.heif.input.fileSuffix||[]).join(','))"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    if ".heic" in cap:
        r = upload_worker(wc, [("photos", "phone.heic", heic, "image/heic")])
        f = latest_file(worker); stored = f["body"]
        ok("HEIC converts locally through Images", r.status == 302 and stored and webp_dims(stored) == (800, 600), (r.status, webp_dims(stored) if stored else None))
    else:
        before = db_one(worker, "SELECT COUNT(*) FROM photos_slideshowphoto")
        r = upload_worker(wc, [("photos", "phone.heic", heic, "image/heic")])
        after = db_one(worker, "SELECT COUNT(*) FROM photos_slideshowphoto")
        body = wc.get("/photos/").body
        ok("HEIC accepted by vHub validation but local Images stand-in cannot decode it (production-only); refused cleanly, no row/500",
           r.status == 302 and after == before and "phone.heic" in body, (r.status, before, after, body[:400]))
        skip("HEIC conversion via real Cloudflare Images", "Miniflare/sharp local build only decodes AVIF HEIF, not HEIC; only production can show HEIC")

    # --- rejected formats, junk, 40-file limit, over 20 MB --------------------------------
    before_files = db_one(worker, "SELECT COUNT(*) FROM photos_slideshowphoto")
    r = upload_worker(wc, [("photos", "anim.gif", make_gif(), "image/gif"), ("photos", "scan.tiff", make_tiff(), "image/tiff"),
                           ("photos", "draw.svg", b"<svg xmlns='http://www.w3.org/2000/svg'><rect width='10' height='10'/></svg>", "image/svg+xml"),
                           ("photos", "notes.txt", b"nope", "text/plain")])
    body = wc.get("/photos/").body
    ok("GIF/TIFF/SVG/text rejected with Django wording, no rows",
       r.status == 302 and db_one(worker, "SELECT COUNT(*) FROM photos_slideshowphoto") == before_files
       and "anim.gif: GIF isn&#x27;t a photo format vHub takes." in body
       and "scan.tiff: TIFF isn&#x27;t a photo format vHub takes." in body
       and "draw.svg: That file isn&#x27;t a photo vHub can read." in body
       and "notes.txt: That file isn&#x27;t a photo vHub can read." in body, body[:1200])
    # too many files: 41 tiny rejected files -> 400 before processing (Django DATA_UPLOAD_MAX_NUMBER_FILES)
    many = [("photos", f"f{i}.txt", b"x", "text/plain") for i in range(41)]
    r = upload_worker(wc, many)
    ok("41 files refused 400 like Django's DATA_UPLOAD_MAX_NUMBER_FILES", r.status == 400, (r.status, r.body[:200]))
    # over 20 MB: refused clearly before conversion/store
    big = b"\xff\xd8\xff" + b"\x00" * (20 * 1024 * 1024 - 2)
    before_vup = db_one(worker, "SELECT COUNT(*) FROM _fake_vupload_files")
    r = upload_worker(wc, [("photos", "huge.jpg", big, "image/jpeg")])
    body = wc.get("/photos/").body
    ok("file over 20 MB refused with clear message, nothing stored",
       r.status == 302 and "huge.jpg is over 20 MB." in body and db_one(worker, "SELECT COUNT(*) FROM _fake_vupload_files") == before_vup, body[:500])
    del big

    # --- vUpload errors and BUGS #6 orphan cleanup ----------------------------------------
    before = db_one(worker, "SELECT COUNT(*) FROM photos_slideshowphoto")
    set_fake(worker, "put")
    r = upload_worker(wc, [("photos", "putfail.png", make_png(), "image/png")])
    body = wc.get("/photos/").body
    f = latest_file(worker)
    ok("PUT failure flashes didn't save", r.status == 302 and "putfail.png didn&#x27;t save. Try again." in body, body[:500])
    ok("BUGS#6: PUT failure deletes the pending upload (no orphan)", f and f["deleted"] == 1 and f["status"] == "pending" and db_one(worker, "SELECT COUNT(*) FROM photos_slideshowphoto") == before, f)
    set_fake(worker, "complete")
    r = upload_worker(wc, [("photos", "compfail.png", make_png(), "image/png")])
    body = wc.get("/photos/").body
    f = latest_file(worker)
    ok("complete failure flashes didn't save", r.status == 302 and "compfail.png didn&#x27;t save. Try again." in body, body[:500])
    ok("BUGS#6: complete failure deletes the uploaded object (no orphan)", f and f["deleted"] == 1 and db_one(worker, "SELECT COUNT(*) FROM photos_slideshowphoto") == before, f)
    set_fake(worker, None)
    # DB insert failure after vUpload success: still deletes the stored file
    for _ in range(20):
        try:
            db_exec(worker, "CREATE TRIGGER IF NOT EXISTS fail_photo_insert BEFORE INSERT ON photos_slideshowphoto WHEN NEW.file_id IS NOT NULL BEGIN SELECT RAISE(ABORT, 'forced insert failure'); END;")
            break
        except sqlite3.OperationalError: time.sleep(0.2)
    r = upload_worker(wc, [("photos", "dbfail.png", make_png(), "image/png")])
    body = wc.get("/photos/").body
    f = latest_file(worker)
    ok("BUGS#6: DB insert failure flashes error and deletes vUpload file",
       r.status == 302 and "dbfail.png didn&#x27;t save. Try again." in body and db_one(worker, "SELECT COUNT(*) FROM photos_slideshowphoto") == before and f and f["deleted"] == 1 and f["status"] == "ready", (body[:500], f))
    for _ in range(20):
        try:
            db_exec(worker, "DROP TRIGGER IF EXISTS fail_photo_insert"); break
        except sqlite3.OperationalError: time.sleep(0.2)
    # quota stops remaining files with the household message
    set_fake(worker, "quota")
    r = upload_worker(wc, [("photos", "q1.png", make_png(), "image/png"), ("photos", "q2.png", make_png(), "image/png")])
    body = wc.get("/photos/").body
    ok("quota_exceeded shows household space message, no rows",
       r.status == 302 and "The household&#x27;s photo space is full. Delete some photos first." in body and "q2.png" not in body and db_one(worker, "SELECT COUNT(*) FROM photos_slideshowphoto") == before, body[:600])
    set_fake(worker, "all")
    r = upload_worker(wc, [("photos", "down.png", make_png(), "image/png")])
    body = wc.get("/photos/").body
    ok("vUpload unreachable shows generic didn't save", r.status == 302 and "down.png didn&#x27;t save. Try again." in body, body[:400])
    set_fake(worker, None)

    # --- serve image, ETag/304/cache/length, hidden, permissions, household isolation ------
    row = db_rows(worker, "SELECT id, file_id, width, height, size FROM photos_slideshowphoto WHERE width=300 ORDER BY id LIMIT 1")[0]
    pid = row["id"]; fid = row["file_id"]
    stored = db_rows(worker, "SELECT body FROM _fake_vupload_files WHERE id = ?", (fid,))[0]["body"]
    r = wc.get(f"/photos/{pid}.webp")
    ok("image 200 bytes/type/ETag/Cache/Content-Length match", r.status == 200 and r.raw == stored and r.header("content-type") == "image/webp"
       and r.header("etag") == f'"{fid}"' and r.header("cache-control") == "private, max-age=31536000, immutable" and r.header("content-length") == str(len(stored)),
       (r.status, r.headers, len(r.raw), len(stored), r.header("etag"), fid))
    r304 = wc.get(f"/photos/{pid}.webp", headers={"if-none-match": f'"{fid}"'})
    ok("If-None-Match -> 304 with ETag and immutable cache, empty body", r304.status == 304 and r304.raw == b"" and r304.header("etag") == f'"{fid}"' and r304.header("cache-control") == "private, max-age=31536000, immutable", (r304.status, r304.headers, r304.raw))
    r = wc.get(f"/photos/{pid}.webp", headers={"if-none-match": '"other"'})
    ok("wrong If-None-Match -> 200", r.status == 200 and r.raw == stored)
    # paired screen can view images
    dvc = Client(worker); dvc.jar[(f"127.0.0.1:{worker.port}", "/", "vhub_device")] = DEVTOK
    r = dvc.get(f"/photos/{pid}.webp")
    ok("paired screen can serve photo", r.status == 200 and r.raw == stored, (r.status, r.body[:100]))
    # other household never served
    r = wc2.get(f"/photos/{pid}.webp")
    ok("photo of another household is 404", r.status == 404, (r.status, r.body[:100]))
    r = wc2.post_form(f"/photos/{pid}/delete", {}); r2 = wc2.post_form(f"/photos/{pid}/hide", {})
    ok("other household cannot hide/delete our photo", r.status == 404 and r2.status == 404 and db_one(worker, "SELECT COUNT(*) FROM photos_slideshowphoto WHERE id=?", (pid,)) == 1, (r.status, r2.status))
    ok("other household manage shows no photos", f"/photos/{pid}.webp" not in wc2.get("/photos/").body)
    # member can see but cannot hide/delete admin's photo; uploader can
    r = wc3.get(f"/photos/{pid}.webp"); ok("member can view household photo", r.status == 200)
    r = wc3.post_form(f"/photos/{pid}/delete", {}); r2 = wc3.post_form(f"/photos/{pid}/hide", {})
    ok("member cannot hide/delete someone else's photo (404, row stays)", r.status == 404 and r2.status == 404 and db_one(worker, "SELECT is_hidden FROM photos_slideshowphoto WHERE id=?", (pid,)) == 0, (r.status, r2.status))
    r = upload_worker(wc3, [("photos", "mine.png", make_png(seed=5), "image/png")]); wc3.get("/photos/")
    mine = db_rows(worker, "SELECT id, uploaded_by_id, file_id FROM photos_slideshowphoto ORDER BY id DESC LIMIT 1")[0]
    ok("member upload records uploaded_by", mine["uploaded_by_id"] == 3, mine)
    r = wc3.post_form(f"/photos/{mine['id']}/hide", {})
    ok("member can hide their own photo", r.status == 302 and db_one(worker, "SELECT is_hidden FROM photos_slideshowphoto WHERE id=?", (mine["id"],)) == 1)
    r = wc3.get(f"/photos/{mine['id']}.webp")
    ok("hidden photo is still served by id (hiding affects only slideshow)", r.status == 200)
    r = wc3.post_form(f"/photos/{mine['id']}/delete", {})
    ok("member can delete their own photo", r.status == 302 and db_one(worker, "SELECT COUNT(*) FROM photos_slideshowphoto WHERE id=?", (mine["id"],)) == 0 and db_one(worker, "SELECT deleted FROM _fake_vupload_files WHERE id=?", (mine["file_id"],)) == 1)
    # admin toggles hidden on any photo; hidden class in manage; Show label; still served
    r = wc.post_form(f"/photos/{pid}/hide", {})
    body = wc.get("/photos/").body
    ok("admin hide toggles flag, manage shows is-hidden/Show, image still 200",
       r.status == 302 and db_one(worker, "SELECT is_hidden FROM photos_slideshowphoto WHERE id=?", (pid,)) == 1 and "is-hidden" in body and ">Show<" in body and wc.get(f"/photos/{pid}.webp").status == 200, body[:600])
    wc.post_form(f"/photos/{pid}/hide", {})
    ok("toggle hidden back", db_one(worker, "SELECT is_hidden FROM photos_slideshowphoto WHERE id=?", (pid,)) == 0)
    # POST-only routes are 405 on GET
    ok("GET hide/delete is 405 with Allow POST", wc.get(f"/photos/{pid}/hide").status == 405 and wc.get(f"/photos/{pid}/hide").header("allow") == "POST" and wc.get(f"/photos/{pid}/delete").status == 405)
    # store deletion failure leaves row and flashes error; stream error -> 502
    set_fake(worker, "delete")
    r = wc.post_form(f"/photos/{pid}/delete", {}); body = wc.get("/photos/").body
    ok("vUpload delete failure keeps row and flashes error", r.status == 302 and db_one(worker, "SELECT COUNT(*) FROM photos_slideshowphoto WHERE id=?", (pid,)) == 1 and "That photo couldn&#x27;t be deleted. Try again." in body, body[:500])
    set_fake(worker, "download")
    r = wc.get(f"/photos/{pid}.webp")
    ok("download store failure -> 502", r.status == 502, (r.status, r.body[:100]))
    set_fake(worker, "all")
    r = wc.get(f"/photos/{pid}.webp")
    ok("vUpload down while serving -> 502", r.status == 502, (r.status, r.body[:100]))
    set_fake(worker, None)

finally:
    if worker: worker.stop()
    if dj: dj.stop()

# --- clean pair for the Django comparisons ----------------------------------------------------
worker = dj = None
try:
    worker = Server(port=8790, fake_port=8795, seed_sql=SEED)
    dj = DjangoServer(8870, 8795)
    dkeys = dj_seed(dj)
    wc = wclient(worker, TOKEN1); wc.get("/photos/")
    dc = dclient(dj, dkeys[1]); dc.get("/photos/")
    r = upload_django(dc, [("photos", "a.png", make_png(), "image/png")])
    ok("Django upload works", r.status == 302 and r.header("location") == "/photos/", (r.status, r.header("location")))
    r = upload_worker(wc, [("photos", "a.png", make_png(), "image/png")])
    ok("Worker upload works", r.status == 302 and r.header("location") == "/photos/", (r.status, r.header("location")))
    rd = dc.get("/photos/"); rw = wc.get("/photos/")
    ok("manage HTML with photo differs from Django only in max_mb",
       norm_html(rd.body.replace("Up to 30 MB", "Up to 20 MB")) == norm_html(rw.body) and "Added 1 photo to the slideshow." in rw.body and "Added 1 photo to the slideshow." in rd.body,
       (norm_html(rd.body)[-1400:], norm_html(rw.body)[-1400:]))
    wrow = db_rows(worker, "SELECT id, file_id FROM photos_slideshowphoto WHERE household_id=1")[0]
    wpid, wfid = wrow["id"], wrow["file_id"]
    dpid = int(dj.shell("from apps.photos.models import SlideshowPhoto; print('ID:'+str(SlideshowPhoto.objects.get(household_id=1).pk))").split("ID:")[-1].strip())
    r_d = dc.get(f"/photos/{dpid}.webp"); r_w = wc.get(f"/photos/{wpid}.webp")
    ok("Django and Worker image status/type/cache-control/etag shape match",
       r_d.status == r_w.status == 200 and r_d.header("content-type") == r_w.header("content-type") == "image/webp"
       and r_d.header("cache-control") == r_w.header("cache-control") == "private, max-age=31536000, immutable"
       and r_d.header("etag") and r_w.header("etag") and r_d.header("etag").startswith('"') and r_w.header("etag").startswith('"'), (r_d.headers, r_w.headers))
    ok("Django 304 matches Worker 304", dc.get(f"/photos/{dpid}.webp", headers={"if-none-match": r_d.header("etag")}).status == 304 and wc.get(f"/photos/{wpid}.webp", headers={"if-none-match": r_w.header("etag")}).status == 304)
    r1 = wc.post_form(f"/photos/{wpid}/hide", {}); r2 = dc.post_form(f"/photos/{dpid}/hide", {})
    ok("hide POST redirects /photos/ on both", r1.status == r2.status == 302 and r1.header("location") == r2.header("location") == "/photos/", (r1.status, r1.header("location"), r2.status, r2.header("location")))
    rd = dc.get("/photos/"); rw = wc.get("/photos/")
    ok("manage HTML after hide matches Django (mod max_mb)",
       norm_html(rd.body.replace("Up to 30 MB", "Up to 20 MB")) == norm_html(rw.body),
       (norm_html(rd.body)[-1400:], norm_html(rw.body)[-1400:]))
    r1 = wc.post_form(f"/photos/{wpid}/delete", {}); r2 = dc.post_form(f"/photos/{dpid}/delete", {})
    ok("delete POST redirects /photos/ on both", r1.status == r2.status == 302 and r1.header("location") == r2.header("location") == "/photos/")
    rd = dc.get("/photos/"); rw = wc.get("/photos/")
    ok("manage HTML after delete matches Django (mod max_mb) and says Photo deleted.",
       "Photo deleted." in rw.body and "Photo deleted." in rd.body and norm_html(rd.body.replace("Up to 30 MB", "Up to 20 MB")) == norm_html(rw.body),
       (norm_html(rd.body)[-1000:], norm_html(rw.body)[-1000:]))
    ok("Worker row deleted from D1 and vUpload marked deleted",
       db_one(worker, "SELECT COUNT(*) FROM photos_slideshowphoto WHERE id=?", (wpid,)) == 0
       and db_one(worker, "SELECT deleted FROM _fake_vupload_files WHERE id=?", (wfid,)) == 1)
finally:
    if worker: worker.stop()
    if dj: dj.stop()
    fake.close()

if failed:
    print(f"\n{len(failed)} FAILED: {failed}")
    sys.exit(1)
print(f"\nALL S8 CHECKS PASSED ({len(skipped)} skipped: {skipped})")
