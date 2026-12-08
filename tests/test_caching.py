"""Outside data is cached parsed and refreshed behind the screens."""

import asyncio
import datetime as dt
import logging
import threading
import time
from unittest import mock

import pytest
from django.core.cache import cache
from django.http import StreamingHttpResponse
from django.test import RequestFactory
from django.urls import reverse

from apps.calendars import agenda as agenda_mod
from apps.calendars.models import CalendarSource
from apps.hub import background, live
from apps.hub import weather as weather_mod
from apps.photos import views as photo_views
from apps.photos.models import SlideshowConfig
from apps.photos.store import Download, VUploadStore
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


def _collect_stream(resp) -> bytes:
    async def read_all():
        return b"".join([chunk async for chunk in resp.streaming_content])

    try:
        return asyncio.run(read_all())
    finally:
        resp.close()


def test_photos_are_streamed_with_a_length(signed_in, household, daytime):
    from apps.photos.models import SlideshowPhoto
    from conftest import make_image

    signed_in.post(reverse("photos:manage"), {"photos": [make_image("PNG", (300, 200))]})
    photo = SlideshowPhoto.objects.get()
    resp = signed_in.get(reverse("photos:image", args=[photo.pk]))
    assert resp.streaming
    body = _collect_stream(resp)
    assert int(resp["Content-Length"]) == len(body) == photo.size


def test_stale_calendar_expires_after_keep_ttl(household, source, feed, background_jobs, monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(agenda_mod.time, "time", lambda: clock[0])
    agenda_mod.agenda_for(household, now=NOW)
    key = agenda_mod._key(URL, household.tz)
    keep_until = cache.get(key)["keep_until"]

    # Failed refresh past FEED_TTL keeps old events without extending keep_until.
    feed["fail"] = True
    clock[0] += agenda_mod.FEED_TTL + 1
    agenda_mod.agenda_for(household, now=NOW)
    background_jobs.run()
    assert cache.get(key)["keep_until"] == keep_until
    assert "Dentist" in _titles(agenda_mod.agenda_for(household, now=NOW))

    # Past KEEP_TTL from the last success: stale events are dropped.
    clock[0] = keep_until + 1
    agenda = agenda_mod.agenda_for(household, now=NOW)
    assert agenda.errors == 1 and _titles(agenda) == []


def test_stale_weather_expires_after_keep_ttl(household, background_jobs, monkeypatch):
    _place(household)
    clock = [1_000_000.0]
    monkeypatch.setattr(weather_mod.time, "time", lambda: clock[0])
    with mock.patch.object(weather_mod.requests, "get", return_value=_response(FORECAST)) as get:
        assert weather_mod.weather_for(household).temp == 41
        key = weather_mod.cache_key(household)
        keep_until = cache.get(key)["keep_until"]

        get.side_effect = weather_mod.requests.ConnectionError("down")
        clock[0] += weather_mod.FRESH_TTL + 1
        weather_mod.weather_for(household)
        background_jobs.run()
        assert cache.get(key)["keep_until"] == keep_until
        assert weather_mod.weather_for(household).temp == 41

        # Past KEEP_TTL from the last success: stale forecast is no longer served.
        clock[0] = keep_until + 1
        assert weather_mod.weather_for(household) is None


def test_out_of_window_failure_raises_unavailable_with_backoff(household, source, feed, background_jobs):
    agenda_mod.agenda_for(household, now=NOW)
    assert feed["fetches"] == 1

    feed["fail"] = True
    far_future = NOW + dt.timedelta(weeks=20)
    assert agenda_mod.agenda_for(household, now=far_future).errors == 1
    assert feed["fetches"] == 2
    # Backoff: a repeat request during FAIL_TTL doesn't hammer the feed again.
    assert agenda_mod.agenda_for(household, now=far_future).errors == 1
    assert feed["fetches"] == 2
    # The original cached window still serves its last good events.
    assert "Dentist" in _titles(agenda_mod.agenda_for(household, now=NOW))


def test_cached_only_refreshes_stale_and_out_of_window_entries(household, source, feed, background_jobs):
    agenda_mod.agenda_for(household, now=NOW)
    # Stale entry inside window triggers a background refresh.
    _make_stale(household)
    agenda_mod.agenda_for(household, now=NOW, cached_only=True)
    assert len(background_jobs) == 1
    background_jobs.run()

    # Out-of-window entry also triggers a background refresh (rather than stalling).
    far_future = NOW + dt.timedelta(weeks=20)
    agenda = agenda_mod.agenda_for(household, now=far_future, cached_only=True)
    assert agenda.errors == 0 and len(background_jobs) == 1
    background_jobs.run()
    assert feed["fetches"] == 3

    # When that refresh fails, failed_until backoff stops cached_only from re-queuing.
    feed["fail"] = True
    even_further = NOW + dt.timedelta(weeks=40)
    agenda_mod.agenda_for(household, now=even_further, cached_only=True)
    assert len(background_jobs) == 1
    background_jobs.run()
    agenda_mod.agenda_for(household, now=even_further, cached_only=True)
    assert not background_jobs


def test_cached_failure_does_not_spam_warnings(household, source, feed, background_jobs, caplog):
    feed["fail"] = True
    with caplog.at_level(logging.WARNING, logger="apps.calendars.agenda"):
        assert agenda_mod.agenda_for(household, now=NOW).errors == 1
        assert agenda_mod.agenda_for(household, now=NOW).errors == 1
        assert agenda_mod.agenda_for(household, now=NOW, cached_only=True).errors == 1
    assert len(caplog.records) == 1


def test_events_between_caps_rrule_expansion(household, source, feed, background_jobs, monkeypatch):
    monkeypatch.setattr(agenda_mod, "MAX_EVENTS", 20)
    bomb = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:bomb
DTSTART:20261125T000000Z
DTEND:20261125T000100Z
RRULE:FREQ=MINUTELY
SUMMARY:Spam
END:VEVENT
END:VCALENDAR
"""
    feed["body"] = bomb
    assert agenda_mod.agenda_for(household, now=NOW).errors == 1


def test_foreground_joins_inflight_background_refresh(monkeypatch):
    monkeypatch.setattr(background, "_inflight", {})
    started = threading.Event()
    release = threading.Event()
    calls = 0

    def slow_load():
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=5)
        return "fresh"

    # Run the background job on a real thread, then join it from the foreground.
    t = None

    def run_in_thread(job):
        nonlocal t
        t = threading.Thread(target=job)
        t.start()

    monkeypatch.setattr(background, "submit", run_in_thread)
    assert background.refresh("k", slow_load)
    assert started.wait(timeout=5)

    result = []
    fg = threading.Thread(target=lambda: result.append(background.run_once("k", slow_load)))
    fg.start()
    time.sleep(0.05)
    assert calls == 1  # foreground waited instead of starting a second load
    release.set()
    fg.join(timeout=5)
    t.join(timeout=5)
    assert result == ["fresh"] and calls == 1


def test_foreground_claims_queued_background_refresh(background_jobs):
    calls = []
    assert background.refresh("k", lambda: calls.append("bg") or "bg")
    assert len(background_jobs) == 1
    assert background.run_once("k", lambda: calls.append("fg") or "fg") == "fg"
    # Running the queued job afterwards is a no-op.
    background_jobs.run()
    assert calls == ["fg"]


def test_background_refresh_handles_pool_shutdown(household, monkeypatch):
    _place(household)
    monkeypatch.setattr(background, "_inflight", {})
    with mock.patch.object(background, "submit", side_effect=RuntimeError("cannot schedule new futures after shutdown")):
        assert background.refresh("k", lambda: None) is False
        assert "k" not in background._inflight

        # A stale weather read keeps serving its cached value during shutdown.
        key = weather_mod.cache_key(household)
        with mock.patch.object(weather_mod.requests, "get", return_value=_response(FORECAST)):
            assert weather_mod.weather_for(household).temp == 41
            cache.set(key, {**cache.get(key), "fresh_until": 0})
            assert weather_mod.weather_for(household).temp == 41


def test_background_job_closes_old_connections(monkeypatch):
    monkeypatch.setattr(background, "_inflight", {})
    done = threading.Event()
    threads = []

    def run_in_thread(job):
        t = threading.Thread(target=job)
        threads.append(t)
        t.start()

    monkeypatch.setattr(background, "submit", run_in_thread)
    with mock.patch.object(background, "close_old_connections") as close_db:
        assert background.refresh("k", done.set)
        assert done.wait(timeout=5)
        threads[0].join(timeout=5)
    close_db.assert_called_once()


def test_fingerprint_serializes_concurrent_checks_per_household(household, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    calls = 0

    def slow_fp(hh):
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=5)
        return "fp-1"

    monkeypatch.setattr(live, "compute_fingerprint", slow_fp)
    monkeypatch.setattr(live, "close_old_connections", lambda: None)
    results = []
    t1 = threading.Thread(target=lambda: results.append(live.fingerprint(household)))
    t2 = threading.Thread(target=lambda: results.append(live.fingerprint(household)))
    t1.start()
    assert started.wait(timeout=5)
    t2.start()
    time.sleep(0.05)
    assert calls == 1  # second thread waits on the household lock
    release.set()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert calls == 1 and results == ["fp-1", "fp-1"]


def test_vupload_open_drops_content_length_when_encoded():
    store = VUploadStore("http://vupload:8080", "key")
    store._call = mock.Mock(return_value={"url": "https://spaces/get"})
    upstream = mock.Mock(status_code=200, headers={"Content-Length": "6", "Content-Encoding": "gzip"})
    upstream.iter_content.return_value = iter([b"uncompressed-bytes"])
    store.bare = mock.Mock()
    store.bare.get.return_value = upstream
    download = store.open("f1")
    assert store.bare.get.call_args.kwargs["headers"] == {"Accept-Encoding": "identity"}
    assert download.length is None
    download.close()
    upstream.close.assert_called_once()


def test_photo_stream_closes_when_never_iterated(db):
    closed = mock.Mock()
    download = Download(iter([b"abc"]), 3, closed)
    resp = StreamingHttpResponse(photo_views._body(download), content_type="image/webp")
    resp.close()
    resp.close()
    closed.assert_called_once()


def test_photo_stream_defers_close_until_inflight_read_finishes():
    in_read = threading.Event()
    release = threading.Event()
    events = []

    def chunks():
        events.append("read-start")
        in_read.set()
        release.wait(timeout=5)
        events.append("read-end")
        yield b"chunk"

    def close():
        events.append("close")

    stream = photo_views._body(Download(chunks(), 5, close))

    async def disconnect_mid_read():
        ait = aiter(stream)
        task = asyncio.create_task(anext(ait))
        await asyncio.to_thread(in_read.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await ait.aclose()
        # close() was called from the event loop, but deferred while read is active.
        assert "close" not in events
        release.set()

    asyncio.run(disconnect_mid_read())
    # Give the worker thread a moment to exit next() and run the deferred close.
    deadline = time.monotonic() + 5
    while "close" not in events and time.monotonic() < deadline:
        time.sleep(0.01)
    assert events == ["read-start", "read-end", "close"]
