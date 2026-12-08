"""Today's and tomorrow's events from a household's iCal feeds.

Each feed is fetched and parsed at most every FEED_TTL seconds, and what's
cached (Django's cache) is the parsed result: its events from a week back to
eight weeks ahead, expanded with recurring_ical_events so repeating events
and their exceptions come out as plain occurrences. A screen filters those,
it never parses. Once FEED_TTL is up the cached events are still served while
apps.hub.background fetches the feed again, so only a cold cache (a new
feed, a restart) waits on the feed's server. A feed that can't be fetched or
parsed is counted, not shown, never breaks the hub, and is tried again after
FAIL_TTL; a failed refresh keeps the last good events.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import time
from dataclasses import dataclass

import icalendar
import recurring_ical_events
import requests
from django.core.cache import cache
from django.utils import timezone

from .models import CalendarSource

log = logging.getLogger(__name__)

FEED_TTL = 10 * 60
FAIL_TTL = 2 * 60
# How long parsed events are kept (and served stale) if no screen asks again.
KEEP_TTL = 24 * 60 * 60
# The span parsed events cover, around today: the week view goes 4 weeks
# ahead and shows 14 days.
WINDOW_BEFORE = dt.timedelta(days=7)
WINDOW_AFTER = dt.timedelta(weeks=8)
FEED_TIMEOUT = 10
MAX_FEED_BYTES = 10 * 1024 * 1024
# Caps RRULE expansion (e.g. FREQ=MINUTELY over a 9-week window) so one feed
# can't bloat the in-memory parsed-event cache.
MAX_EVENTS = 5_000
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


class FeedUnavailable(Exception):
    pass


def _key(url: str, tz) -> str:
    return f"ics-events:{hashlib.sha256(url.encode()).hexdigest()}:{tz}"


def _window(tz, start: dt.datetime, end: dt.datetime) -> tuple[dt.datetime, dt.datetime]:
    """What to parse for a screen asking for start..end: the usual span around
    today, or the same span around start for a range outside it."""
    today = dt.datetime.combine(timezone.now().astimezone(tz).date(), dt.time.min, tzinfo=tz)
    lo, hi = today - WINDOW_BEFORE, today + WINDOW_AFTER
    if start < lo or end > hi:
        return start - WINDOW_BEFORE, max(end, start + WINDOW_AFTER)
    return lo, hi


def _covers(entry: dict | None, start: dt.datetime, end: dt.datetime) -> bool:
    return entry is not None and entry["window"][0] <= start and end <= entry["window"][1]


def _overlaps(s: dt.datetime, e: dt.datetime, start: dt.datetime, end: dt.datetime) -> bool:
    return s < end and e > start or (s == e and start <= s < end)


def load_feed(url: str, tz, window: tuple[dt.datetime, dt.datetime]) -> dict:
    """Fetch and parse a feed now, and cache its events. On failure the last
    good events stay until their original KEEP_TTL runs out (with FAIL_TTL
    backoff before trying again), else the failure is cached."""
    key = _key(url, tz)
    now = time.time()
    try:
        events = events_between(fetch_url(url), window[0], window[1], tz)
    except Exception as exc:
        log.warning("calendar feed %s unavailable: %s", key[11:23], type(exc).__name__)
        old = cache.get(key)
        keep_until = old.get("keep_until", 0) if old is not None else 0
        if old is not None and old["events"] is not None and now < keep_until:
            entry = {**old, "fresh_until": now + FAIL_TTL, "failed_until": now + FAIL_TTL}
            ttl = max(1, int(keep_until - now))
        else:
            entry = {
                "window": window,
                "events": None,
                "fresh_until": now + FAIL_TTL,
                "failed_until": now + FAIL_TTL,
                "keep_until": 0,
            }
            ttl = FAIL_TTL
    else:
        entry = {
            "window": window,
            "events": events,
            "fresh_until": now + FEED_TTL,
            "failed_until": 0,
            "keep_until": now + KEEP_TTL,
        }
        ttl = KEEP_TTL
    cache.set(key, entry, ttl)
    return entry


def source_events(source: CalendarSource, tz, start: dt.datetime, end: dt.datetime, cached_only=False):
    """A source's (title, start, end, all_day) between start and end, from the
    parsed cache. A cold cache fetches and parses here, unless cached_only,
    which returns None instead. A stale one is served and refreshed in the
    background. Raises FeedUnavailable if the feed couldn't be had."""
    from apps.hub import background

    key = _key(source.url, tz)
    now = time.time()
    entry = cache.get(key)
    if entry is not None and entry["events"] is not None and now >= entry.get("keep_until", float("inf")):
        entry = None
    if not _covers(entry, start, end):
        if cached_only:
            if entry is None or now >= entry.get("failed_until", 0):
                background.refresh(key, load_feed, source.url, tz, _window(tz, start, end))
            return None
        if entry is not None and now < entry.get("failed_until", 0):
            raise FeedUnavailable(source.pk)
        entry = background.run_once(key, load_feed, source.url, tz, _window(tz, start, end))
        if not _covers(entry, start, end) and time.time() >= entry.get("failed_until", 0):
            # Joined an in-flight load for another range; fetch the one we need.
            entry = background.run_once(key, load_feed, source.url, tz, _window(tz, start, end))
        if not _covers(entry, start, end):
            raise FeedUnavailable(source.pk)
    elif now >= entry["fresh_until"]:
        background.refresh(key, load_feed, source.url, tz, _window(tz, start, end))
    if entry["events"] is None:
        raise FeedUnavailable(source.pk)
    return [ev for ev in entry["events"] if _overlaps(ev[1], ev[2], start, end)]


def _as_datetime(value, tz) -> tuple[dt.datetime, bool]:
    if isinstance(value, dt.datetime):
        if timezone.is_naive(value):
            value = value.replace(tzinfo=tz)
        return value.astimezone(tz), False
    return dt.datetime.combine(value, dt.time.min, tzinfo=tz), True


def events_between(data: bytes, start: dt.datetime, end: dt.datetime, tz) -> list[tuple]:
    cal = icalendar.Calendar.from_ical(data)
    # after() yields lazily by start time; a 2-day slack covers UTC vs local
    # all-day ordering near `end` without materialising an entire RRULE bomb.
    cutoff = end + dt.timedelta(days=2)
    out = []
    seen = 0
    for comp in recurring_ical_events.of(cal).after(start):
        s, all_day = _as_datetime(comp.decoded("DTSTART"), tz)
        if s >= cutoff:
            break
        seen += 1
        if seen > MAX_EVENTS:
            raise ValueError("too many events")
        if str(comp.get("STATUS", "")).upper() == "CANCELLED":
            continue
        if "DTEND" in comp:
            e, _ = _as_datetime(comp.decoded("DTEND"), tz)
        elif "DURATION" in comp:
            e = s + comp.decoded("DURATION")
        else:
            e = s + (dt.timedelta(days=1) if all_day else dt.timedelta(0))
        if _overlaps(s, e, start, end):
            out.append((str(comp.get("SUMMARY", "")).strip() or "(no title)", s, e, all_day))
    return out


def agenda_for(household, now=None, days=2, start_date: dt.date | None = None, cached_only=False) -> Agenda:
    """`days` days of events from start_date (default today), each day's
    sorted all-day first, then by start. cached_only never fetches or
    parses: a feed not cached yet is left out (and fetched in the background)."""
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
            found = source_events(source, tz, start, end, cached_only=cached_only)
        except FeedUnavailable:
            # Already logged once when load_feed failed.
            errors += 1
            continue
        except Exception as exc:  # a bad feed is reported, never fatal
            errors += 1
            log.warning("calendar %s unavailable: %s", source.pk, type(exc).__name__)
            continue
        if found is None:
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
