"""Weather lookups via Open-Meteo (no API key; ZIP codes it lacks: zippopotam.us). Cached 10 minutes, fails soft."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from app.othex.bot.gatednet import gate

logger = logging.getLogger(__name__)

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
# Open-Meteo's place list lacks many US ZIP codes; this one is asked for those.
ZIP_URL = "https://api.zippopotam.us/us/"
_US_ZIP = re.compile(r"^\d{5}(?:-\d{4})?$")
US_STATES = {
    "al": "Alabama",
    "ak": "Alaska",
    "az": "Arizona",
    "ar": "Arkansas",
    "ca": "California",
    "co": "Colorado",
    "ct": "Connecticut",
    "de": "Delaware",
    "fl": "Florida",
    "ga": "Georgia",
    "hi": "Hawaii",
    "id": "Idaho",
    "il": "Illinois",
    "in": "Indiana",
    "ia": "Iowa",
    "ks": "Kansas",
    "ky": "Kentucky",
    "la": "Louisiana",
    "me": "Maine",
    "md": "Maryland",
    "ma": "Massachusetts",
    "mi": "Michigan",
    "mn": "Minnesota",
    "ms": "Mississippi",
    "mo": "Missouri",
    "mt": "Montana",
    "ne": "Nebraska",
    "nv": "Nevada",
    "nh": "New Hampshire",
    "nj": "New Jersey",
    "nm": "New Mexico",
    "ny": "New York",
    "nc": "North Carolina",
    "nd": "North Dakota",
    "oh": "Ohio",
    "ok": "Oklahoma",
    "or": "Oregon",
    "pa": "Pennsylvania",
    "ri": "Rhode Island",
    "sc": "South Carolina",
    "sd": "South Dakota",
    "tn": "Tennessee",
    "tx": "Texas",
    "ut": "Utah",
    "vt": "Vermont",
    "va": "Virginia",
    "wa": "Washington",
    "wv": "West Virginia",
    "wi": "Wisconsin",
    "wy": "Wyoming",
    "dc": "District of Columbia",
    "pr": "Puerto Rico",
}
_STATE_NAMES = {v.lower(): v for v in US_STATES.values()}
_STATE_TAIL = re.compile(
    r"^(?P<place>.+?)(?:,\s*|\s+)(?P<state>"
    + "|".join(sorted((re.escape(n) for n in [*US_STATES, *_STATE_NAMES]), key=len, reverse=True))
    + r")\.?$",
    re.I,
)
_UNITS_TAIL = re.compile(
    r"\s+(?:in\s+)?(?:(?P<metric>celsius|centigrade|metric|°?c)|(?P<imperial>fahrenheit|imperial|°?f))$",
    re.I,
)


def place_and_units(text: str, units: str) -> tuple[str, str]:
    """ "33602 in celsius" -> ("33602", "metric"); stray "?" and "!" go."""
    place = " ".join((text or "").split()).strip(" ?!.,;:")
    m = _UNITS_TAIL.search(place)
    if m and m.start() > 0:
        units = "metric" if m["metric"] else "imperial"
        place = place[: m.start()].strip(" ?!.,;:")
    return place, units


def split_state(place: str) -> tuple[str, str | None]:
    """ "Fort Myers FL" / "Austin, Texas" -> (city, full state name). A place
    that is all state ("Florida", "New York") is left whole."""
    m = _STATE_TAIL.match(place)
    if not m or _US_ZIP.match(place):
        return place, None
    key = m["state"].lower()
    return m["place"].strip(" ,"), US_STATES.get(key) or _STATE_NAMES.get(key)


def pick_place(results: list[dict[str, Any]], state: str | None = None) -> Any:
    """The bot's users are in Florida: a Florida place by that name wins
    ("Naples" is Naples, FL), else the geocoder's first (largest) match.
    With a ``state`` ("Fort Myers FL"), only a place in that state."""
    if state:
        return next(
            (r for r in results if r.get("country_code") == "US" and r.get("admin1") == state),
            None,
        )
    for r in results:
        if r.get("country_code") == "US" and r.get("admin1") == "Florida":
            return r
    return results[0]


def zip_place(data: Any) -> dict[str, Any] | None:
    """A zippopotam.us answer as a geocoder result (without the time zone)."""
    places = data.get("places") if isinstance(data, dict) else None
    first = places[0] if isinstance(places, list) and places else None
    if not isinstance(first, dict):
        return None
    try:
        lat, lon = float(first["latitude"]), float(first["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return {
        "name": str(first.get("place name") or "")[:40],
        "admin1": str(first.get("state") or "")[:40],
        "country_code": "US",
        "latitude": lat,
        "longitude": lon,
    }


FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
USER_AGENT = "OthexMesh-bot/1.0 (self-hosted MeshCore client)"
CACHE_SECONDS = 600
TIMEOUT_SECONDS = 8.0
UNAVAILABLE = "weather: not available right now"

# WMO weather interpretation codes, shortened for a 155-byte radio message.
_WMO = {
    0: "clear",
    1: "mostly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "rime fog",
    51: "light drizzle",
    53: "drizzle",
    55: "heavy drizzle",
    56: "freezing drizzle",
    57: "freezing drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    66: "freezing rain",
    67: "freezing rain",
    71: "light snow",
    73: "snow",
    75: "heavy snow",
    77: "snow grains",
    80: "showers",
    81: "showers",
    82: "heavy showers",
    85: "snow showers",
    86: "snow showers",
    95: "thunderstorm",
    96: "thunderstorm, hail",
    99: "thunderstorm, hail",
}


class SwitchedOff(Exception):
    """The reply was switched off while its weather was being looked up."""


class WeatherClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport
        self._cache: dict[tuple[str, str], tuple[float, str]] = {}
        self.clock = time.monotonic

    def clear_cache(self) -> None:
        self._cache.clear()

    async def lookup(
        self, place: str, units: str = "imperial", *, stop: Callable[[], bool] | None = None
    ) -> str:
        """``stop`` says that the reply was switched off: nothing more is asked."""
        place, units = place_and_units(place, units)
        place = place[:80]
        if not place:
            return "weather: add a place, e.g. weather Springfield"
        key = (place.lower(), units)
        now = self.clock()
        hit = self._cache.get(key)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
        try:
            text = await self._fetch(place, units, stop)
        except Exception as exc:  # noqa: BLE001 - fail soft, never raise into the bot
            logger.info("Othex bot weather lookup failed: %s", type(exc).__name__)
            return UNAVAILABLE
        self._cache[key] = (now, text)
        if len(self._cache) > 256:
            oldest = min(self._cache, key=lambda k: self._cache[k][0])
            self._cache.pop(oldest, None)
        return text

    async def _fetch(self, place: str, units: str, stop: Callable[[], bool] | None = None) -> str:
        def still_wanted() -> None:
            if stop is not None and stop():
                raise SwitchedOff

        async with httpx.AsyncClient(
            timeout=TIMEOUT_SECONDS,
            headers={"User-Agent": USER_AGENT},
            transport=self._transport,
        ) as client:
            gate(client, still_wanted)
            city, state = split_state(place)
            params: dict[str, Any] = {
                "name": city,
                "count": 10,
                "language": "en",
                "format": "json",
            }
            if _US_ZIP.match(place):
                # A bare 5-digit code is a US ZIP code here, never a French
                # or German postcode.
                params.update(name=place[:5], countryCode="US")
            still_wanted()
            geo = await client.get(GEOCODE_URL, params=params)
            geo.raise_for_status()
            results = (geo.json() or {}).get("results") or []
            if not results and _US_ZIP.match(place):
                still_wanted()
                answer = await client.get(ZIP_URL + place[:5])
                if answer.status_code != 404:  # 404: no such ZIP code
                    answer.raise_for_status()
                    found = zip_place(answer.json())
                    results = [found] if found else []
            if not results:
                return f"weather: no place called {place}"
            # A state no result is in (a name the geocoder spells its own
            # way): the usual pick rather than no answer.
            loc: dict[str, Any] = pick_place(results, state) or pick_place(results)
            imperial = units == "imperial"
            still_wanted()
            fc = await client.get(
                FORECAST_URL,
                params={
                    "latitude": loc["latitude"],
                    "longitude": loc["longitude"],
                    "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
                    "daily": "temperature_2m_max,temperature_2m_min",
                    "forecast_days": 1,
                    "timezone": "auto",
                    "temperature_unit": "fahrenheit" if imperial else "celsius",
                    "wind_speed_unit": "mph" if imperial else "kmh",
                },
            )
            fc.raise_for_status()
            data = fc.json() or {}
        cur = data.get("current") or {}
        daily = data.get("daily") or {}
        unit = "F" if imperial else "C"
        wind_unit = "mph" if imperial else "km/h"
        label = ", ".join(
            part for part in (loc.get("name"), loc.get("admin1") or loc.get("country_code")) if part
        )
        bits = []
        temp = cur.get("temperature_2m")
        if temp is not None:
            bits.append(f"{round(temp)}{unit}")
        code = cur.get("weather_code")
        desc = _WMO.get(int(code)) if isinstance(code, (int, float)) else None
        if desc:
            bits.append(desc)
        hi = (daily.get("temperature_2m_max") or [None])[0]
        lo = (daily.get("temperature_2m_min") or [None])[0]
        if hi is not None and lo is not None:
            bits.append(f"H{round(hi)} L{round(lo)}")
        wind = cur.get("wind_speed_10m")
        if wind is not None:
            bits.append(f"wind {round(wind)} {wind_unit}")
        hum = cur.get("relative_humidity_2m")
        if hum is not None:
            bits.append(f"hum {round(hum)}%")
        if not bits:
            return UNAVAILABLE
        return f"{label}: {', '.join(bits)}"
