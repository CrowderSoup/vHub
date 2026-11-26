"""Today's and tomorrow's events from a household's iCal feeds.

Each feed is fetched at most every FEED_TTL seconds (Django's cache) and
expanded with recurring_ical_events, so repeating events and their
exceptions come out as plain occurrences. A feed that can't be fetched or
parsed is counted, not shown, and never breaks the hub.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
from dataclasses import dataclass

import icalendar
import recurring_ical_events
import requests
from django.core.cache import cache
from django.utils import timezone

from .models import CalendarSource

log = logging.getLogger(__name__)

FEED_TTL = 10 * 60
FEED_TIMEOUT = 10
MAX_FEED_BYTES = 10 * 1024 * 1024
EVERYONE_COLOR = "#6E7A86"


@dataclass
class Event:
    title: str
    start: dt.datetime  # aware, in the household's time zone
    end: dt.datetime
    all_day: bool
    color: str
    who: str
    is_past: bool = False


@dataclass
class Day:
    label: str
    date: dt.date
    events: list[Event]
    is_today: bool = False
    is_past: bool = False


@dataclass
class Agenda:
    has_sources: bool
    days: list[Day]
    errors: int


def fetch_url(url: str) -> bytes:
    url = "https://" + url[len("webcal://"):] if url.startswith("webcal://") else url
    resp = requests.get(url, timeout=FEED_TIMEOUT, stream=True, headers={"User-Agent": "vHub calendar"})
    resp.raise_for_status()
    data = b""
    for chunk in resp.iter_content(65536):
        data += chunk
        if len(data) > MAX_FEED_BYTES:
            raise ValueError("feed too large")
    return data


def feed(source: CalendarSource) -> bytes:
    key = "ics:" + hashlib.sha256(source.url.encode()).hexdigest()
    data = cache.get(key)
    if data is None:
        data = fetch_url(source.url)
        cache.set(key, data, FEED_TTL)
    return data


def _as_datetime(value, tz) -> tuple[dt.datetime, bool]:
    if isinstance(value, dt.datetime):
        if timezone.is_naive(value):
            value = value.replace(tzinfo=tz)
        return value.astimezone(tz), False
    return dt.datetime.combine(value, dt.time.min, tzinfo=tz), True


def events_between(data: bytes, start: dt.datetime, end: dt.datetime, tz) -> list[tuple]:
    cal = icalendar.Calendar.from_ical(data)
    out = []
    for comp in recurring_ical_events.of(cal).between(start, end):
        if str(comp.get("STATUS", "")).upper() == "CANCELLED":
            continue
        s, all_day = _as_datetime(comp.decoded("DTSTART"), tz)
        if "DTEND" in comp:
            e, _ = _as_datetime(comp.decoded("DTEND"), tz)
        elif "DURATION" in comp:
            e = s + comp.decoded("DURATION")
        else:
            e = s + (dt.timedelta(days=1) if all_day else dt.timedelta(0))
        out.append((str(comp.get("SUMMARY", "")).strip() or "(no title)", s, e, all_day))
    return out


def agenda_for(household, now=None, days=2, start_date: dt.date | None = None) -> Agenda:
    """`days` days of events from start_date (default today), each day's
    sorted all-day first, then by start."""
    sources = list(CalendarSource.objects.filter(household=household).select_related("member"))
    tz = household.tz
    now = (now or timezone.now()).astimezone(tz)
    today = now.date()
    first = start_date or today
    start = dt.datetime.combine(first, dt.time.min, tzinfo=tz)
    end = start + dt.timedelta(days=days)
    by_day: dict[dt.date, list[Event]] = {first + dt.timedelta(days=i): [] for i in range(days)}
    errors = 0
    for source in sources:
        try:
            found = events_between(feed(source), start, end, tz)
        except Exception as exc:  # a bad feed is reported, never fatal
            errors += 1
            log.warning("calendar %s unavailable: %s", source.pk, type(exc).__name__)
            continue
        color = source.member.color if source.member else EVERYONE_COLOR
        who = source.member.display_name if source.member else ""
        for title, s, e, all_day in found:
            for date in by_day:
                day_start = dt.datetime.combine(date, dt.time.min, tzinfo=tz)
                if s < day_start + dt.timedelta(days=1) and e > day_start or (s == e and s.date() == date):
                    by_day[date].append(Event(title, s, e, all_day, color, who, is_past=(not all_day and e <= now)))
    out = []
    for date, events in by_day.items():
        events.sort(key=lambda ev: (not ev.all_day, ev.start, ev.title))
        if date == today:
            label = "Today"
        elif date == today + dt.timedelta(days=1):
            label = "Tomorrow"
        else:
            label = f"{date:%A}"
        if date < today:
            for ev in events:
                ev.is_past = True
        out.append(Day(label, date, events, is_today=date == today, is_past=date < today))
    return Agenda(bool(sources), out, errors)
