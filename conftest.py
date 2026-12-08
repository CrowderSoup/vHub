import io

import pytest
from PIL import Image

from apps.households.models import Household, HouseholdMember
from apps.sources.fixture import FixtureSource


@pytest.fixture(autouse=True)
def fresh_fixture():
    from django.core.cache import cache

    FixtureSource.reset()
    cache.clear()  # e.g. the wrong-pairing-code counter, keyed by user id
    yield
    FixtureSource.reset()


@pytest.fixture(autouse=True)
def background_jobs(monkeypatch):
    """Background refreshes (apps/hub/background.py) are held here, not run
    on a thread: a test runs them with `.run()` when it wants them."""
    from apps.hub import background

    class Jobs(list):
        def run(self):
            while self:
                self.pop(0)()

    jobs = Jobs()
    monkeypatch.setattr(background, "submit", jobs.append)
    monkeypatch.setattr(background, "_running", set())
    return jobs


@pytest.fixture
def household(db):
    return Household.objects.create(
        name="CPU", slug="cpu", timezone="America/Denver", vtodo_workspace_id=4, vtodo_chore_project_ids=[1]
    )


@pytest.fixture
def adult(db, household, django_user_model):
    user = django_user_model.objects.create_user("aaron", password="x")
    HouseholdMember.objects.create(
        household=household, user=user, display_name="Aaron", role="admin", vtodo_assignee_id=1, sort_order=0
    )
    HouseholdMember.objects.create(household=household, display_name="Eloise", role="kid", vtodo_assignee_id=4, sort_order=2)
    HouseholdMember.objects.create(household=household, display_name="Rosa", role="kid", vtodo_assignee_id=5, sort_order=3)
    return user


@pytest.fixture
def signed_in(client, adult):
    client.force_login(adult)
    return client


def make_image(fmt="JPEG", size=(4000, 3000), exif=None):
    buf = io.BytesIO()
    img = Image.new("RGB", size, (200, 120, 40))
    kwargs = {"exif": exif} if exif is not None else {}
    img.save(buf, fmt, **kwargs)
    buf.seek(0)
    buf.name = f"photo.{fmt.lower()}"
    return buf


@pytest.fixture
def daytime():
    """The idle screen goes black at night (SlideshowConfig night hours);
    tests about the slideshow shouldn't depend on when they run."""
    from unittest import mock

    from apps.photos.models import SlideshowConfig

    with mock.patch.object(SlideshowConfig, "is_night", return_value=False):
        yield
