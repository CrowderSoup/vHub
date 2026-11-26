"""Weather for the hub bar, from Open-Meteo (no key, https://open-meteo.com).

Only the household's coordinates go out (set on the Hub settings page). A
forecast is cached for 15 minutes; a failure is cached for 5, so a slow
Open-Meteo doesn't hold up every screen.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import requests
from django.core.cache import cache

log = logging.getLogger(__name__)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
TIMEOUT = 4

# WMO weather codes → (day icon, night icon, words).
_CODES = [
    ((0,), "☀️", "🌙", "Clear"),
    ((1, 2), "🌤️", "🌙", "Partly cloudy"),
    ((3,), "☁️", "☁️", "Cloudy"),
    ((45, 48), "🌫️", "🌫️", "Fog"),
    ((51, 53, 55, 56, 57), "🌦️", "🌧️", "Drizzle"),
    ((61, 63, 65, 66, 67), "🌧️", "🌧️", "Rain"),
    ((71, 73, 75, 77), "🌨️", "🌨️", "Snow"),
    ((80, 81, 82), "🌦️", "🌧️", "Showers"),
    ((85, 86), "🌨️", "🌨️", "Snow showers"),
    ((95, 96, 99), "⛈️", "⛈️", "Thunderstorms"),
]


def describe(code: int, is_day: bool = True) -> tuple[str, str]:
    for codes, day, night, words in _CODES:
        if code in codes:
            return (day if is_day else night), words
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
    icon, words = describe(int(current["weather_code"]), bool(current.get("is_day", 1)))
    return Weather(
        temp=round(current["temperature_2m"]),
        high=round(daily["temperature_2m_max"][0]),
        low=round(daily["temperature_2m_min"][0]),
        icon=icon,
        words=words,
        unit="F" if fahrenheit else "C",
    )


def weather_for(household) -> Weather | None:
    if household.latitude is None or household.longitude is None:
        return None
    key = f"weather:{household.latitude:.3f}:{household.longitude:.3f}:{household.timezone}:{int(household.fahrenheit)}"
    cached = cache.get(key)
    if cached is not None:
        return cached or None  # False = a recent failure
    try:
        found = _fetch(household.latitude, household.longitude, household.timezone, household.fahrenheit)
    except (requests.RequestException, KeyError, IndexError, TypeError, ValueError) as exc:
        log.warning("weather unavailable: %s", exc)
        cache.set(key, False, 5 * 60)
        return None
    cache.set(key, found, 15 * 60)
    return found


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
