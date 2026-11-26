"""Light or dark for the hub screens: dark from the end of dusk (civil
twilight, the sun 6° below the horizon) until dawn at the household's place
(set with the weather town). Without a place, the slideshow's night hours
stand in.

The page gets the light spans for today and tomorrow and switches itself
(static/hub/hub.js), so it doesn't wait for a reload.
"""

from __future__ import annotations

import datetime as dt

from astral import Observer
from astral.sun import dawn, dusk

DEPRESSION = 6  # civil twilight: properly dark after this, not just sunset


def light_spans(household, now: dt.datetime, night_start: dt.time, night_end: dt.time) -> list[tuple[dt.datetime, dt.datetime]]:
    """(start, end) of daylight for the household's today and tomorrow, as
    aware datetimes."""
    tz = household.tz
    today = now.astimezone(tz).date()
    days = [today, today + dt.timedelta(days=1)]
    if household.latitude is not None and household.longitude is not None:
        observer = Observer(latitude=household.latitude, longitude=household.longitude)
        try:
            return [
                (dawn(observer, d, tzinfo=tz, depression=DEPRESSION), dusk(observer, d, tzinfo=tz, depression=DEPRESSION))
                for d in days
            ]
        except ValueError:
            pass  # No dusk that day (far north in summer): use the fixed hours.
    if night_start == night_end:
        return [(dt.datetime.combine(d, dt.time.min, tz), dt.datetime.combine(d + dt.timedelta(days=1), dt.time.min, tz)) for d in days]
    at = lambda d, t: dt.datetime.combine(d, t, tz)  # noqa: E731
    if night_end < night_start:  # overnight, e.g. 21:00-06:00
        return [(at(d, night_end), at(d, night_start)) for d in days]
    spans = []  # within one day, e.g. 01:00-05:00
    for d in days:
        spans += [(at(d, dt.time.min), at(d, night_start)), (at(d, night_end), at(d + dt.timedelta(days=1), dt.time.min))]
    return spans


def is_dark(spans, now: dt.datetime) -> bool:
    return not any(start <= now < end for start, end in spans)
