"""Keyword asks: "ask tide", "ask iss", "ask score dolphins", "ask flight AA100".

Each one is answered from ONE public, keyless API (or the local mesh data),
here, without the LLM, and never counts toward the daily ask caps.
:func:`keyword_ask` says whether a question is one, as a (kind, argument)
pair; :func:`run` answers it inside one ask's lookups
(``AskLookup.call(kind, {"arg": ...}, keyword=True)``). These kinds are never
offered to the model as tools.

Every reply is one plain line of at most :data:`REPLY_CHARS` characters. A
lookup that finds nothing says so ("No active storms ..."); only a failed
fetch raises, and the ask then gets the usual "busy" reply.

Privacy: mesh data never leaves the server (meshmap reads the local contacts
only). The radio's own position goes to an outside API only rounded to 0.1
degree, and a reply only ever shows a rounded distance from it.
"""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from app.othex.bot.lookup import (
    API_MAX_BYTES,
    COINS,
    COMPANIES,
    FLORIDA_TEAMS,
    LEAGUES,
    MARKETS,
    METALS,
    FetchError,
    Found,
    clean_text,
    league_key,
    parse_scoreboard,
    quote_ask,
    rough_miles,
)
from app.othex.bot.weather import (
    _US_ZIP,
    GEOCODE_URL,
    US_STATES,
    ZIP_URL,
    pick_place,
    split_state,
    zip_place,
)

REPLY_CHARS = 135
DATA = Path(__file__).with_name("data")

# ---------------------------------------------------------------- cache
TTL_SECONDS = 600
SLOW_TTL = {"ll.thespacedevs.com": 900}  # Launch Library: 15 calls an hour, free
CACHE_MAX = 256
_CACHE: dict[tuple, tuple[float, str]] = {}


def clear_cache() -> None:
    """Forget every cached reply (tests, and a fresh start)."""
    _CACHE.clear()


async def _fetch(
    look: Any,
    url: str,
    params: dict | None = None,
    *,
    max_bytes: int = API_MAX_BYTES,
    fresh: bool = False,
) -> tuple[int, str]:
    """GET one API through the ask's lookups (fixed hosts, https only), with a
    short in-memory cache of good (200) replies (``fresh``: ask again anyway)."""
    key = (url, tuple(sorted((params or {}).items())))
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit and hit[0] > now and not fresh:
        return 200, hit[1]
    status, text = await look.lk.get_api(url, params=params, max_bytes=max_bytes)
    if status == 200:
        if len(_CACHE) >= CACHE_MAX:
            for k in [k for k, v in _CACHE.items() if v[0] <= now]:
                del _CACHE[k]
            while len(_CACHE) >= CACHE_MAX:
                del _CACHE[next(iter(_CACHE))]
        ttl = SLOW_TTL.get(urlsplit(url).hostname or "", TTL_SECONDS)
        _CACHE[key] = (now + ttl, text)
    return status, text


async def _get_json(look: Any, url: str, params: dict | None = None, **kw: Any) -> Any:
    status, text = await _fetch(look, url, params, **kw)
    if status != 200:
        raise FetchError(f"HTTP {status}")
    return _json(text)


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise FetchError("bad json") from exc


# ---------------------------------------------------------------- text
def _words(text: str) -> list[str]:
    return text.split()


def _cap(text: str, limit: int = REPLY_CHARS) -> str:
    """One line of at most ``limit`` characters, cut at a word."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 3]
    cut = cut.rsplit(" ", 1)[0] if " " in cut else cut
    return cut.rstrip(" ,;:") + "..."


def _fit(head: str, items: list[str], sep: str = ", ", tail: str = "") -> str:
    """``head`` and as many of ``items`` as fit in one reply (at least one)."""
    out = head
    for i, item in enumerate(items):
        nxt = f"{out}{sep if i else ''}{item}"
        if i and len(nxt + tail) > REPLY_CHARS:
            break
        out = nxt
    return _cap(out + tail)


def _clock(at: datetime) -> str:
    return f"{at:%I:%M %p}".lstrip("0")


def _day(at: datetime | date) -> str:
    return f"{at:%a %b} {at.day}"


_ZONE_SHORT = {"EST": "ET", "EDT": "ET", "CST": "CT", "CDT": "CT", "MST": "MT", "MDT": "MT"}
_ZONE_SHORT |= {"PST": "PT", "PDT": "PT"}


def _zone(at: datetime) -> str:
    name = at.tzname() or ""
    return _ZONE_SHORT.get(name, name)


def _ago(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 90:
        return "just now"
    if seconds < 3600:
        return f"{round(seconds / 60)} min ago"
    if seconds < 48 * 3600:
        return f"{round(seconds / 3600)}h ago"
    return f"{round(seconds / 86400)} days ago"


def _latlon(lat: float, lon: float) -> str:
    return f"{abs(lat):.1f}{'N' if lat >= 0 else 'S'} {abs(lon):.1f}{'E' if lon >= 0 else 'W'}"


def _num(value: float, digits: int = 1) -> str:
    text = f"{value:,.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


# ---------------------------------------------------------------- places
EARTH_KM = 6371.0088
KM_PER_MI = 1.609344
DEFAULT_TZ = "America/New_York"
_STATE_ABBR = {name: abbr.upper() for abbr, name in US_STATES.items() if len(abbr) == 2}


@dataclass
class Place:
    label: str  # "here" for our own radio
    lat: float
    lon: float
    tz: str | None = None
    here: bool = False

    @property
    def where(self) -> str:
        return "here" if self.here else f"in {self.label}"


DEFAULT_PLACE = Place("Tampa, FL", 27.9506, -82.4572, DEFAULT_TZ)


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(a)))


def _bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


_POINTS = _words("N NNE NE ENE E ESE SE SSE S SSW SW WSW W WNW NW NNW")


def compass(degrees: float, points: int = 16) -> str:
    step = 360 / points
    names = _POINTS[:: 16 // points]
    return names[int((degrees % 360) / step + 0.5) % points]


def _miles(km: float) -> str:
    mi = km / KM_PER_MI
    return f"{mi:,.1f} mi" if mi < 10 else f"{mi:,.0f} mi"


def _rough(km: float) -> str:
    """5-mile steps, as rough_miles: a distance from our own radio."""
    mi = km / KM_PER_MI
    return "under 5 mi" if mi < 5 else f"about {round(mi / 5) * 5:,} mi"


def _away(place: Place, lat: float, lon: float) -> str:
    """ "about 1,050 mi from here" / "312 mi from Tampa, FL"."""
    km = _km(place.lat, place.lon, lat, lon)
    if place.here:
        return f"{_rough(km)} from here"
    return f"{_miles(km)} from {place.label}"


def _here(look: Any) -> Place:
    """Our radio's position rounded to 0.1 degree (that is all an outside API
    ever gets), else the default place."""
    here = getattr(look, "here", None)
    if here:
        return Place("here", round(here[0], 1), round(here[1], 1), None, here=True)
    return DEFAULT_PLACE


async def _zip(look: Any, code: str) -> list[dict]:
    """A US ZIP code Open-Meteo has no place for: zippopotam.us, and the time zone there."""
    status, text = await _fetch(look, ZIP_URL + code)
    if status == 404:
        return []
    if status != 200:
        raise FetchError(f"HTTP {status}")
    found = zip_place(_json(text))
    if found is None:
        return []
    params = {
        "latitude": f"{found['latitude']:.4f}",
        "longitude": f"{found['longitude']:.4f}",
        "timezone": "auto",
    }
    for again in (False, True):
        try:
            zone = await _get_json(look, FORECAST_URL, params, fresh=again)
        except Exception:  # noqa: BLE001 - the place is good without it, but not for tides
            continue
        if isinstance(zone, dict) and _named_zone(zone.get("timezone")) is not None:
            found["timezone"] = zone["timezone"]
            break
    return [found]


async def _place(look: Any, text: str) -> Place | None:
    """The place a user named (Open-Meteo geocoding, Florida first), our own
    radio for none, or None when there is no such place."""
    text = (text or "").strip(" ,.")
    if not text or text.lower() in ("here", "me", "home", "my area"):
        return _here(look)
    params = {"count": "10", "language": "en", "format": "json"}
    if _US_ZIP.match(text):
        params |= {"name": text[:5], "countryCode": "US"}
        state = None
    else:
        city, state = split_state(text)
        params["name"] = city
    data = await _get_json(look, GEOCODE_URL, params)
    results = [
        r
        for r in (data.get("results") if isinstance(data, dict) else None) or []
        if isinstance(r, dict)
        and isinstance(r.get("latitude"), (int, float))
        and isinstance(r.get("longitude"), (int, float))
    ]
    if not results and _US_ZIP.match(text):
        results = await _zip(look, text[:5])
    if not results:
        return None
    pick = pick_place(results, state)
    if pick is None:
        return None
    name = clean_text(str(pick.get("name") or text), 40)
    if pick.get("country_code") == "US":
        abbr = _STATE_ABBR.get(str(pick.get("admin1") or ""), "")
        label = f"{name}, {abbr}" if abbr else name
    else:
        country = clean_text(str(pick.get("country") or ""), 30)
        label = f"{name}, {country}" if country else name
    tz = pick.get("timezone")
    if _named_zone(tz) is None:
        tz = None
    return Place(label, float(pick["latitude"]), float(pick["longitude"]), tz)


def _no_place(text: str) -> str:
    return f"Can't find a place called {clean_text(text, 40)}."


def _named_zone(name: Any) -> ZoneInfo | None:
    """The time zone of that name; None when there is no such zone."""
    if not isinstance(name, str) or not name:
        return None
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):  # OSError: "America" is a folder of zones
        return None


def _tz(look: Any, place: Place | None = None) -> tzinfo:
    zone = _named_zone(place.tz) if place is not None else None
    return zone or getattr(look, "tz", None) or ZoneInfo(DEFAULT_TZ)


# ---------------------------------------------------------------- tides
TIDES_URL = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
TIDE_RANGE_MI = 100


@cache
def tide_stations() -> tuple[tuple[str, str, str, float, float], ...]:
    data = json.loads((DATA / "tide_stations.json").read_text(encoding="utf-8"))
    return tuple(
        (str(r[0]), str(r[1]), str(r[2]), float(r[3]), float(r[4])) for r in data["stations"]
    )


def nearest_station(lat: float, lon: float) -> tuple[tuple[str, str, str, float, float], float]:
    """The NOAA tide station nearest a point, and its distance in km."""
    best = min(tide_stations(), key=lambda s: _km(lat, lon, s[3], s[4]))
    return best, _km(lat, lon, best[3], best[4])


def parse_tides(data: Any, after: datetime) -> list[tuple[datetime, float, str]]:
    """(local time, feet, "H"/"L") of each high and low from ``after`` (naive,
    station local time) on."""
    if not isinstance(data, dict) or not isinstance(data.get("predictions"), list):
        raise FetchError("bad tides")
    out = []
    for p in data["predictions"]:
        try:
            at = datetime.strptime(str(p["t"]), "%Y-%m-%d %H:%M")
            out.append((at, float(p["v"]), "H" if str(p["type"]).upper() == "H" else "L"))
        except (KeyError, TypeError, ValueError):
            continue
    return [e for e in out if e[0] >= after]


async def _tide(look: Any, arg: str) -> str:
    place = await _place(look, arg)
    if place is None:
        return _no_place(arg)
    station, km = nearest_station(place.lat, place.lon)
    if km > TIDE_RANGE_MI * KM_PER_MI:
        return f"No NOAA tide station within {TIDE_RANGE_MI} mi of {place.label}."
    if place.tz is None and not place.here:
        # NOAA answers in the station's local time: which tides are still to come?
        raise FetchError("no time zone for the place")
    now = datetime.fromtimestamp(look.now, _tz(look, place)).replace(tzinfo=None)
    data = await _get_json(
        look,
        TIDES_URL,
        {
            "product": "predictions",
            "station": station[0],
            "datum": "MLLW",
            "interval": "hilo",
            "units": "english",
            "time_zone": "lst_ldt",
            "format": "json",
            "begin_date": f"{now:%Y%m%d}",
            "range": "48",
            "application": "OthexMesh",
        },
    )
    events = parse_tides(data, now)
    if not events:
        raise FetchError("no tide predictions")
    name = clean_text(station[1], 32) + (f", {station[2]}" if station[2] else "")
    items = []
    for at, feet, kind in events[:4]:
        day = "" if at.date() == now.date() else f"{at:%a} "
        items.append(f"{'high' if kind == 'H' else 'low'} {day}{_clock(at)} {feet:.1f} ft")
    return _fit(f"Tides, {name}: ", items)


# ---------------------------------------------------------------- sun, uv, air
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"


async def _sky(look: Any, arg: str) -> tuple[Place | None, Any]:
    place = await _place(look, arg)
    if place is None:
        return None, None
    data = await _get_json(
        look,
        FORECAST_URL,
        {
            "latitude": f"{place.lat:.4f}",
            "longitude": f"{place.lon:.4f}",
            "daily": "sunrise,sunset,uv_index_max",
            "current": "uv_index",
            "timezone": "auto",
            "forecast_days": "2",
        },
    )
    return place, data


def parse_sun(data: Any, now: float) -> tuple[int, datetime, datetime]:
    """(0 today / 1 tomorrow, sunrise, sunset), local to the place: tomorrow's
    once today's sun has set."""
    try:
        daily = data["daily"]
        offset = int(data.get("utc_offset_seconds") or 0)
        rises = [datetime.fromisoformat(t) for t in daily["sunrise"]]
        sets = [datetime.fromisoformat(t) for t in daily["sunset"]]
    except (KeyError, TypeError, ValueError):
        raise FetchError("bad sun times") from None
    if not rises or len(rises) != len(sets):
        raise FetchError("no sun times")
    local = datetime.fromtimestamp(now, UTC).replace(tzinfo=None) + timedelta(seconds=offset)
    day = 1 if local > sets[0] and len(sets) > 1 else 0
    return day, rises[day], sets[day]


async def _sun(look: Any, arg: str) -> str:
    place, data = await _sky(look, arg)
    if place is None:
        return _no_place(arg)
    day, rise, sets = parse_sun(data, look.now)
    span = int((sets - rise).total_seconds() // 60)
    when = " tomorrow" if day else ""
    return (
        f"Sun {place.where}{when}: rise {_clock(rise)}, set {_clock(sets)}, "
        f"{span // 60}h {span % 60}m of daylight."
    )


def uv_level(uv: float) -> str:
    if uv < 3:
        return "low"
    if uv < 6:
        return "moderate"
    if uv < 8:
        return "high"
    if uv < 11:
        return "very high"
    return "extreme"


async def _uv(look: Any, arg: str) -> str:
    place, data = await _sky(look, arg)
    if place is None:
        return _no_place(arg)
    day, _, _ = parse_sun(data, look.now)
    try:
        peak = float(data["daily"]["uv_index_max"][day])
    except (KeyError, IndexError, TypeError, ValueError):
        raise FetchError("no uv") from None
    parts = []
    now_uv = (data.get("current") or {}).get("uv_index")
    if isinstance(now_uv, (int, float)) and not isinstance(now_uv, bool):
        parts.append(f"{_num(now_uv)} now ({uv_level(now_uv)})")
    parts.append(f"{'tomorrow' if day else 'today'}'s max {_num(peak)} ({uv_level(peak)})")
    return f"UV {place.where}: {', '.join(parts)}."


def aqi_level(aqi: float) -> str:
    for top, name in (
        (50, "good"),
        (100, "moderate"),
        (150, "unhealthy for sensitive groups"),
        (200, "unhealthy"),
        (300, "very unhealthy"),
    ):
        if aqi <= top:
            return name
    return "hazardous"


async def _air(look: Any, arg: str) -> str:
    place = await _place(look, arg)
    if place is None:
        return _no_place(arg)
    data = await _get_json(
        look,
        AIR_URL,
        {
            "latitude": f"{place.lat:.4f}",
            "longitude": f"{place.lon:.4f}",
            "current": "us_aqi,pm2_5",
        },
    )
    cur = data.get("current") if isinstance(data, dict) else None
    aqi = (cur or {}).get("us_aqi")
    if not isinstance(aqi, (int, float)) or isinstance(aqi, bool):
        raise FetchError("no aqi")
    text = f"Air quality {place.where}: AQI {round(aqi)} ({aqi_level(aqi)})"
    pm = (cur or {}).get("pm2_5")
    if isinstance(pm, (int, float)) and not isinstance(pm, bool):
        text += f", PM2.5 {_num(pm)} ug/m3"
    return text + "."


# ---------------------------------------------------------------- quakes
QUAKES_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_day.geojson"


def _area(where: str) -> re.Pattern[str]:
    """A USGS place ("10 km NE of Ridgecrest, CA") in ``where``: a state by
    name or abbreviation, else the words."""
    key = " ".join(where.lower().split())
    full = US_STATES.get(key) or next((v for v in US_STATES.values() if v.lower() == key), None)
    if full:
        abbr = _STATE_ABBR.get(full, "")
        alts = [rf"(?i:\b{re.escape(full)}\b)"] + ([rf",\s*{abbr}\b"] if abbr else [])
        return re.compile("|".join(alts))
    return re.compile(rf"(?i)\b{re.escape(key)}\b")


def parse_quakes(data: Any) -> list[tuple[float, str, float, float | None, float | None]]:
    """(magnitude, place, epoch seconds, lat, lon) of each quake."""
    if not isinstance(data, dict) or not isinstance(data.get("features"), list):
        raise FetchError("bad quakes")
    out = []
    for f in data["features"]:
        try:
            p = f["properties"]
            mag, at = float(p["mag"]), float(p["time"]) / 1000
        except (KeyError, TypeError, ValueError):
            continue
        coords = ((f.get("geometry") or {}).get("coordinates") or [None, None])[:2]
        lon, lat = (coords + [None, None])[:2]
        place = clean_text(str(p.get("place") or "unknown place"), 50)
        out.append((mag, place, at, lat, lon))
    return out


async def _quake(look: Any, arg: str) -> str:
    quakes = parse_quakes(await _get_json(look, QUAKES_URL))
    where = clean_text(arg, 30)
    label = ""
    if where:
        rx = _area(where)
        quakes = [q for q in quakes if rx.search(q[1])]
        label = f" in {where.title() if len(where) > 2 else where.upper()}"
    if not quakes:
        return f"No M2.5+ quakes{label} in the past day (USGS)."
    big = max(quakes, key=lambda q: q[0])
    last = max(quakes, key=lambda q: q[2])
    items = [f"biggest M{big[0]:.1f} {big[1]}, {_ago(look.now - big[2])}"]
    if last is not big:
        items.append(f"latest M{last[0]:.1f} {last[1]}, {_ago(look.now - last[2])}")
    return _fit(f"M2.5+ quakes{label}, past day: {len(quakes)}; ", items, "; ")


# ---------------------------------------------------------------- storms
STORMS_URL = "https://www.nhc.noaa.gov/CurrentStorms.json"
_STORM_KINDS = {
    "HU": "Hurricane",
    "TS": "Tropical Storm",
    "TD": "Tropical Depression",
    "STS": "Subtropical Storm",
    "STD": "Subtropical Depression",
    "PTC": "Potential Tropical Cyclone",
    "PC": "Post-tropical Cyclone",
    "TY": "Typhoon",
}


def _hurricane_cat(kt: float) -> int:
    for cat, top in ((1, 82), (2, 95), (3, 112), (4, 136)):
        if kt <= top:
            return cat
    return 5


def _coord(value: Any, numeric: Any) -> float | None:
    if isinstance(numeric, (int, float)) and not isinstance(numeric, bool):
        return float(numeric)
    m = re.fullmatch(r"\s*([\d.]+)\s*([NSEW])\s*", str(value or ""))
    if not m:
        return None
    n = float(m[1])
    return -n if m[2] in "SW" else n


def parse_storms(data: Any, origin: Place) -> list[str]:
    """One short line per active storm, the nearest first."""
    if not isinstance(data, dict) or not isinstance(data.get("activeStorms"), list):
        raise FetchError("bad storms")
    rows = []
    for s in data["activeStorms"]:
        if not isinstance(s, dict):
            continue
        code = str(s.get("classification") or "").upper()
        kind = _STORM_KINDS.get(code, "Storm")
        name = clean_text(str(s.get("name") or "").title(), 20)
        text = f"{kind} {name}".strip()
        try:
            kt = float(s.get("intensity"))  # pyright: ignore[reportArgumentType]  # None: TypeError below
        except (TypeError, ValueError):
            kt = None
        if kt is not None:
            if code == "HU":
                text += f" (cat {_hurricane_cat(kt)})"
            text += f" {round(kt * 1.15078 / 5) * 5} mph"
        lat = _coord(s.get("latitude"), s.get("latitudeNumeric"))
        lon = _coord(s.get("longitude"), s.get("longitudeNumeric"))
        km = math.inf
        if lat is not None and lon is not None:
            km = _km(origin.lat, origin.lon, lat, lon)
            text += f", {_away(origin, lat, lon)}"
        rows.append((km, text))
    return [t for _, t in sorted(rows, key=lambda r: r[0])]


async def _storms(look: Any, arg: str) -> str:
    lines = parse_storms(await _get_json(look, STORMS_URL), _here(look))
    if not lines:
        return "No active tropical storms (NHC: Atlantic, East and Central Pacific)."
    return _fit(f"Active storms ({len(lines)}): ", lines, "; ")


# ---------------------------------------------------------------- kp, solar
KP_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
SOLAR_URL = "https://www.hamqsl.com/solarxml.php"


def parse_kp(data: Any) -> list[tuple[str, float]]:
    """(time tag, Kp) oldest first; the list of objects or the older list of
    rows with a header row."""
    if not isinstance(data, list):
        raise FetchError("bad kp")
    out = []
    for row in data:
        if isinstance(row, dict):
            tag, kp = row.get("time_tag"), row.get("Kp", row.get("kp_index"))
        elif isinstance(row, list) and len(row) >= 2:
            tag, kp = row[0], row[1]
        else:
            continue
        try:
            out.append((str(tag), float(kp)))  # pyright: ignore[reportArgumentType]
        except (TypeError, ValueError):
            continue  # the header row
    if not out:
        raise FetchError("no kp")
    return out


def kp_level(kp: float) -> str:
    k = round(kp)
    if k < 4:
        return "quiet"
    if k < 5:
        return "active"
    return f"G{min(5, k - 4)} storm"


async def _kp(look: Any, arg: str) -> str:
    rows = parse_kp(await _get_json(look, KP_URL))
    kp = rows[-1][1]
    top = max(k for _, k in rows[-8:])  # 3-hour steps: the past day
    text = f"Kp {kp:.1f} now ({kp_level(kp)}), max {top:.1f} in the past day."
    if round(kp) >= 8:
        return text + " Kp 8+: aurora possible even in Florida, look north."
    return text + " Aurora in Florida needs Kp 8+."


def parse_solar(xml: str) -> dict[str, Any]:
    """The N0NBH (hamqsl) solar XML: indices and the HF band conditions."""
    if "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
        raise FetchError("refused xml")
    try:
        root = ET.fromstring(xml.strip())
    except ET.ParseError as exc:
        raise FetchError("bad xml") from exc
    data = root.find("solardata") if root.tag != "solardata" else root
    if data is None:
        raise FetchError("no solar data")

    def text(tag: str) -> str:
        node = data.find(tag)
        return clean_text((node.text or "") if node is not None else "", 12)

    bands: dict[str, dict[str, str]] = {}
    for band in data.iter("band"):
        name = str(band.get("name") or "").replace("m-", "-")
        bands.setdefault(name, {})[str(band.get("time") or "")] = clean_text(band.text or "", 8)
    return {
        "sfi": text("solarflux"),
        "sn": text("sunspots"),
        "a": text("aindex"),
        "k": text("kindex"),
        "bands": bands,
    }


async def _solar(look: Any, arg: str) -> str:
    status, xml = await _fetch(look, SOLAR_URL)
    if status != 200:
        raise FetchError(f"HTTP {status}")
    s = parse_solar(xml)
    if not s["sfi"]:
        raise FetchError("no solar flux")
    head = f"Solar: SFI {s['sfi']}, SN {s['sn']}, A {s['a']}, K {s['k']}."
    items = [f"{name} {t.get('day', '?')}/{t.get('night', '?')}" for name, t in s["bands"].items()]
    if not items:
        return head
    if arg == "bands":  # "ask bands": the band conditions first
        return _fit("HF bands day/night: ", items, tail=f" | SFI {s['sfi']}, K {s['k']}")
    return _fit(f"{head} Day/night: ", items)


# ---------------------------------------------------------------- launches
LAUNCH_URL = "https://ll.thespacedevs.com/2.3.0/launches/upcoming/"
FLORIDA_SITES = "12,27"  # Cape Canaveral SFS, Kennedy Space Center
_DONE = frozenset({"Success", "Failure", "Partial Failure"})


def _pad(pad: dict) -> str:
    name = str(pad.get("name") or "")
    m = re.match(r"(?i)space launch complex\s+(\w+)", name)
    if m:
        return f"SLC-{m[1]}"
    m = re.match(r"(?i)launch complex\s+(\w+)", name)
    if m:
        return f"LC-{m[1]}"
    if not name or name.lower().startswith("unknown"):
        return ""
    return clean_text(name, 20)


def _launch_when(net: datetime, precision: str, tz: tzinfo) -> str:
    at = net.astimezone(tz)
    if precision in ("SEC", "MIN", ""):
        return f"{_day(at)} {_clock(at)} {_zone(at)}"
    if precision == "HR":
        return f"{_day(at)} ~{at:%I %p}".replace("~0", "~")
    if precision == "DAY":
        return _day(at)
    if precision == "M":
        return f"NET {at:%b}"
    return f"NET {at.year}"


def parse_launches(data: Any, tz: tzinfo, *, world: bool, now: float) -> list[str]:
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise FetchError("bad launches")
    out = []
    for r in data["results"]:
        try:
            net = datetime.fromisoformat(str(r["net"]).replace("Z", "+00:00"))
        except (KeyError, TypeError, ValueError):
            continue
        status = str((r.get("status") or {}).get("abbrev") or "")
        if status in _DONE or net.timestamp() < now - 6 * 3600:
            continue
        rocket, _, mission = str(r.get("name") or "").partition(" | ")
        rocket = re.sub(r"\s+Block\s+\w+$", "", rocket.strip())
        mission = re.sub(r"(?i)^starlink group\s+", "Starlink ", mission.strip())
        what = clean_text(f"{rocket} {mission}".strip(), 40) or "Launch"
        precision = str((r.get("net_precision") or {}).get("abbrev") or "")
        line = f"{what}, {_launch_when(net, precision, tz)}"
        pad = r.get("pad") or {}
        if world:
            site = str((pad.get("location") or {}).get("name") or "").split(",")[0]
            where = clean_text(site, 30)
        else:
            where = _pad(pad)
        if where:
            line += f", {where}"
        if status in ("Go", "Hold"):
            line += f" ({status.lower()})"
        out.append(line)
    return out


async def _launch(look: Any, arg: str) -> str:
    world = arg == "world"
    params = {"limit": "5", "mode": "normal"}
    if not world:
        params["location__ids"] = FLORIDA_SITES
    data = await _get_json(look, LAUNCH_URL, params)
    lines = parse_launches(data, _tz(look), world=world, now=look.now)
    if not lines:
        return "No upcoming launches listed" + ("." if world else " from Florida.")
    return _fit("Next launches: " if world else "Next from Florida: ", lines, "; ")


# ---------------------------------------------------------------- iss
ISS_URL = "https://api.wheretheiss.at/v1/satellites/25544"


async def _iss(look: Any, arg: str) -> str:
    data = await _get_json(look, ISS_URL)
    try:
        lat, lon = float(data["latitude"]), float(data["longitude"])
        alt, speed = float(data["altitude"]), float(data["velocity"])
    except (KeyError, TypeError, ValueError):
        raise FetchError("bad iss") from None
    light = {"eclipsed": "in Earth's shadow", "daylight": "in sunlight"}.get(
        str(data.get("visibility") or ""), ""
    )
    parts = [
        f"ISS now: over {_latlon(lat, lon)}",
        f"{alt / KM_PER_MI:,.0f} mi up",
        f"{speed / KM_PER_MI:,.0f} mph",
    ]
    if light:
        parts.append(light)
    parts.append(_away(_here(look), lat, lon))
    return ", ".join(parts) + "."


# ---------------------------------------------------------------- flights
ADSB_URL = "https://api.adsb.lol/v2/callsign/"
# Airline IATA code -> the ICAO code its flights use on ADS-B.
AIRLINES = {
    "AA": "AAL",
    "DL": "DAL",
    "UA": "UAL",
    "WN": "SWA",
    "B6": "JBU",
    "NK": "NKS",
    "F9": "FFT",
    "AS": "ASA",
    "G4": "AAY",
    "SY": "SCX",
    "HA": "HAL",
    "AC": "ACA",
    "WS": "WJA",
    "BA": "BAW",
    "VS": "VIR",
    "LH": "DLH",
    "AF": "AFR",
    "KL": "KLM",
    "IB": "IBE",
    "EK": "UAE",
    "QR": "QTR",
    "TK": "THY",
    "AM": "AMX",
    "CM": "CMP",
    "AV": "AVA",
    "LA": "LAN",
    "5X": "UPS",
    "FX": "FDX",
    "MX": "MXY",
}
_FLIGHT = re.compile(
    r"^(?:(?P<icao>[A-Z]{3})|(?P<iata>[A-Z]\d|\d[A-Z]|[A-Z]{2}))\s?(?P<num>\d{1,4}[A-Z]?)$"
    r"|^(?P<tail>N\d{1,5}[A-Z]{0,2})$",
    re.I,
)


def flight_callsign(text: str) -> str | None:
    """ "AA100" / "aa 100" / "AAL100" / "N123AB" -> the ADS-B callsign."""
    m = _FLIGHT.match(" ".join((text or "").split()))
    if not m:
        return None
    if m["tail"]:
        return m["tail"].upper()
    airline = (m["icao"] or AIRLINES.get(m["iata"].upper(), m["iata"])).upper()
    return f"{airline}{m['num'].upper()}"


def parse_flight(data: Any, callsign: str, origin: Place) -> str:
    if not isinstance(data, dict):
        raise FetchError("bad adsb")
    planes = [a for a in data.get("ac") or [] if isinstance(a, dict)]
    mine = [a for a in planes if str(a.get("flight") or "").strip().upper() == callsign]
    planes = mine or planes
    if not planes:
        return f"{callsign} isn't showing in the air right now (live ADS-B)."
    plane = min(
        planes,
        key=lambda a: (
            not isinstance(a.get("alt_baro"), (int, float)),
            float(a.get("seen") or 0) if isinstance(a.get("seen"), (int, float)) else 0.0,
        ),
    )
    kind = clean_text(str(plane.get("t") or ""), 8)
    name = f"{callsign} ({kind})" if kind else callsign
    lat, lon = plane.get("lat"), plane.get("lon")
    spot = ""
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        spot = f"near {_latlon(lat, lon)}, {_away(origin, lat, lon)}"
    alt = plane.get("alt_baro")
    if not isinstance(alt, (int, float)) or isinstance(alt, bool):
        return f"{name} is on the ground{', ' + spot if spot else ''}."
    parts = [f"{alt:,.0f} ft"]
    if isinstance(plane.get("gs"), (int, float)):
        parts.append(f"{plane['gs']:.0f} kt")
    heading = next(
        (
            plane[k]
            for k in ("track", "true_heading", "mag_heading")
            if isinstance(plane.get(k), (int, float))
        ),
        None,
    )
    if heading is not None:
        parts.append(f"heading {heading:.0f}")
    if spot:
        parts.append(spot)
    return f"{name}: {', '.join(parts)}."


async def _flight(look: Any, arg: str) -> str:
    callsign = flight_callsign(arg)
    if callsign is None:
        raise FetchError("no flight code")
    data = await _get_json(look, ADSB_URL + quote(callsign, safe=""))
    return parse_flight(data, callsign, _here(look))


# ---------------------------------------------------------------- callsigns
CALLOOK_URL = "https://callook.info/{call}/json"
_CALLSIGN = re.compile(r"^(?:[A-Z]{1,2}\d[A-Z]{1,3}|\d[A-Z]\d[A-Z]{1,3})$")


def ham_callsign(text: str) -> str | None:
    call = (text or "").strip().upper()
    call = re.sub(r"/(?:P|M|MM|AM|QRP|\d)$", "", call)
    return call if _CALLSIGN.match(call) else None


def _title(text: str) -> str:
    return " ".join(w.capitalize() if w.isupper() and len(w) > 2 else w for w in text.split())


def parse_callook(data: Any, call: str) -> str:
    if not isinstance(data, dict):
        raise FetchError("bad callook")
    status = str(data.get("status") or "").upper()
    if status == "INVALID":
        return f"{call} isn't in the FCC database (US calls only)."
    if status != "VALID":
        raise FetchError(f"callook {status or 'unknown'}")
    name = clean_text(str(data.get("name") or ""), 40)
    if str(data.get("type") or "").upper() == "CLUB":
        name = f"{name} (club)"
    else:
        name = _title(name)
    parts = [f"{call}: {name}" if name else call]
    cls = str((data.get("current") or {}).get("operClass") or "").strip()
    if cls:
        parts.append(f"{cls.capitalize()} class")
    line2 = str((data.get("address") or {}).get("line2") or "")
    m = re.match(r"^(?P<city>.+?),\s*(?P<st>[A-Z]{2})\b", line2)
    if m:
        parts.append(f"{_title(m['city'])}, {m['st']}")
    grid = clean_text(str((data.get("location") or {}).get("gridsquare") or ""), 8)
    if grid:
        parts.append(f"grid {grid}")
    expiry = clean_text(str((data.get("otherInfo") or {}).get("expiryDate") or ""), 12)
    if expiry:
        parts.append(f"expires {expiry}")
    return _fit(parts[0] + ", ", parts[1:]) + "."


async def _callsign(look: Any, arg: str) -> str:
    call = ham_callsign(arg)
    if call is None:
        raise FetchError("no callsign")
    data = await _get_json(look, CALLOOK_URL.format(call=quote(call, safe="")))
    return parse_callook(data, call)


# ---------------------------------------------------------------- words
DEFINE_URL = "https://api.dictionaryapi.dev/api/v2/entries/en/"
WIKI_SEARCH_URL = "https://en.wikipedia.org/w/api.php"
WIKI_SUMMARY_URL = "https://en.wikipedia.org/api/rest_v1/page/summary/"
_POS = {"noun": "n.", "verb": "v.", "adjective": "adj.", "adverb": "adv."}


def parse_definition(data: Any, word: str) -> str | None:
    """ "ephemeral (n.): ...; (adj.) ..." or None when not found."""
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return None
    defs = []
    for meaning in data[0].get("meanings") or []:
        if not isinstance(meaning, dict):
            continue
        pos = str(meaning.get("partOfSpeech") or "")
        for d in meaning.get("definitions") or []:
            text = clean_text(str((d or {}).get("definition") or ""), 200)
            if text:
                defs.append((_POS.get(pos, pos), text))
                break
    if not defs:
        return None
    head = clean_text(str(data[0].get("word") or word), 30)
    first_pos, first = defs[0]
    out = _cap(f"{head} ({first_pos}): {first}" if first_pos else f"{head}: {first}")
    for pos, text in defs[1:]:
        nxt = f"{out.rstrip('.')}; ({pos}) {text}"
        if len(nxt) > REPLY_CHARS:
            break
        out = nxt
    return out


def _sentences(text: str) -> str:
    """Whole sentences that fit one reply (the first, cut at a word, if even
    that one is too long). Parentheses go first (dates, pronunciations)."""
    for _ in range(2):
        text = re.sub(r"\s*\([^()]*\)", "", text)
    text = " ".join(text.split())
    out = ""
    for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])", text):
        nxt = f"{out} {s}".strip()
        if len(nxt) > REPLY_CHARS:
            break
        out = nxt
    return out or _cap(text)


async def _wiki_text(look: Any, query: str) -> str | None:
    data = await _get_json(
        look,
        WIKI_SEARCH_URL,
        {
            "action": "opensearch",
            "search": query,
            "limit": "1",
            "namespace": "0",
            "format": "json",
        },
    )
    titles = data[1] if isinstance(data, list) and len(data) > 1 else []
    if not titles or not isinstance(titles[0], str):
        return None
    title = titles[0]
    status, text = await _fetch(look, WIKI_SUMMARY_URL + quote(title.replace(" ", "_"), safe=""))
    summary = _json(text) if status == 200 else None
    if not isinstance(summary, dict):
        raise FetchError(f"HTTP {status}")
    if summary.get("type") == "disambiguation":
        return f"{clean_text(title, 40)} has several meanings on Wikipedia; try a fuller name."
    extract = summary.get("extract")
    if not isinstance(extract, str) or not extract.strip():
        return None
    return _sentences(clean_text(extract, 1200))


async def _wiki(look: Any, arg: str) -> str:
    return await _wiki_text(look, arg) or f"Nothing on Wikipedia for {clean_text(arg, 40)}."


async def _define(look: Any, arg: str) -> str:
    word = arg.strip().lower()
    status, text = await _fetch(look, DEFINE_URL + quote(word, safe=""))
    if status == 200:
        found = parse_definition(_json(text), word)
        if found:
            return found
    elif status != 404:
        raise FetchError(f"HTTP {status}")
    return await _wiki_text(look, word) or f"No definition found for {clean_text(word, 40)}."


# ---------------------------------------------------------------- scores
ESPN_URL = "https://site.api.espn.com/apis/site/v2/sports/{sport}/{league}"
SCOREBOARD_MAX_BYTES = 600_000
SCHEDULE_MAX_BYTES = 600_000  # an NFL team schedule is ~350 KB
SCHEDULE_LEAGUES = frozenset({"nfl", "cfb"})  # the others run 1 MB and up
TEAM_LEAGUES = ("nfl", "nba", "nhl", "mlb", "mls", "cfb")


@cache
def teams() -> dict[str, tuple[tuple[str, ...], ...]]:
    """League -> ESPN teams [id, abbr, name, location, display name, short name]."""
    data = json.loads((DATA / "teams.json").read_text(encoding="utf-8"))
    return {
        k: tuple(tuple(str(x) for x in row) for row in v)
        for k, v in data.items()
        if isinstance(v, list)
    }


def _league_split(text: str) -> tuple[str | None, str]:
    words = text.split()
    for n in (2, 1):
        if len(words) >= n:
            lg = league_key(" ".join(words[-n:]))
            if lg:
                return lg, " ".join(words[:-n])
            lg = league_key(" ".join(words[:n]))
            if lg:
                return lg, " ".join(words[n:])
    return None, text


def resolve_team(text: str) -> tuple[str, tuple[str, ...] | None] | None:
    """ "dolphins" -> ("nfl", Dolphins row); "nfl" -> ("nfl", None); None if
    neither. Florida's teams first; a league word picks the league."""
    key = " ".join((text or "").lower().replace("'", "").split())
    key = re.sub(r"^the\s+", "", key)
    if not key:
        return None
    lg, name = _league_split(key)
    name = re.sub(r"^the\s+", "", name).strip()
    if not name:
        return (lg, None) if lg in LEAGUES else None
    table = teams()
    alias = FLORIDA_TEAMS.get(name)
    if alias and (lg is None or lg == alias[0]):
        for row in table.get(alias[0], ()):
            if row[1] == alias[1] or alias[2].lower() in row[4].lower():
                return alias[0], row
    order = [lg] if lg else list(TEAM_LEAGUES)
    for field in (2, 5, 4, 1, 3):  # nickname, short, full name, abbreviation, city
        for league in order:
            for row in table.get(league or "", ()):
                value = row[field].lower()
                if field == 1 and len(name) > 4:
                    continue
                if name == value or (field in (2, 4) and len(name) > 3 and name in value):
                    return league, row
    return None


def _score(competitor: dict) -> str:
    score = competitor.get("score")
    if isinstance(score, dict):
        score = score.get("displayValue", score.get("value"))
    if isinstance(score, float) and score == int(score):
        score = int(score)
    return clean_text(str(score if score is not None else "?"), 6)


def _event(ev: Any, team_id: str, abbr: str) -> dict | None:
    """The parts of one ESPN event this reply needs, or None."""
    try:
        comp = ev["competitions"][0]
        sides = comp["competitors"]
        at = datetime.fromisoformat(str(ev["date"]).replace("Z", "+00:00"))
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    status = ((comp.get("status") or ev.get("status") or {}).get("type")) or {}
    us = next(
        (
            c
            for c in sides
            if str((c.get("team") or {}).get("id")) == team_id
            or (c.get("team") or {}).get("abbreviation") == abbr
        ),
        None,
    )
    them = next((c for c in sides if c is not us), None)
    home = next((c for c in sides if c.get("homeAway") == "home"), sides[0] if sides else {})
    away = next((c for c in sides if c is not home), {})
    if us is None or them is None:
        return None

    def ab(c: dict) -> str:
        return clean_text(str((c.get("team") or {}).get("abbreviation") or "?"), 6)

    return {
        "at": at,
        "state": str(status.get("state") or ""),
        "detail": clean_text(str(status.get("shortDetail") or status.get("detail") or ""), 30),
        "home": us is home,
        "opp": ab(them),
        "score": f"{ab(away)} {_score(away)} @ {ab(home)} {_score(home)}",
        "matchup": f"{ab(away)} @ {ab(home)}",
        "time_valid": ev.get("timeValid", True) is not False,
    }


def _next_text(e: dict, tz: tzinfo) -> str:
    at = e["at"].astimezone(tz)
    when = f"{_day(at)} {_clock(at)} {_zone(at)}" if e["time_valid"] else _day(at)
    return f"{'vs' if e['home'] else 'at'} {e['opp']}, {when}"


def team_reply(data: Any, now: float, tz: tzinfo, schedule: Any = None, *, name: str = "") -> str:
    """One line on a team: today's game (live, final or the start time), else
    the next one. ``schedule`` (NFL and college) finds the next game when the
    team's "next event" is one already played."""
    team = data.get("team") if isinstance(data, dict) else None
    if not isinstance(team, dict):
        raise FetchError("bad team")
    tid, abbr = str(team.get("id") or ""), str(team.get("abbreviation") or "")
    nick = clean_text(name or str(team.get("shortDisplayName") or team.get("name") or abbr), 24)
    items = (team.get("record") or {}).get("items") or []
    record = clean_text(str((items[0] or {}).get("summary") or ""), 10) if items else ""
    who = f"{nick} ({record})" if re.fullmatch(r"\d+-\d+(?:-\d+)?", record) else nick
    today = datetime.fromtimestamp(now, tz).date()
    ev = next((e for e in (_event(x, tid, abbr) for x in team.get("nextEvent") or []) if e), None)
    upcoming = None
    if isinstance(schedule, dict):
        for x in schedule.get("events") or []:
            e = _event(x, tid, abbr)
            if e and e["state"] in ("pre", "in") and e["at"].timestamp() > now - 6 * 3600:
                upcoming = e
                break
    if ev is None:
        ev, upcoming = upcoming, None
    if ev is None:
        return f"{who}: no game today, and no next game listed."
    played_today = ev["at"].astimezone(tz).date() == today
    if ev["state"] == "in":
        return f"{who}: {ev['score']}, {ev['detail']}"
    if ev["state"] == "post":
        nxt = f" Next: {_next_text(upcoming, tz)}" if upcoming else ""
        if played_today:
            return _cap(f"{who} final: {ev['score']}.{nxt}")
        if upcoming:
            return _cap(f"{who}: no game today.{nxt}")
        return _cap(f"{who}: no game today. Last: {ev['score']} ({_day(ev['at'].astimezone(tz))})")
    if played_today:
        at = ev["at"].astimezone(tz)
        when = f"{_clock(at)} {_zone(at)}" if ev["time_valid"] else "time TBD"
        return f"{who} play today: {ev['matchup']}, {when}"
    return _cap(f"{who}: no game today. Next: {_next_text(ev, tz)}")


def scoreboard_reply(data: Any, league: str) -> str:
    lines = [re.sub(r" \(records? [^)]*\)$", "", line) for line in parse_scoreboard(data, "")]
    label = league.upper()
    if not lines:
        return f"{label}: no games on today's scoreboard."
    return _fit(f"{label}: ", lines, "; ")


async def _score_kw(look: Any, arg: str) -> str:
    found = resolve_team(arg)
    if found is None:
        raise FetchError("unknown team")
    league, row = found
    sport, path = LEAGUES[league]
    base = ESPN_URL.format(sport=sport, league=path)
    if row is None:
        data = await _get_json(look, base + "/scoreboard", max_bytes=SCOREBOARD_MAX_BYTES)
        return scoreboard_reply(data, league)
    data = await _get_json(look, f"{base}/teams/{row[0]}")
    schedule = None
    team = (data or {}).get("team") if isinstance(data, dict) else None
    states = [
        ((x.get("competitions") or [{}])[0].get("status") or {}).get("type", {}).get("state")
        for x in ((team or {}).get("nextEvent") or [])
        if isinstance(x, dict)
    ]
    if league in SCHEDULE_LEAGUES and (not states or states[0] == "post"):
        try:
            schedule = await _get_json(
                look, f"{base}/teams/{row[0]}/schedule", max_bytes=SCHEDULE_MAX_BYTES
            )
        except FetchError:
            schedule = None
    return team_reply(data, look.now, _tz(look), schedule, name=row[2])


# ---------------------------------------------------------------- mesh map
MESHMAP_MI = 30
MESHMAP_DAYS = 7


async def _meshmap(look: Any, arg: str) -> str:
    """Contacts with a position within 30 mi of here (or a named place), and
    the closest three. Local data only; from here, rough distances only."""
    mesh = getattr(look, "mesh", None)
    if mesh is None or not hasattr(mesh, "positioned"):
        raise FetchError("no mesh data")
    real_here = getattr(look, "here", None)
    if arg:
        place = await _place(look, arg)
        if place is None:
            return _no_place(arg)
        center = (place.lat, place.lon)
    elif real_here:
        place, center = _here(look), (float(real_here[0]), float(real_here[1]))
    else:
        place = DEFAULT_PLACE
        center = (place.lat, place.lon)
    nodes = await mesh.positioned(since=int(look.now - MESHMAP_DAYS * 86400))
    near = []
    for h in nodes:
        if not isinstance(h.lat, (int, float)) or not isinstance(h.lon, (int, float)):
            continue
        km = _km(center[0], center[1], h.lat, h.lon)
        if km <= MESHMAP_MI * KM_PER_MI:
            near.append((km, h))
    near.sort(key=lambda x: x[0])
    where = "here" if place.here else place.label
    if not near:
        return f"No mesh nodes with a position within {MESHMAP_MI} mi of {where} this week."
    items = []
    for km, h in near[:3]:
        dist = rough_miles(center, h.lat, h.lon) if place.here else _miles(km)
        items.append(f"{clean_text(h.name, 20)} {dist}")
    return _fit(f"Mesh nodes within {MESHMAP_MI} mi of {where}: {len(near)}. Closest: ", items)


# ---------------------------------------------------------------- distance
async def _distance(look: Any, arg: str) -> str:
    a_text, _, b_text = arg.partition("|")
    a = await _place(look, a_text)
    if a is None:
        return _no_place(a_text)
    b = await _place(look, b_text)
    if b is None:
        return _no_place(b_text)
    km = _km(a.lat, a.lon, b.lat, b.lon)
    if (a.here and b.here) or km < 0.2:
        return "That is the same place."
    if a.here or b.here:
        other, sign = (b, 0) if a.here else (a, 180)
        heading = (_bearing(a.lat, a.lon, b.lat, b.lon) + sign) % 360
        return f"{other.label} is {_rough(km)} {compass(heading, 8)} of here."
    heading = _bearing(a.lat, a.lon, b.lat, b.lon)
    return (
        f"{a.label} to {b.label}: {_miles(km)} ({km:,.0f} km), "
        f"heading {heading:.0f} ({compass(heading)})."
    )


# ---------------------------------------------------------------- dispatch
_RUNNERS = {
    "tide": _tide,
    "sun": _sun,
    "uv": _uv,
    "air": _air,
    "quake": _quake,
    "storms": _storms,
    "kp": _kp,
    "solar": _solar,
    "launch": _launch,
    "iss": _iss,
    "flight": _flight,
    "callsign": _callsign,
    "define": _define,
    "wiki": _wiki,
    "score": _score_kw,
    "meshmap": _meshmap,
    "distance": _distance,
}
KINDS = frozenset(_RUNNERS)


async def run(look: Any, kind: str, args: dict) -> Found:
    """Answer one keyword ask; raises on a failed fetch (the caller fails
    soft). The reply is the Found's ``best``."""
    arg = clean_text(str(args.get("arg") or ""), 120)
    text = _cap(await _RUNNERS[kind](look, arg))
    if not text:
        return Found(kind, ok=False, text="(nothing found)")
    return Found(kind, ok=True, text=text, best=text, rank=1)


# ---------------------------------------------------------------- matching
# Words that make the rest a question, not a place ("sun explained", "tide is
# coming in").
_STOP = frozenset(
    _words(
        "is are was were be what whats how why when who which does do did can could should would will from of to explained explain size distance facts fact mean means meaning work works made vs versus about like"
    )
)
_PREP = re.compile(r"^(?:for|in|near|at|around|by|over)\s+", re.I)
_WHEN_TAIL = re.compile(r"\s+(?:today|tomorrow|tonight|now|right\s+now|this\s+week)$", re.I)
_PLACE_CHARS = re.compile(r"^[\w .,'-]+$")
_FILLER = frozenset(
    _words(
        "now today tonight update updates report forecast index level levels current latest conditions info data please price"
    )
)
_ASTRO = frozenset(_words("moon sun mars venus jupiter saturn space earth iss stars"))


def _place_arg(rest: str, *, weak: bool = False) -> str | None:
    """The place in what follows a keyword ("" for none), or None when it is
    not a place. ``weak`` keywords (sun, air) need a preposition first."""
    rest = _WHEN_TAIL.sub("", rest.strip()).strip(" ,")
    if rest.lower() in ("", "today", "tomorrow", "tonight", "now", "here"):
        return ""
    lead = _PREP.match(rest)
    if weak and not lead:
        return None
    rest = _PREP.sub("", rest)
    rest = re.sub(r"(?i)^the\s+", "", rest).strip(" ,")
    words = rest.split()
    if not words or len(words) > 4 or not _PLACE_CHARS.match(rest):
        return None
    if any(w.lower().strip(",.") in _STOP for w in words):
        return None
    if words[0].lower() in _ASTRO:
        return None
    return rest


def _only_filler(rest: str) -> bool:
    return all(w in _FILLER for w in rest.lower().split())


def _kw_place(kind: str, *, weak: bool = False):
    def handle(rest: str) -> tuple[str, str] | None:
        place = _place_arg(rest, weak=weak)
        return None if place is None else (kind, place)

    return handle


def _kw_air(rest: str) -> tuple[str, str] | None:
    m = re.match(r"(?i)^quality\b\s*(.*)$", rest)
    place = _place_arg(m[1]) if m else _place_arg(rest, weak=True)
    return None if place is None else ("air", place)


def _kw_bare(kind: str, arg: str = ""):
    def handle(rest: str) -> tuple[str, str] | None:
        return (kind, arg) if _only_filler(rest) else None

    return handle


_BAND_FILLER = _FILLER - {"price"}


def _kw_bands(rest: str) -> tuple[str, str] | None:
    """ "bands", "band conditions", "propagation": the hamqsl band conditions."""
    return ("solar", "bands") if all(w in _BAND_FILLER for w in rest.lower().split()) else None


def _kw_band(rest: str) -> tuple[str, str] | None:
    """ "band" only bare or with "conditions" or "report": "band price" and
    "band tonight" are questions for the model."""
    key = rest.lower().strip()
    return ("solar", "bands") if key in ("", "condition", "conditions", "report") else None


def _kw_kp(rest: str) -> tuple[str, str] | None:
    rest = re.sub(r"(?i)\s*(?:in|for|over)\s+florida$", "", rest)
    return ("kp", "") if _only_filler(rest) else None


def _kw_quake(rest: str) -> tuple[str, str] | None:
    place = _place_arg(rest)
    return None if place is None else ("quake", place)


def _kw_launch(rest: str) -> tuple[str, str] | None:
    key = rest.lower().strip()
    if key in ("world", "all", "worldwide", "global", "everywhere", "anywhere"):
        return "launch", "world"
    if key in ("", "florida", "fl", "cape", "cape canaveral", "kennedy", "here") or _only_filler(
        key
    ):
        return "launch", ""
    return None


def _kw_flight(rest: str) -> tuple[str, str] | None:
    return ("flight", rest.upper()) if flight_callsign(rest) else None


def _kw_call(rest: str) -> tuple[str, str] | None:
    call = ham_callsign(rest)
    return ("callsign", call) if call else None


def _kw_define(rest: str) -> tuple[str, str] | None:
    word = rest.strip(" \"'").lower()
    if not word or len(word.split()) > 3 or not re.fullmatch(r"[a-z][a-z' -]{0,40}", word):
        return None
    if word in ("it", "this", "that"):
        return None  # "define it": leans on the conversation, for the model
    return "define", word


def _kw_meaning(rest: str) -> tuple[str, str] | None:
    """ "meaning of <word>"; "meaning of life" is a question for the model."""
    if rest.strip(" \"'").lower() in ("life", "the life", "life the universe and everything"):
        return None
    return _kw_define(rest)


def _kw_wiki(rest: str) -> tuple[str, str] | None:
    rest = rest.strip()
    return ("wiki", rest) if rest and len(rest.split()) <= 8 else None


def _kw_score(rest: str) -> tuple[str, str] | None:
    rest = re.sub(r"(?i)^(?:for|of)\s+", "", rest.strip())
    return ("score", rest) if rest and resolve_team(rest) else None


def _kw_meshmap(rest: str) -> tuple[str, str] | None:
    place = _place_arg(rest)
    return None if place is None else ("meshmap", place)


_DISTANCE = re.compile(
    r"^(?:from\s+)?(?P<a>.+?)\s+to\s+(?P<b>.+)$|^between\s+(?P<c>.+?)\s+and\s+(?P<d>.+)$"
    r"|^to\s+(?P<e>.+)$",
    re.I,
)


def _kw_distance(rest: str) -> tuple[str, str] | None:
    m = _DISTANCE.match(rest.strip())
    if not m:
        place = _place_arg(rest)  # "distance orlando": from here
        return ("distance", f"|{place}") if place else None
    a, b = (m["a"] or m["c"] or ""), (m["b"] or m["d"] or m["e"] or "")
    pa, pb = _place_arg(a) if a else "", _place_arg(b)
    if pa is None or not pb:
        return None
    return "distance", f"{pa}|{pb}"


# Prices and quotes: rewritten for the existing tools.
def _kw_crypto(rest: str) -> tuple[str, str] | None:
    words = [
        "solana" if w == "sol" else w
        for w in rest.lower().replace(",", " ").split()
        if w not in ("and", "price", "prices")
    ]
    if not words or _only_filler(" ".join(words)):
        return "prices", "bitcoin ethereum solana"
    return ("prices", " ".join(words)) if all(w in COINS for w in words) else None


def _kw_metals(rest: str) -> tuple[str, str] | None:
    words = [w for w in rest.lower().replace(",", " ").split() if w not in ("and", "price")]
    if not words or _only_filler(" ".join(words)):
        return "prices", "gold silver platinum"
    if words == ["copper"]:
        return "quote", "copper"
    return ("prices", " ".join(words)) if all(w in METALS for w in words) else None


_TICKER = re.compile(r"^\$?[A-Za-z]{1,5}(?:[.-][A-Za-z]{1,2})?$")


_NOT_STOCKS = frozenset(
    _words("tips advice news picks buy sell best good top for in with my a an the how to price")
)


def _kw_stock(rest: str) -> tuple[str, str] | None:
    key = rest.lower().strip()
    key = re.sub(r"^(?:prices?|quote)\s+(?:of\s+|for\s+)?|\s+(?:stock|shares|price)$", "", key)
    if not key or key in ("market", "markets", "market today") or _only_filler(key):
        return "quote", "market"
    if key in MARKETS:
        return "quote", key
    if key in COMPANIES:
        return ("quote", COMPANIES[key]) if COMPANIES[key] else None
    words = key.split()
    if any(w in _NOT_STOCKS or w in _STOP for w in words):
        return None
    if _TICKER.match(key):
        return "quote", key.lstrip("$").upper()
    if len(words) <= 3 and _PLACE_CHARS.match(key):
        return "quote", key  # a company name, looked up on Yahoo
    return None


def _kw_fx(rest: str) -> tuple[str, str] | None:
    m = re.match(
        r"(?i)^(?P<n>[\d.,]+\s+)?(?P<a>[a-z]+)\s*(?:/|\s+to\s+|\s+in\s+|\s+)\s*(?P<b>[a-z]+)$",
        rest.strip(),
    )
    if not m:
        return None
    text = f"{(m['n'] or '').strip()} {m['a']} to {m['b']}".strip()
    return ("quote", text) if quote_ask(text) is not None else None


TREASURY_ASK = "treasury yields"
_HEADS: dict[str, Any] = {
    "tide": _kw_place("tide"),
    "tides": _kw_place("tide"),
    "sun": _kw_place("sun", weak=True),
    "sunrise": _kw_place("sun"),
    "sunset": _kw_place("sun"),
    "uv": _kw_place("uv"),
    "uv index": _kw_place("uv"),
    "aqi": _kw_place("air"),
    "air": _kw_air,
    "quake": _kw_quake,
    "quakes": _kw_quake,
    "earthquake": _kw_quake,
    "earthquakes": _kw_quake,
    "storm": _kw_bare("storms"),
    "storms": _kw_bare("storms"),
    "tropics": _kw_bare("storms"),
    "tropical storms": _kw_bare("storms"),
    "hurricane": _kw_bare("storms"),
    "hurricanes": lambda rest: ("storms", "") if not rest.strip() else None,
    "kp": _kw_kp,
    "kp index": _kw_kp,
    "aurora": _kw_kp,
    "northern lights": _kw_kp,
    "solar": _kw_bare("solar"),
    "bands": _kw_bands,
    "band": _kw_band,
    "band conditions": _kw_bands,
    "propagation": _kw_bands,
    "conditions": _kw_bands,
    "hf conditions": _kw_bands,
    "launch": _kw_launch,
    "launches": _kw_launch,
    "rocket launch": _kw_launch,
    "rocket launches": _kw_launch,
    "iss": _kw_bare("iss"),
    "flight": _kw_flight,
    "flights": _kw_flight,
    "call": _kw_call,
    "callsign": _kw_call,
    "call sign": _kw_call,
    "define": _kw_define,
    "definition": _kw_define,
    "definition of": _kw_define,
    "meaning of": _kw_meaning,
    "wiki": _kw_wiki,
    "wikipedia": _kw_wiki,
    "score": _kw_score,
    "scores": _kw_score,
    "meshmap": _kw_meshmap,
    "mesh map": _kw_meshmap,
    "nodes near": lambda rest: _kw_meshmap(f"near {rest}") if rest.strip() else None,
    "distance": _kw_distance,
    "crypto": _kw_crypto,
    "cryptos": _kw_crypto,
    "metal": _kw_metals,
    "metals": _kw_metals,
    "stock": _kw_stock,
    "stocks": _kw_stock,
    "quote": lambda rest: _kw_stock(rest) if rest.strip() else None,
    "market": _kw_bare("quote", "market"),
    "markets": _kw_bare("quote", "market"),
    "stock market": _kw_bare("quote", "market"),
    "oil": lambda rest: ("quote", "oil") if _only_filler(rest.replace("prices", "price")) else None,
    "rates": _kw_bare("quote", TREASURY_ASK),
    "treasury": _kw_bare("quote", TREASURY_ASK),
    "treasuries": _kw_bare("quote", TREASURY_ASK),
    "yields": _kw_bare("quote", TREASURY_ASK),
    "treasury yields": _kw_bare("quote", TREASURY_ASK),
    "bond yields": _kw_bare("quote", TREASURY_ASK),
    "rate": _kw_fx,
    "fx": _kw_fx,
    "exchange rate": _kw_fx,
}
_HEAD = re.compile(
    r"^(?P<kw>"
    + "|".join(re.escape(k).replace(r"\ ", r"\s+") for k in sorted(_HEADS, key=len, reverse=True))
    + r")(?:\s+(?P<rest>.*))?$",
    re.I,
)


def keyword_ask(question: str) -> tuple[str, str] | None:
    """(kind, argument) when ``question`` starts with an ask keyword ("tide",
    "iss", "score dolphins", "crypto"), else None (the LLM answers it).
    Kinds "prices" and "quote" go to the existing price tools."""
    q = " ".join((question or "").replace("\u2019", "'").split()).strip(" ?!.")
    if not q or len(q) > 100:
        return None
    m = _HEAD.match(q)
    if not m:
        return None
    key = " ".join(m["kw"].lower().split())
    rest = (m["rest"] or "").strip(" ?!.,")
    return _HEADS[key](rest)
