import datetime as dt

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.devices import pairing
from apps.devices.models import HubDevice, PairingRequest, normalize_code

SHELL_UA = "Mozilla/5.0 (Linux; Android 12) Chrome/95.0 Mobile Safari/537.36 vHubShell/0.2"


def screen():
    return Client(HTTP_USER_AGENT=SHELL_UA)


def test_unpaired_screen_goes_to_pairing_and_browsers_to_sign_in(client, db):
    assert screen().get("/hub/")["Location"] == reverse("pair")
    assert client.get("/hub/")["Location"].startswith("/login/")


def code_on(page):
    html = page.content.decode()
    start = html.index('class="pair-code"')
    return html[html.index(">", start) + 1: html.index("</p>", start)].strip()


def test_pairing_end_to_end(signed_in, household):
    kiosk = screen()
    page = kiosk.get(reverse("pair"))
    assert page.status_code == 200
    code = code_on(page)
    assert len(code) == 9 and code[4] == "-"
    assert "<svg" in page.content.decode()  # the QR code
    # Same code on a reload while it's waiting.
    assert code_on(kiosk.get(reverse("pair"))) == code

    assert kiosk.post(reverse("pair-poll")).json() == {"status": "pending"}

    # The admin approves it on their phone (typed in lower case, no dash).
    resp = signed_in.post(reverse("activate"), {"code": code.replace("-", "").lower(), "name": "Kitchen Skylight", "op": "approve"})
    assert resp.status_code == 302
    device = HubDevice.objects.get()
    assert (device.name, device.household) == ("Kitchen Skylight", household)

    resp = kiosk.post(reverse("pair-poll"))
    assert resp.json() == {"status": "approved"}
    assert resp.cookies[pairing.COOKIE]["httponly"]

    # Now it's a paired screen: the hub works, without the menu.
    hub = kiosk.get("/hub/")
    assert hub.status_code == 200
    assert 'class="hub-menu"' not in hub.content.decode()
    assert "Rosa" in hub.content.decode()
    # A screen never gets the phone pages.
    assert kiosk.get(reverse("household"))["Location"].startswith("/login/")
    assert kiosk.get(reverse("photos:manage"))["Location"].startswith("/login/")
    # The token was handed over once; a second poll gets nothing.
    assert kiosk.post(reverse("pair-poll")).json()["status"] in ("expired", "pending")
    # Pairing page on a paired screen goes to the hub.
    assert kiosk.get(reverse("pair"))["Location"] == reverse("hub:home")


def test_screen_can_tick_chores_and_add_to_lists(household):
    device = HubDevice.objects.create(household=household, name="K", token_hash=pairing.hash_secret("tok"))
    kiosk = screen()
    kiosk.cookies[pairing.COOKIE] = "tok"
    assert kiosk.post(reverse("hub:complete-chore", args=[9004])).status_code == 204
    resp = kiosk.post(reverse("hub:add-item", args=["aaaaaaaa-0000-4000-8000-000000000001"]), {"text": "Milk"})
    assert resp.status_code == 200
    device.refresh_from_db()
    assert device.last_seen_at is not None


def test_revoked_screen_goes_back_to_pairing(signed_in, household):
    device = HubDevice.objects.create(household=household, name="K", token_hash=pairing.hash_secret("tok"))
    signed_in.post(reverse("household"), {"op": "revoke_device", "device": device.pk})
    device.refresh_from_db()
    assert device.revoked_at is not None
    kiosk = screen()
    kiosk.cookies[pairing.COOKIE] = "tok"
    assert kiosk.get("/hub/")["Location"] == reverse("pair")


def test_wrong_and_expired_codes(signed_in, household):
    resp = signed_in.post(reverse("activate"), {"code": "AAAA-BBBB", "name": "x", "op": "approve"})
    assert resp.status_code == 400 and not HubDevice.objects.exists()
    req, _ = pairing.start()
    PairingRequest.objects.filter(pk=req.pk).update(expires_at=timezone.now() - dt.timedelta(seconds=1))
    resp = signed_in.post(reverse("activate"), {"code": req.user_code, "name": "x", "op": "approve"})
    assert resp.status_code == 400 and not HubDevice.objects.exists()


def test_too_many_wrong_codes_pause(signed_in, household):
    for _ in range(10):
        signed_in.post(reverse("activate"), {"code": "AAAA-BBBB", "op": "approve"})
    assert signed_in.post(reverse("activate"), {"code": "AAAA-BBBB", "op": "approve"}).status_code == 429


def test_deny_and_member_cant_approve(signed_in, household, django_user_model):
    kiosk = screen()
    code = code_on(kiosk.get(reverse("pair")))
    member = django_user_model.objects.create_user("m")
    household.members.create(user=member, display_name="M", role="member")
    phone = Client()
    phone.force_login(member)
    phone.post(reverse("activate"), {"code": code, "name": "x", "op": "approve"})
    assert not HubDevice.objects.exists()
    signed_in.post(reverse("activate"), {"code": code, "op": "deny"})
    assert kiosk.post(reverse("pair-poll")).json() == {"status": "denied"}


def test_normalize_code():
    assert normalize_code(" kxqf 7m3p ") == "KXQF-7M3P"
    assert normalize_code("KXQF-7M2") == ""
    assert normalize_code("O0O0-1111") == ""  # ambiguous characters never appear in codes


def test_photos_serve_to_a_screen(household):
    from apps.photos.models import SlideshowPhoto

    photo = SlideshowPhoto.objects.create(household=household, file_id="abc", width=1, height=1, size=1)
    kiosk = screen()
    kiosk.cookies[pairing.COOKIE] = "tok"
    HubDevice.objects.create(household=household, name="K", token_hash=pairing.hash_secret("tok"))
    # Reaches the store (empty here, so 404), not a sign-in redirect.
    assert kiosk.get(reverse("photos:image", args=[photo.pk])).status_code == 404
