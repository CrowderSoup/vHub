"""Weather for the hub bar, from Open-Meteo (no key, https://open-meteo.com).

Only the household's coordinates go out (set on the Hub settings page). A
forecast is fresh for 15 minutes, a failure for 5. After that the last
answer is still shown while apps.hub.background asks again, so a screen only
waits on Open-Meteo when nothing is cached (a new place, a restart).
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from dataclasses import dataclass

import requests
from django.core.cache import cache

log = logging.getLogger(__name__)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
TIMEOUT = 4
FRESH_TTL = 15 * 60
FAIL_TTL = 5 * 60
# How long the last forecast is kept to show while a refresh runs.
KEEP_TTL = 6 * 60 * 60

# WMO weather codes → (day icon, night icon, words). MOON is swapped for
# tonight's phase.
MOON = "moon"
_CODES = [
    ((0,), "☀️", MOON, "Clear"),
    ((1, 2), "🌤️", MOON, "Partly cloudy"),
    ((3,), "☁️", "☁️", "Cloudy"),
    ((45, 48), "🌫️", "🌫️", "Fog"),
    ((51, 53, 55, 56, 57), "🌦️", "🌧️", "Drizzle"),
    ((61, 63, 65, 66, 67), "🌧️", "🌧️", "Rain"),
    ((71, 73, 75, 77), "🌨️", "🌨️", "Snow"),
    ((80, 81, 82), "🌦️", "🌧️", "Showers"),
    ((85, 86), "🌨️", "🌨️", "Snow showers"),
    ((95, 96, 99), "⛈️", "⛈️", "Thunderstorms"),
]


# A new moon (2000-01-06 18:14 UTC) and the mean synodic month: good to
# within about a day, plenty for eight pictures.
_NEW_MOON = dt.datetime(2000, 1, 6, 18, 14, tzinfo=dt.UTC)
_SYNODIC_DAYS = 29.530588853
# New, waxing crescent, first quarter, waxing gibbous, full, waning gibbous,
# last quarter, waning crescent, as seen from the northern hemisphere.
_PHASES = ["🌑", "🌒", "🌓", "🌔", "🌕", "🌖", "🌗", "🌘"]


def moon_phase(when: dt.datetime | None = None, latitude: float | None = None) -> str:
    """The moon's phase as an emoji. South of the equator the lit side is
    on the left, so the waxing and waning pictures swap."""
    when = when or dt.datetime.now(dt.UTC)
    age = ((when - _NEW_MOON).total_seconds() / 86400) % _SYNODIC_DAYS
    phase = _PHASES[round(age / _SYNODIC_DAYS * 8) % 8]
    if latitude is not None and latitude < 0:
        phase = _PHASES[-_PHASES.index(phase)]
    return phase


def describe(code: int, is_day: bool = True, latitude: float | None = None) -> tuple[str, str]:
    for codes, day, night, words in _CODES:
        if code in codes:
            icon = day if is_day else night
            return (moon_phase(latitude=latitude) if icon == MOON else icon), words
    return "🌡️", ""


@dataclass
class Weather:
    temp: int
    high: int
    low: int
    icon: str
    words: str
    unit: str  # "F" or "C"


def _fetch(lat: float, lon: float, timezone: str, fahrenheit: bool) -> Weather:
    params = {
        "latitude": round(lat, 3),
        "longitude": round(lon, 3),
        "current": "temperature_2m,weather_code,is_day",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min",
        "temperature_unit": "fahrenheit" if fahrenheit else "celsius",
        "timezone": timezone,
        "forecast_days": 1,
    }
    resp = requests.get(FORECAST_URL, params=params, timeout=TIMEOUT)
    resp.raise_for_status()
    data = resp.json()
    current, daily = data["current"], data["daily"]
    icon, words = describe(int(current["weather_code"]), bool(current.get("is_day", 1)), lat)
    return Weather(
        temp=round(current["temperature_2m"]),
        high=round(daily["temperature_2m_max"][0]),
        low=round(daily["temperature_2m_min"][0]),
        icon=icon,
        words=words,
        unit="F" if fahrenheit else "C",
    )


def _load(key: str, lat: float, lon: float, tz: str, fahrenheit: bool) -> Weather | None:
    """Ask Open-Meteo now and cache the answer. A failure keeps the last
    forecast until its original KEEP_TTL runs out (with FAIL_TTL backoff before
    trying again), else caches None."""
    now = time.time()
    try:
        found = _fetch(lat, lon, tz, fahrenheit)
    except (requests.RequestException, KeyError, IndexError, TypeError, ValueError) as exc:
        log.warning("weather unavailable: %s", exc)
        old = cache.get(key)
        keep_until = old.get("keep_until", 0) if old is not None else 0
        if old is not None and old["value"] is not None and now < keep_until:
            entry = {"value": old["value"], "fresh_until": now + FAIL_TTL, "keep_until": keep_until}
            ttl = max(1, int(keep_until - now))
        else:
            entry = {"value": None, "fresh_until": now + FAIL_TTL, "keep_until": 0}
            ttl = FAIL_TTL
        cache.set(key, entry, ttl)
        return entry["value"]
    cache.set(key, {"value": found, "fresh_until": now + FRESH_TTL, "keep_until": now + KEEP_TTL}, KEEP_TTL)
    return found


def cache_key(household) -> str:
    return f"weather:{household.latitude:.3f}:{household.longitude:.3f}:{household.timezone}:{int(household.fahrenheit)}"


def weather_for(household) -> Weather | None:
    from . import background

    if household.latitude is None or household.longitude is None:
        return None
    key = cache_key(household)
    args = (key, household.latitude, household.longitude, household.timezone, household.fahrenheit)
    now = time.time()
    entry = cache.get(key)
    if entry is not None and entry["value"] is not None and now >= entry.get("keep_until", float("inf")):
        entry = None
    if entry is None:
        return background.run_once(key, _load, *args)
    if now >= entry["fresh_until"]:
        background.refresh(key, _load, *args)
    return entry["value"]


def find_places(query: str) -> list[dict]:
    """Up to five places matching a town name: [{name, label, latitude,
    longitude, timezone}]. Raises requests.RequestException."""
    query = " ".join(query.split())[:80]
    if len(query) < 2:
        return []
    resp = requests.get(GEOCODE_URL, params={"name": query, "count": 5, "language": "en", "format": "json"}, timeout=TIMEOUT)
    resp.raise_for_status()
    out = []
    for r in resp.json().get("results") or []:
        parts = [r.get("name"), r.get("admin1"), r.get("country_code") or r.get("country")]
        out.append(
            {
                "name": r.get("name", ""),
                "label": ", ".join(p for p in parts if p),
                "latitude": float(r["latitude"]),
                "longitude": float(r["longitude"]),
                "timezone": r.get("timezone", ""),
            }
        )
    return out
