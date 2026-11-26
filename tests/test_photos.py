import io

import pytest
from django.urls import reverse
from PIL import Image

from apps.photos.models import SlideshowConfig, SlideshowPhoto
from apps.photos.processing import NotAPhoto, display_copy
from apps.photos.store import StoreError, VUploadStore
from conftest import make_image


def test_display_copy_shrinks_and_drops_exif():
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"  # Make
    exif[0x0112] = 6  # Orientation: rotate 90° CW to view
    copy = display_copy(make_image(exif=exif))
    out = Image.open(io.BytesIO(copy.data))
    assert out.format == "WEBP"
    # 4000x3000 turned upright is 3000x4000, then shrunk to 1920 on the long side.
    assert (copy.width, copy.height) == (1440, 1920) == out.size
    assert not out.getexif()
    assert "exif" not in out.info


def test_display_copy_reads_heic():
    from pillow_heif import from_pillow

    buf = io.BytesIO()
    from_pillow(Image.new("RGB", (800, 600), "red")).save(buf, quality=60)
    buf.seek(0)
    copy = display_copy(buf)
    assert (copy.width, copy.height) == (800, 600)


def test_display_copy_refuses_non_photos():
    with pytest.raises(NotAPhoto):
        display_copy(io.BytesIO(b"%PDF-1.7 not a photo"))
    gif = io.BytesIO()
    Image.new("P", (10, 10)).save(gif, "GIF")
    gif.seek(0)
    with pytest.raises(NotAPhoto):
        display_copy(gif)


def test_upload_and_serve(signed_in, household, daytime):
    resp = signed_in.post(reverse("photos:manage"), {"photos": [make_image(), make_image("PNG", (300, 200))]})
    assert resp.status_code == 302
    photos = list(SlideshowPhoto.objects.order_by("pk"))
    assert len(photos) == 2
    assert photos[0].household == household
    assert (photos[0].width, photos[0].height) == (1920, 1440)

    resp = signed_in.get(reverse("photos:image", args=[photos[0].pk]))
    assert resp.status_code == 200
    assert resp["Content-Type"] == "image/webp"
    assert "immutable" in resp["Cache-Control"]
    etag = resp["ETag"]
    resp = signed_in.get(reverse("photos:image", args=[photos[0].pk]), HTTP_IF_NONE_MATCH=etag)
    assert resp.status_code == 304

    # The idle screen shows it.
    assert reverse("photos:image", args=[photos[0].pk]) in signed_in.get(reverse("hub:idle")).content.decode()


def test_upload_reports_bad_files(signed_in):
    bad = io.BytesIO(b"nope")
    bad.name = "notes.txt"
    resp = signed_in.post(reverse("photos:manage"), {"photos": [bad]}, follow=True)
    assert "isn&#x27;t a photo" in resp.content.decode()
    assert SlideshowPhoto.objects.count() == 0


def test_photos_are_per_household(signed_in, db, django_user_model):
    from apps.households.models import Household

    other = Household.objects.create(name="Other", slug="other")
    photo = SlideshowPhoto.objects.create(household=other, file_id="abc", width=1, height=1, size=1)
    assert signed_in.get(reverse("photos:image", args=[photo.pk])).status_code == 404


def test_hide_and_delete(signed_in):
    signed_in.post(reverse("photos:manage"), {"photos": [make_image("PNG", (300, 200))]})
    photo = SlideshowPhoto.objects.get()
    signed_in.post(reverse("photos:toggle-hidden", args=[photo.pk]))
    photo.refresh_from_db()
    assert photo.is_hidden
    assert reverse("photos:image", args=[photo.pk]) not in signed_in.get(reverse("hub:idle")).content.decode()
    signed_in.post(reverse("photos:delete", args=[photo.pk]))
    assert not SlideshowPhoto.objects.exists()


def test_member_cant_delete_someone_elses_photo(client, household, adult, django_user_model):
    member = django_user_model.objects.create_user("avery")
    household.members.create(user=member, display_name="Avery", role="member")
    signed = client
    signed.force_login(adult)
    signed.post(reverse("photos:manage"), {"photos": [make_image("PNG", (300, 200))]})
    photo = SlideshowPhoto.objects.get()
    client.force_login(member)
    assert client.post(reverse("photos:delete", args=[photo.pk])).status_code == 404
    assert SlideshowPhoto.objects.exists()


def test_night(household):
    import datetime as dt

    config = SlideshowConfig.for_household(household)
    denver = household.tz
    at = lambda h, m=0: dt.datetime(2026, 11, 25, h, m, tzinfo=denver)  # noqa: E731
    assert config.is_night(household, at(22))
    assert config.is_night(household, at(5, 59))
    assert not config.is_night(household, at(6))
    assert not config.is_night(household, at(12))


class FakeResp:
    def __init__(self, status, body=None, content=b""):
        self.status_code = status
        self._body = body
        self.content = content if body is None else b"{}"
        self.text = ""

    def json(self):
        return self._body


class Recorder:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.headers = {}

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return self.responses.pop(0)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)


def test_vupload_put_follows_the_three_steps():
    store = VUploadStore("http://vupload:8080", "key")
    store.session = Recorder([
        FakeResp(201, {"file": {"id": "f1"}, "upload_url": "https://spaces/put", "upload_method": "PUT",
                       "upload_headers": {"Content-Type": "image/webp"}}),
        FakeResp(200, {"file": {"id": "f1", "status": "ready"}}),
    ])
    store.bare = Recorder([FakeResp(200)])
    assert store.put(owner="household:1", filename="p.webp", content_type="image/webp", data=b"abc") == "f1"
    create, complete = store.session.calls
    assert create[2]["json"] == {"owner": "household:1", "filename": "p.webp", "content_type": "image/webp", "size": 3}
    assert complete[1] == "http://vupload:8080/v1/files/f1/complete"
    put = store.bare.calls[0]
    assert put[0] == "PUT" and put[2]["headers"] == {"Content-Type": "image/webp"} and put[2]["data"] == b"abc"


def test_vupload_errors_carry_the_code():
    store = VUploadStore("http://vupload:8080", "key")
    resp = FakeResp(409, {"error": {"code": "quota_exceeded", "message": "full"}})
    store.session = Recorder([resp])
    with pytest.raises(StoreError) as err:
        store.put(owner="household:1", filename="p.webp", content_type="image/webp", data=b"abc")
    assert err.value.code == "quota_exceeded"
