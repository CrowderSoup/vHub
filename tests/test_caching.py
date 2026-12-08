"""Outside data is cached parsed and refreshed behind the screens."""

from unittest import mock

import pytest
from django.core.cache import cache
from django.test import RequestFactory
from django.urls import reverse

from apps.calendars import agenda as agenda_mod
from apps.calendars.models import CalendarSource
from apps.hub import background, live
from apps.hub import weather as weather_mod
from apps.photos.models import SlideshowConfig
from apps.photos.store import VUploadStore
from observability import profiling
from tests.test_calendar_live import ICS, NOW
from tests.test_settings import FORECAST, _response

URL = "https://example.test/a.ics"


@pytest.fixture
def feed(monkeypatch):
    """A feed whose body the test can change; counts fetches and parses."""
    state = {"body": ICS, "fetches": 0, "parses": 0, "fail": False}
    parse = agenda_mod.events_between

    def fetch(url):
        state["fetches"] += 1
        if state["fail"]:
            raise OSError("down")
        return state["body"]

    def counted_parse(*args):
        state["parses"] += 1
        return parse(*args)

    monkeypatch.setattr(agenda_mod, "fetch_url", fetch)
    monkeypatch.setattr(agenda_mod, "events_between", counted_parse)
    return state


@pytest.fixture
def source(household):
    return CalendarSource.objects.create(household=household, name="Family", url=URL)


def _titles(agenda):
    return [e.title for d in agenda.days for e in d.events]


def _make_stale(household, url=URL):
    key = agenda_mod._key(url, household.tz)
    cache.set(key, {**cache.get(key), "fresh_until": 0})


def test_a_cold_cache_fetches_and_parses_once(household, source, feed, background_jobs):
    titles = _titles(agenda_mod.agenda_for(household, now=NOW))
    assert "Dentist" in titles
    assert (feed["fetches"], feed["parses"]) == (1, 1)
    assert not background_jobs


def test_a_cache_hit_neither_fetches_nor_parses(household, source, feed, background_jobs):
    first = _titles(agenda_mod.agenda_for(household, now=NOW))
    with mock.patch("icalendar.Calendar.from_ical", side_effect=AssertionError("parsed")):
        again = _titles(agenda_mod.agenda_for(household, now=NOW))
        # Another range inside the cached window: still no parse.
        agenda_mod.agenda_for(household, now=NOW, days=14)
    assert again == first
    assert (feed["fetches"], feed["parses"]) == (1, 1)
    assert not background_jobs


def test_a_stale_copy_is_served_while_it_refreshes(household, source, feed, background_jobs):
    agenda_mod.agenda_for(household, now=NOW)
    _make_stale(household)
    feed["body"] = ICS.replace(b"SUMMARY:Dentist", b"SUMMARY:Orthodontist")

    titles = _titles(agenda_mod.agenda_for(household, now=NOW))
    agenda_mod.agenda_for(household, now=NOW)
    # The old events at once, nothing fetched yet, and one refresh queued (not two).
    assert "Dentist" in titles and feed["fetches"] == 1
    assert len(background_jobs) == 1

    background_jobs.run()
    assert feed["fetches"] == 2
    assert "Orthodontist" in _titles(agenda_mod.agenda_for(household, now=NOW))
    assert not background_jobs  # fresh again


def test_a_failed_refresh_keeps_the_last_events(household, source, feed, background_jobs):
    agenda_mod.agenda_for(household, now=NOW)
    _make_stale(household)
    feed["fail"] = True
    agenda_mod.agenda_for(household, now=NOW)
    background_jobs.run()
    agenda = agenda_mod.agenda_for(household, now=NOW)
    assert "Dentist" in _titles(agenda) and agenda.errors == 0
    assert not background_jobs  # tried again after FAIL_TTL, not on every screen


def test_a_feed_that_never_loaded_counts_as_an_error_for_a_while(household, source, feed, background_jobs):
    feed["fail"] = True
    assert agenda_mod.agenda_for(household, now=NOW).errors == 1
    assert agenda_mod.agenda_for(household, now=NOW).errors == 1
    assert feed["fetches"] == 1


def test_the_fingerprint_never_parses(household, adult, source, feed, background_jobs):
    with mock.patch("icalendar.Calendar.from_ical", side_effect=AssertionError("parsed")):
        cold = live.compute_fingerprint(household)
    # Cold: the feed is left out and loaded in the background instead.
    assert (feed["fetches"], feed["parses"]) == (0, 0)
    assert len(background_jobs) == 1
    background_jobs.run()
    assert feed["parses"] == 1

    with mock.patch("icalendar.Calendar.from_ical", side_effect=AssertionError("parsed")):
        warm = live.compute_fingerprint(household)
        assert live.compute_fingerprint(household) == warm
    assert warm != cold  # the calendar is in it now
    assert feed["parses"] == 1


def test_background_refresh_runs_a_key_once_at_a_time(background_jobs):
    calls = []
    assert background.refresh("k", calls.append, 1)
    assert not background.refresh("k", calls.append, 2)
    background_jobs.run()
    assert calls == [1]
    assert background.refresh("k", calls.append, 3)  # finished, so it may run again


def _place(household):
    household.latitude, household.longitude = 39.74, -104.99
    household.save()


def test_stale_weather_is_shown_while_it_refreshes(household, background_jobs):
    _place(household)
    with mock.patch.object(weather_mod.requests, "get", return_value=_response(FORECAST)) as get:
        assert weather_mod.weather_for(household).temp == 41
        assert get.call_count == 1
        key = weather_mod.cache_key(household)
        cache.set(key, {**cache.get(key), "fresh_until": 0})
        warmer = {**FORECAST, "current": {**FORECAST["current"], "temperature_2m": 50}}
        get.return_value = _response(warmer)
        assert weather_mod.weather_for(household).temp == 41  # the old one, at once
        assert get.call_count == 1 and len(background_jobs) == 1
        background_jobs.run()
        assert weather_mod.weather_for(household).temp == 50


def test_a_failed_weather_refresh_keeps_the_last_forecast(household, background_jobs):
    _place(household)
    with mock.patch.object(weather_mod.requests, "get", return_value=_response(FORECAST)) as get:
        weather_mod.weather_for(household)
        key = weather_mod.cache_key(household)
        cache.set(key, {**cache.get(key), "fresh_until": 0})
        get.side_effect = weather_mod.requests.ConnectionError("down")
        weather_mod.weather_for(household)
        background_jobs.run()
        assert weather_mod.weather_for(household).temp == 41
        assert not background_jobs


def test_idle_loads_the_slideshow_config_once(signed_in, household, daytime):
    with mock.patch.object(SlideshowConfig, "for_household", wraps=SlideshowConfig.for_household) as load:
        assert signed_in.get(reverse("hub:idle")).status_code == 200
    assert load.call_count == 1


@pytest.mark.parametrize("path", ["/hub/", "/hub/day/3/", "/hub/idle/", "/photos/12.webp"])
def test_wall_clock_endpoints_match_route_names(path):
    assert profiling.route_name(RequestFactory().get(path)) in profiling.WALL_CLOCK_ENDPOINTS


def test_vupload_open_streams():
    store = VUploadStore("http://vupload:8080", "key")
    store._call = mock.Mock(return_value={"url": "https://spaces/get"})
    upstream = mock.Mock(status_code=200, headers={"Content-Length": "6"})
    upstream.iter_content.return_value = iter([b"abc", b"def"])
    store.bare = mock.Mock()
    store.bare.get.return_value = upstream
    download = store.open("f1")
    assert store.bare.get.call_args.kwargs["stream"] is True
    assert download.length == 6 and list(download.chunks) == [b"abc", b"def"]
    download.close()
    upstream.close.assert_called_once()


def test_photos_are_streamed_with_a_length(signed_in, household, daytime):
    from apps.photos.models import SlideshowPhoto
    from conftest import make_image

    signed_in.post(reverse("photos:manage"), {"photos": [make_image("PNG", (300, 200))]})
    photo = SlideshowPhoto.objects.get()
    resp = signed_in.get(reverse("photos:image", args=[photo.pk]))
    assert resp.streaming
    body = b"".join(resp)  # an async iterator: the test client collects it
    assert int(resp["Content-Length"]) == len(body) == photo.size
