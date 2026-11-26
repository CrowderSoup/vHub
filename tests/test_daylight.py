import datetime as dt
import zoneinfo

import pytest
from django.urls import reverse

from apps.hub.daylight import is_dark, light_spans

DENVER = zoneinfo.ZoneInfo("America/Denver")
NIGHT = (dt.time(21, 0), dt.time(6, 0))


def at(hour, minute=0, day=25):
    return dt.datetime(2026, 11, day, hour, minute, tzinfo=DENVER)


@pytest.fixture
def placed(household):
    household.latitude, household.longitude = 39.74, -104.99  # Denver, CO
    household.save()
    return household


@pytest.mark.parametrize(
    "when, dark",
    [
        (at(12), False),
        (at(16, 50), False),  # after sunset (~4:40) but still dusk
        (at(17, 30), True),  # civil twilight over (~5:10)
        (at(23), True),
        (at(5, 30), True),  # before dawn (~6:30)
        (at(7, 30), False),
    ],
)
def test_dark_from_end_of_dusk_to_dawn(placed, when, dark):
    assert is_dark(light_spans(placed, when, *NIGHT), when) is dark


def test_tomorrow_is_included_for_a_screen_left_overnight(placed):
    spans = light_spans(placed, at(22), *NIGHT)
    assert spans[1][0].date() == dt.date(2026, 11, 26)
    assert not is_dark(spans, at(12, day=26))


@pytest.mark.parametrize("when, dark", [(at(20, 59), False), (at(21), True), (at(5, 59), True), (at(6), False)])
def test_without_a_place_the_slideshow_night_hours_decide(household, when, dark):
    assert is_dark(light_spans(household, when, *NIGHT), when) is dark


def test_hub_page_carries_the_theme_and_spans(signed_in):
    page = signed_in.get(reverse("hub:home")).content.decode()
    assert 'data-theme="' in page and 'data-light="[[' in page
