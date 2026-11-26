import asyncio
import datetime as dt
import zoneinfo

import pytest
from django.core.cache import cache
from django.urls import reverse

from apps.calendars import agenda as agenda_mod
from apps.calendars.models import CalendarSource
from apps.devices import pairing
from apps.devices.models import HubDevice
from apps.hub import live

DENVER = zoneinfo.ZoneInfo("America/Denver")
NOW = dt.datetime(2026, 11, 25, 18, 0, tzinfo=DENVER)

ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:1
DTSTART;TZID=America/Denver:20261125T090000
DTEND;TZID=America/Denver:20261125T100000
SUMMARY:Dentist
END:VEVENT
BEGIN:VEVENT
UID:2
DTSTART;TZID=America/Denver:20261111T190000
DTEND;TZID=America/Denver:20261111T200000
RRULE:FREQ=WEEKLY
SUMMARY:Choir
END:VEVENT
BEGIN:VEVENT
UID:3
DTSTART;VALUE=DATE:20261126
DTEND;VALUE=DATE:20261127
SUMMARY:Thanksgiving
END:VEVENT
BEGIN:VEVENT
UID:4
DTSTART:20261126T150000Z
DTEND:20261126T160000Z
SUMMARY:Call (UTC)
END:VEVENT
BEGIN:VEVENT
UID:5
DTSTART;TZID=America/Denver:20261125T200000
DTEND;TZID=America/Denver:20261125T210000
STATUS:CANCELLED
SUMMARY:Cancelled thing
END:VEVENT
END:VCALENDAR
"""


@pytest.fixture
def feed(monkeypatch):
    calls = []

    def fake(url):
        calls.append(url)
        if "broken" in url:
            raise OSError("down")
        return ICS

    monkeypatch.setattr(agenda_mod, "fetch_url", fake)
    return calls


def test_agenda_today_and_tomorrow(household, adult, feed):
    rosa = household.members.get(display_name="Rosa")
    CalendarSource.objects.create(household=household, name="Family", url="https://example.test/a.ics")
    CalendarSource.objects.create(household=household, name="Rosa", url="https://example.test/r.ics", member=rosa)
    CalendarSource.objects.create(household=household, name="Broken", url="https://example.test/broken.ics")
    agenda = agenda_mod.agenda_for(household, now=NOW)
    assert agenda.has_sources and agenda.errors == 1
    today, tomorrow = agenda.days
    assert today.label == "Today" and tomorrow.label == "Tomorrow"
    titles = [e.title for e in today.events]
    # Each feed's events once per feed; recurring Choir comes out on its weekday; cancelled is gone.
    assert titles.count("Dentist") == 2 and titles.count("Choir") == 2 and "Cancelled thing" not in titles
    dentist = next(e for e in today.events if e.title == "Dentist")
    assert dentist.is_past and dentist.start.hour == 9
    choir = next(e for e in today.events if e.title == "Choir" and e.who == "Rosa")
    assert choir.color == rosa.color and not choir.is_past
    tom = [e.title for e in tomorrow.events]
    # All-day first; the UTC event shows in Denver time (8 am).
    assert tom[0] == "Thanksgiving"
    call = next(e for e in tomorrow.events if e.title == "Call (UTC)")
    assert call.start.hour == 8 and call.start.tzinfo == DENVER
    # The all-day event doesn't spill into the day after (DTEND is exclusive).
    assert "Thanksgiving" not in titles


def test_feeds_are_cached(household, feed):
    CalendarSource.objects.create(household=household, name="Family", url="https://example.test/a.ics")
    agenda_mod.agenda_for(household, now=NOW)
    agenda_mod.agenda_for(household, now=NOW)
    assert len(feed) == 1


def test_home_shows_the_calendar(signed_in, household, feed):
    html = signed_in.get("/hub/").content.decode()
    assert "No calendars yet" in html
    CalendarSource.objects.create(household=household, name="Family", url="https://example.test/a.ics")
    html = signed_in.get("/hub/").content.decode()
    assert "Today" in html and "Tomorrow" in html


def test_admin_adds_and_removes_calendars(signed_in, household):
    resp = signed_in.post(reverse("household"), {"op": "add_calendar", "name": "Family", "url": "webcal://example.test/x.ics", "member": ""})
    assert resp.status_code == 302
    cal = CalendarSource.objects.get()
    assert cal.url == "https://example.test/x.ics" and cal.member is None
    page = signed_in.get(reverse("household")).content.decode()
    assert "example.test/…" in page and "x.ics" not in page  # the secret address isn't shown
    signed_in.post(reverse("household"), {"op": "add_calendar", "name": "Bad", "url": "http://example.test/x.ics"})
    assert CalendarSource.objects.count() == 1  # https only
    signed_in.post(reverse("household"), {"op": "remove_calendar", "calendar": cal.pk})
    assert not CalendarSource.objects.exists()


def test_fingerprint_moves_when_a_list_changes(household, adult):
    before = live.compute_fingerprint(household)
    assert live.compute_fingerprint(household) == before
    from apps.sources import get_source

    get_source().add_to_list(household, "aaaaaaaa-0000-4000-8000-000000000001", "Pickles")
    assert live.compute_fingerprint(household) != before
    cache.clear()
    assert live.fingerprint(household) == live.fingerprint(household)


@pytest.mark.django_db(transaction=True)
def test_events_stream(household, monkeypatch):
    from django.test import AsyncClient

    HubDevice.objects.create(household=household, name="K", token_hash=pairing.hash_secret("tok"))
    monkeypatch.setattr(live, "CHECK_SECONDS", 0)
    seq = iter(["a", "a", "b"])
    monkeypatch.setattr(live, "fingerprint", lambda h: next(seq))

    async def first_chunks():
        client = AsyncClient()
        client.cookies[pairing.COOKIE] = "tok"
        resp = await client.get("/hub/events")
        assert resp["Content-Type"] == "text/event-stream"
        chunks = []
        async for chunk in resp.streaming_content:
            chunks.append(chunk.decode() if isinstance(chunk, bytes) else chunk)
            if len(chunks) == 3:
                break
        return chunks

    chunks = asyncio.run(first_chunks())
    assert chunks[0].startswith("retry:")
    assert chunks[1].startswith(":")  # no change: a keep-alive
    assert chunks[2] == "event: changed\ndata: 1\n\n"


def test_events_need_access(client, db):
    assert client.get("/hub/events").status_code == 302


def test_clock_uses_the_household_time_zone(signed_in):
    html = signed_in.get("/hub/").content.decode()
    assert 'data-tz="America/Denver"' in html
    assert 'data-events="/hub/events"' in html
