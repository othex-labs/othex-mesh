"""Ask keywords (1.1.3): "ask tide", "ask iss", "ask score dolphins" and the
rest answered by one lookup each, in at most 135 characters, with no LLM and
outside the ask caps. Routing (and the questions that stay with the LLM),
the parsers on trimmed real API samples, hand-checked math, the help text,
and the engine path on fake HTTP. No network, no real LLM, no radio."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.othex.bot import keywords as kw
from app.othex.bot import lookup, policy
from app.othex.bot.commands import (
    ASK_KEYWORDS,
    HELP_EXTRAS,
    HELP_TOPICS,
    Command,
    parse_command,
    reply_ask_help,
    reply_help,
    reply_help_topic,
)
from app.othex.bot.instant import (
    ASK_HINTS,
    JOKES,
    ask_hint,
    direct_kind,
    easter,
    grid_center,
    local_answer,
    maidenhead,
    next_holidays,
)
from app.othex.bot.keywords import Place, keyword_ask
from app.othex.bot.lookup import KEYWORD_TOOLS, TOOL_NAMES, FetchError
from app.othex.bot.meshinfo import Heard, MeshInfo
from app.othex.bot.split import MAX_PAYLOAD_BYTES, blen, prefix_bytes
from tests.othex.test_bot import chan, dm, make_engine, on_settings
from tests.othex.test_bot_direct import FRI_CLOSE, TSLA, NoLlm, chart
from tests.othex.test_bot_lookup import ESPN_NFL, GOLD, HERE, lookups
from tests.othex.test_bot_loops import bot_db, engine  # noqa: F401

ET = ZoneInfo("America/New_York")
# The samples were taken Sun Dec 20 2026, 7:09 PM ET.
NOW = 1797811787
NOW_ET = datetime.fromtimestamp(NOW, ET)
MY = (27.9506, -82.4572)  # our radio in these tests (Tampa, FL)
REPLY = kw.REPLY_CHARS


def short(text: str | None) -> str:
    """Every keyword reply is one line of at most 135 characters."""
    assert text, "no reply"
    assert len(text) <= REPLY, (len(text), text)
    assert "\n" not in text
    return text


# ---------------------------------------------------------------- samples
# Trimmed from the real APIs (Dec 20 2026).
TIDES = {
    "predictions": [
        {"t": "2026-12-21 06:54", "v": "-0.372", "type": "L"},
        {"t": "2026-12-21 14:22", "v": "1.455", "type": "H"},
        {"t": "2026-12-21 16:03", "v": "0.897", "type": "L"},
        {"t": "2026-12-21 23:29", "v": "2.742", "type": "H"},
        {"t": "2026-12-22 07:47", "v": "-0.525", "type": "L"},
    ]
}
SUN = {
    "utc_offset_seconds": -18000,
    "timezone": "America/New_York",
    "current": {"time": "2026-12-20T19:00", "interval": 900, "uv_index": 0.0},
    "daily": {
        "time": ["2026-12-20", "2026-12-21"],
        "sunrise": ["2026-12-20T07:16", "2026-12-21T07:17"],
        "sunset": ["2026-12-20T17:38", "2026-12-21T17:39"],
        "uv_index_max": [4.9, 2.5],
    },
}
AQI = {"current": {"time": "2026-12-21T00:00", "interval": 3600, "us_aqi": 49, "pm2_5": 15.1}}
ISS = {
    "name": "iss",
    "id": 25544,
    "latitude": 43.297782555173,
    "longitude": 51.303673119068,
    "altitude": 421.05840191008,
    "velocity": 27591.005078846,
    "visibility": "eclipsed",
    "units": "kilometers",
}
KP = [
    {"time_tag": "2026-12-20T15:00:00", "Kp": 1.0, "a_running": 4, "station_count": 7},
    {"time_tag": "2026-12-20T18:00:00", "Kp": 1.33, "a_running": 5, "station_count": 7},
    {"time_tag": "2026-12-20T21:00:00", "Kp": 3.0, "a_running": 15, "station_count": 7},
]
# The older form: rows of strings under a header row.
KP_ROWS = [
    ["time_tag", "Kp", "a_running", "station_count"],
    ["2026-12-20 18:00:00.000", "1.33", "5", "7"],
    ["2026-12-20 21:00:00.000", "8.00", "207", "7"],
]
SOLAR = """<?xml version="1.0" encoding="UTF-8" ?>
<solar>
  <solardata>
    <source url="http://www.hamqsl.com/solar.html">N0NBH</source>
    <updated> 21 Dec 2026 0009 GMT</updated>
    <solarflux>84</solarflux>
    <aindex> 5</aindex>
    <kindex> 1</kindex>
    <sunspots>35</sunspots>
    <calculatedconditions>
      <band name="80m-40m" time="day">Fair</band>
      <band name="30m-20m" time="day">Fair</band>
      <band name="17m-15m" time="day">Poor</band>
      <band name="12m-10m" time="day">Poor</band>
      <band name="80m-40m" time="night">Good</band>
      <band name="30m-20m" time="night">Fair</band>
      <band name="17m-15m" time="night">Poor</band>
      <band name="12m-10m" time="night">Poor</band>
    </calculatedconditions>
  </solardata>
</solar>"""
QUAKES = {
    "type": "FeatureCollection",
    "features": [
        {
            "properties": {"mag": 4.4, "place": "Banda Sea", "time": 1797806025790},
            "geometry": {"type": "Point", "coordinates": [129.1208, -6.429, 198.638]},
        },
        {
            "properties": {
                "mag": 3.5,
                "place": "26 km SSE of Denali National Park, Alaska",
                "time": 1797800665909,
            },
            "geometry": {"type": "Point", "coordinates": [-151.614, 63.31, 5]},
        },
        {
            "properties": {
                "mag": 2.9,
                "place": "11 km SSW of Tres Pinos, CA",
                "time": 1797779731940,
            },
            "geometry": {"type": "Point", "coordinates": [-121.3628, 36.6985, 5.16]},
        },
        {
            "properties": {
                "mag": 5.8,
                "place": "South Sandwich Islands region",
                "time": 1797729000000,
            },
            "geometry": {"type": "Point", "coordinates": [-26.1, -58.4, 35]},
        },
    ],
}
# NHC had no storms that day: these two are shaped like its feed.
STORMS = {
    "activeStorms": [
        {
            "id": "al142026",
            "name": "Acme",
            "classification": "TS",
            "intensity": "45",
            "latitude": "18.0N",
            "longitude": "60.0W",
            "latitudeNumeric": 18.0,
            "longitudeNumeric": -60.0,
        },
        {
            "id": "al132026",
            "name": "Beryl",
            "classification": "HU",
            "intensity": "100",
            "latitude": "25.1N",
            "longitude": "79.0W",
        },
    ]
}
LAUNCHES = {
    "results": [
        {
            "name": "Falcon 9 Block 5 | Starlink Group 10-30",
            "net": "2026-12-22T11:00:00Z",
            "net_precision": {"abbrev": "HR"},
            "status": {"abbrev": "Go"},
            "pad": {
                "name": "Space Launch Complex 40",
                "location": {"name": "Cape Canaveral SFS, FL, USA"},
            },
        },
        {
            "name": "Falcon 9 Block 5 | Done Already",
            "net": "2026-12-20T20:00:00Z",
            "net_precision": {"abbrev": "MIN"},
            "status": {"abbrev": "Success"},
            "pad": {"name": "Space Launch Complex 40"},
        },
        {
            "name": "Atlas V N22 | Starliner-1",
            "net": "2027-01-19T19:35:00Z",
            "net_precision": {"abbrev": "MIN"},
            "status": {"abbrev": "TBC"},
            "pad": {
                "name": "Space Launch Complex 41",
                "location": {"name": "Cape Canaveral SFS, FL, USA"},
            },
        },
        {
            "name": "Mystery Rocket | Test",
            "net": "2027-02-01T00:00:00Z",
            "net_precision": {"abbrev": "M"},
            "status": {"abbrev": "TBD"},
            "pad": {"name": "Unknown Pad", "location": {"name": "Unknown Location"}},
        },
    ]
}
FLIGHT_GROUND = {
    "ac": [
        {
            "flight": "AAL100  ",
            "t": "B77W",
            "alt_baro": "ground",
            "gs": 4.8,
            "track": None,
            "lat": 40.648693,
            "lon": -73.76706,
            "seen": 29.8,
        }
    ],
    "msg": "No error",
    "total": 1,
}
FLIGHT_AIR = {
    "ac": [
        {
            "flight": "DAL2345 ",
            "t": "A321",
            "alt_baro": 35000,
            "gs": 452.3,
            "track": 187.4,
            "lat": 30.1,
            "lon": -81.2,
            "seen": 0.4,
        }
    ]
}
CALLOOK_CLUB = {
    "status": "VALID",
    "type": "CLUB",
    "current": {"callsign": "W1AW", "operClass": ""},
    "name": "ARRL HQ OPERATORS CLUB",
    "address": {"line1": "225 MAIN ST", "line2": "NEWINGTON, CT 06111"},
    "location": {"latitude": "41.714707", "longitude": "-72.728411", "gridsquare": "FN31pr"},
    "otherInfo": {"grantDate": "12/08/2020", "expiryDate": "02/26/2031"},
}
CALLOOK_PERSON = {
    "status": "VALID",
    "type": "PERSON",
    "current": {"callsign": "KK4ABC", "operClass": "EXTRA"},
    "name": "DOE, JANE Q",
    "address": {"line1": "1 ACME WAY", "line2": "SPRINGFIELD, FL 32401"},
    "location": {"gridsquare": "EM70ed"},
    "otherInfo": {"expiryDate": "05/01/2030"},
}
CALLOOK_BAD = {"status": "INVALID"}
DEFINE = [
    {
        "word": "ephemeral",
        "meanings": [
            {
                "partOfSpeech": "noun",
                "definitions": [
                    {"definition": "Something which lasts for a short period of time."}
                ],
            },
            {
                "partOfSpeech": "adjective",
                "definitions": [
                    {"definition": "Lasting for a short period of time."},
                    {"definition": "Existing for only one day, as with some flowers."},
                ],
            },
        ],
    }
]
GEO = {
    "results": [
        {
            "name": "Tampa",
            "latitude": 27.94752,
            "longitude": -82.45843,
            "country_code": "US",
            "timezone": "America/New_York",
            "population": 414547,
            "country": "United States",
            "admin1": "Florida",
        },
        {
            "name": "Tampa",
            "latitude": 45.63378,
            "longitude": 25.59333,
            "country_code": "RO",
            "timezone": "Europe/Bucharest",
            "country": "Romania",
            "admin1": "Brasov County",
        },
    ]
}


def side(team_id, abbr, home, score=None):
    out = {"homeAway": "home" if home else "away", "team": {"id": team_id, "abbreviation": abbr}}
    if score is not None:
        out["score"] = {"displayValue": str(score), "value": float(score)}
    return out


def game(
    when, state, *, mia_home=False, opp=("9", "GB"), mia=None, them=None, detail="", valid=True
):
    """One ESPN event for the Dolphins (id 15)."""
    return {
        "date": when,
        "timeValid": valid,
        "competitions": [
            {
                "status": {"type": {"state": state, "shortDetail": detail}},
                "competitors": [
                    side(opp[0], opp[1], not mia_home, them),
                    side("15", "MIA", mia_home, mia),
                ],
            }
        ],
    }


GB_FINAL = game("2026-12-20T18:00Z", "post", mia=7, them=28, detail="Final")


def dolphins(*events):
    return {
        "team": {
            "id": "15",
            "abbreviation": "MIA",
            "shortDisplayName": "Dolphins",
            "record": {"items": [{"summary": "1-13"}]},
            "nextEvent": list(events),
        }
    }


SCHEDULE = {
    "events": [
        GB_FINAL,
        game("2026-12-27T18:00Z", "pre", mia_home=True, opp=("24", "LAC")),
        game("2027-01-03T18:00Z", "pre", opp=("2", "BUF")),
        game("2027-01-10T18:00Z", "pre", opp=("17", "NE"), valid=False),
    ]
}


class Mesh:
    """Contacts with a position (local data: never goes out)."""

    def __init__(self, now: float = NOW) -> None:
        self.calls = []
        self.nodes = [
            Heard("Acme Ridge", "ab" * 32, 2, int(now) - 60, 1, 27.88, -82.50),
            Heard("Ada", "cd" * 32, 1, int(now) - 60, 0, 28.15, -82.40),
            Heard("Far Away", "ef" * 32, 1, int(now) - 60, 0, 28.50, -81.40),
        ]

    async def positioned(self, since, limit=2000):
        self.calls.append(since)
        return list(self.nodes)


def session(routes=None, *, here=MY, mesh=None):
    lk, api, _ = lookups(routes or {})
    look = lk.session(mesh=mesh, here=here, now=NOW)
    look.tz = ET
    return look, api


async def ask(look, question):
    """Route ``question`` and run its lookup the way the engine does."""
    found = keyword_ask(question)
    assert found is not None and found[0] in kw.KINDS, (question, found)
    await look.call(found[0], {"arg": found[1]}, keyword=True)
    f = look.found[-1]
    return f


# ---------------------------------------------------------------- routing
@pytest.mark.parametrize(
    ("question", "routed"),
    [
        ("tide", ("tide", "")),
        ("tides?", ("tide", "")),
        ("tides near tampa?", ("tide", "tampa")),
        ("tide for Miami Beach", ("tide", "Miami Beach")),
        ("tide in 33602 tomorrow", ("tide", "33602")),
        ("sunrise", ("sun", "")),
        ("sunset tomorrow", ("sun", "")),
        ("sun in Orlando", ("sun", "Orlando")),
        ("uv index", ("uv", "")),
        ("uv near Key West", ("uv", "Key West")),
        ("air quality in tampa", ("air", "tampa")),
        ("aqi", ("air", "")),
        ("quakes", ("quake", "")),
        ("earthquakes in california?", ("quake", "california")),
        ("storms", ("storms", "")),
        ("hurricanes", ("storms", "")),
        ("tropics now", ("storms", "")),
        ("kp", ("kp", "")),
        ("kp index today", ("kp", "")),
        ("aurora in florida", ("kp", "")),
        ("solar", ("solar", "")),
        ("band conditions", ("solar", "bands")),
        ("bands", ("solar", "bands")),
        ("band", ("solar", "bands")),
        ("band report", ("solar", "bands")),
        ("band condition", ("solar", "bands")),
        ("bands now", ("solar", "bands")),
        ("bands today?", ("solar", "bands")),
        ("conditions", ("solar", "bands")),
        ("propagation today", ("solar", "bands")),
        ("what are band conditions like for a beginner", None),
        ("band names for a rock group", None),
        ("launches", ("launch", "")),
        ("rocket launches worldwide", ("launch", "world")),
        ("iss", ("iss", "")),
        ("flight aa100", ("flight", "AA100")),
        ("flight DL 2345", ("flight", "DL 2345")),
        ("call w1aw", ("callsign", "W1AW")),
        ("callsign kk4abc/p", ("callsign", "KK4ABC")),
        ("define ephemeral", ("define", "ephemeral")),
        ("meaning of ephemeral", ("define", "ephemeral")),
        ("define life", ("define", "life")),
        ("definition of life", ("define", "life")),
        ("wiki ada lovelace", ("wiki", "ada lovelace")),
        ("score dolphins", ("score", "dolphins")),
        ("scores nfl", ("score", "nfl")),
        ("score for the heat?", ("score", "the heat")),
        ("meshmap", ("meshmap", "")),
        ("nodes near fort myers", ("meshmap", "fort myers")),
        ("distance miami to orlando", ("distance", "miami|orlando")),
        ("distance between tampa and orlando", ("distance", "tampa|orlando")),
        ("distance to orlando", ("distance", "|orlando")),
        ("distance orlando", ("distance", "|orlando")),
        ("crypto", ("prices", "bitcoin ethereum solana")),
        ("crypto bitcoin and sol", ("prices", "bitcoin solana")),
        ("metals", ("prices", "gold silver platinum")),
        ("metals copper", ("quote", "copper")),
        ("stock tsla", ("quote", "TSLA")),
        ("stock $nvda", ("quote", "NVDA")),
        ("stock market", ("quote", "market")),
        ("rates", ("quote", "treasury yields")),
        ("oil prices", ("quote", "oil")),
    ],
)
def test_keyword_routing(question, routed):
    assert keyword_ask(question) == routed


@pytest.mark.parametrize(
    "question",
    [
        # questions for the LLM (the spec's three, and their cousins)
        "what time is the dolphins game",
        "how to make a fire",
        "fresnel zone explained",
        "hurricanes score",
        "sun explained",
        "tide is coming in",
        "call mom",
        "meaning of life",
        "band price",
        "band tonight",
        "band tonight?",
        "bands price",
        "band names",
        "distance to the moon",
        "stock tips for beginners",
        "iss crew names",
        "score some points",
        "define the purpose of a good life",
        "launch a business",
        "",
    ],
)
def test_not_a_keyword(question):
    assert keyword_ask(question) is None


@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("tide", "keyword"),
        ("iss?", "keyword"),
        ("score dolphins", "keyword"),
        ("crypto", "prices"),
        ("metals", "prices"),
        ("oil", "quote"),
        ("rates", "quote"),
        ("fresnel 10", "instant"),
        ("los 30 6", "instant"),
        ("holidays", "instant"),
        ("what time is the dolphins game", ""),
        ("how to make a fire", ""),
        ("fresnel zone explained", ""),
        ("bands", "keyword"),
        ("band conditions?", "keyword"),
        ("what are band conditions like for a beginner", ""),
        ("band names for a rock group", ""),
        ("band price", ""),
        ("band tonight", ""),
        ("define life", "keyword"),
        ("meaning of life", ""),
        ("flight", "instant"),
        ("ask flight", ""),
        ("Grid?", "instant"),
        ("what is wiki", ""),
    ],
)
def test_direct_kind(question, kind):
    assert direct_kind(question) == kind


# Each "help ask" keyword in a real form (the keyword first).
KEYWORD_EXAMPLES = {
    "tide": "tide",
    "sun": "sun in Miami",
    "uv": "uv",
    "air": "air quality",
    "quake": "quake",
    "storms": "storms",
    "kp": "kp",
    "solar": "solar",
    "bands": "bands",
    "launch": "launch",
    "iss": "iss",
    "flight": "flight aa100",
    "call": "call w1aw",
    "define": "define ephemeral",
    "wiki": "wiki ada lovelace",
    "score": "score dolphins",
    "meshmap": "meshmap",
    "distance": "distance miami to orlando",
    "los": "los 30 6",
    "fresnel": "fresnel 10",
    "wavelength": "wavelength 915",
    "grid": "grid EL87",
    "dbm": "dbm 30",
    "crypto": "crypto",
    "metals": "metals",
    "stock": "stock tsla",
    "market": "market",
    "rates": "rates",
    "oil": "oil",
    "time": "time tokyo",
    "convert": "convert 30 c",
    "holiday": "holiday",
    "joke": "joke",
    "moon": "moon",
}


@pytest.mark.parametrize("keyword", ASK_KEYWORDS)
def test_every_listed_keyword_skips_the_llm(keyword):
    example = KEYWORD_EXAMPLES[keyword]
    assert example.split()[0] == keyword
    assert direct_kind(example) != "", example
    cmd = parse_command(f"ask {example}")
    assert cmd is not None and cmd.name == "ask" and cmd.direct, example


@pytest.mark.parametrize("keyword", ASK_KEYWORDS)
def test_every_bare_keyword_skips_the_llm(keyword):
    # Bare, as typed from the "help ask" list: an answer, or a one-line hint.
    assert direct_kind(keyword) != "", keyword
    assert direct_kind(f"{keyword}?") != "", keyword
    cmd = parse_command(f"ask {keyword}")
    assert cmd is not None and cmd.name == "ask" and cmd.direct, keyword


def test_bare_keywords_that_need_more_get_a_hint():
    assert sorted(ASK_HINTS) == sorted(
        k
        for k in ASK_KEYWORDS
        if keyword_ask(k) is None and k not in ("time", "holiday", "joke", "moon")
    )
    assert ask_hint("flight") == "flight: add a flight number, e.g. ask flight AA100"
    assert ask_hint("Grid?") == "grid: add a locator or lat lon, e.g. ask grid EL87"
    assert ask_hint("call sign") == ASK_HINTS["call"]
    assert ask_hint("flight AA100") is None and ask_hint("time") is None
    assert local_answer("convert", NOW_ET) == ASK_HINTS["convert"]
    assert local_answer("Wiki?", NOW_ET) == ASK_HINTS["wiki"]


@pytest.mark.parametrize(("keyword", "hint"), list(ASK_HINTS.items()))
def test_every_hint_is_safe_and_its_examples_work(keyword, hint):
    # "<word>: " is never a command (only "ask:" is), on a channel or in a DM.
    assert hint.startswith(f"{keyword}: ")
    assert parse_command(hint) is None and parse_command(hint, is_dm=True) is None
    assert blen(hint) <= 81  # one message even at the tightest room
    for example in hint.split("e.g. ", 1)[1].split(", "):
        q = example.removeprefix("ask ")
        assert ask_hint(q) is None and direct_kind(q) != "", example


@pytest.mark.asyncio
@pytest.mark.usefixtures("bot_db")
async def test_every_bare_keyword_is_answered_on_air_without_the_llm():
    NoLlm.calls = 0
    eng, sent, _ = on_air()
    for keyword in ASK_KEYWORDS:
        out = await eng.process(chan(f"ask {keyword}"))
        assert out.decision == policy.REPLIED, (keyword, out)
        body = sent[-1][1].removeprefix("@[Ada] bot: ")
        assert "busy" not in body, (keyword, body)
        if keyword in ASK_HINTS:
            assert body == ASK_HINTS[keyword]
    assert len(sent) == len(ASK_KEYWORDS) and NoLlm.calls == 0


def test_the_help_lists_every_keyword_once():
    assert len(ASK_KEYWORDS) == len(set(ASK_KEYWORDS)) == 34
    assert set(KEYWORD_EXAMPLES) == set(ASK_KEYWORDS)


# Placeholders on the topic pages, filled in the way people type them.
_FILL = {
    "<place>": "Miami",
    "<word>": "ephemeral",
    "<topic>": "Ada Lovelace",
    "<US team>": "dolphins",
    "A to B": "Miami to Orlando",
}


def page_examples(name: str) -> list[str]:
    """Every ask form a topic page lists, filled in ("grid" both ways); the
    places group of "help wx" also with and without "in <place>"."""
    import re

    out = []
    for item in re.split(r", | \| ", HELP_TOPICS[name]):
        item = item.removeprefix("e.g. ").removeprefix("ask ")
        if item == "grid <locator or lat lon>":
            out += ["grid EL87", "grid 27.95 -82.46"]
            continue
        for k, v in _FILL.items():
            item = item.replace(k, v)
        assert "<" not in item and ">" not in item, item
        out.append(item)
    if name == "wx":
        out += [f"{w} in Miami" for w in ("tide", "sun", "uv", "air")] + ["quake"]
    return out


def test_topic_pages_list_what_help_ask_names():
    assert list(HELP_TOPICS) == ["wx", "look", "radio", "money", "misc"]
    assert page_examples("wx")[:9] == [
        "tide", "sun", "uv", "air", "quake in Miami", "storms", "kp", "solar", "bands"
    ]  # fmt: skip
    listed = {e.split()[0] for name in HELP_TOPICS for e in page_examples(name)}
    # Every keyword is on a page, except the ones a page shows by example
    # ("72f in c" is convert, "holidays" is holiday).
    assert set(ASK_KEYWORDS) - listed == {"convert", "holiday"}


@pytest.mark.parametrize("example", [e for name in HELP_TOPICS for e in page_examples(name)])
def test_every_topic_page_example_skips_the_llm(example):
    assert direct_kind(example) != "", example
    cmd = parse_command(f"ask {example}")
    assert cmd is not None and cmd.name == "ask" and cmd.direct, example


@pytest.mark.asyncio
@pytest.mark.usefixtures("bot_db")
async def test_every_topic_page_example_is_answered_on_air_without_the_llm():
    # LLM caps of 0 and an LLM that fails the test if called: every listed
    # form is answered directly, each with its real answer (never busy).
    NoLlm.calls = 0
    eng, sent, _ = on_air()
    examples = [e for name in HELP_TOPICS for e in page_examples(name)]
    assert sorted(set(examples)) == sorted(PAGE_ANSWERS)
    for example in examples:
        out = await eng.process(chan(f"ask {example}"))
        assert out.decision == policy.REPLIED, (example, out)
        body = short(sent[-1][1].removeprefix("@[Ada] bot: "))
        assert body.startswith(PAGE_ANSWERS[example]), (example, body)
        assert example != "joke" or body in JOKES, body
    assert len(sent) == len(examples) and NoLlm.calls == 0


# The start of the answer to each topic page example, on the fake services.
PAGE_ANSWERS = {
    "tide": "Tides, West Tampa, Hillsborough River, FL: low Mon 6:54 AM -0.4 ft",
    "sun": "Sun here tomorrow: rise 7:17 AM, set 5:39 PM",
    "uv": "UV here: 0 now (low)",
    "air": "Air quality here: AQI 49 (good)",
    "quake": "M2.5+ quakes, past day: 4; biggest M5.8",
    "quake in Miami": "No M2.5+ quakes in Miami in the past day (USGS).",
    "tide in Miami": "Tides, Miami Miamarina, Biscayne Bay, FL: low Mon 6:54 AM -0.4 ft",
    "sun in Miami": "Sun in Miami, FL tomorrow: rise 7:17 AM",
    "uv in Miami": "UV in Miami, FL: 0 now (low)",
    "air in Miami": "Air quality in Miami, FL: AQI 49 (good)",
    "storms": "Active storms (2): Hurricane Beryl (cat 3) 115 mph",
    "kp": "Kp 3.0 now (quiet)",
    "solar": "Solar: SFI 84, SN 35, A 5, K 1.",
    "bands": "HF bands day/night: 80-40m Fair/Good",
    "launch": "Next from Florida: Falcon 9 Starlink 10-30",
    "iss": "ISS now: over 43.3N 51.3E",
    "flight AA100": "AAL100 (B77W) is on the ground",
    "call W1AW": "W1AW: ARRL HQ OPERATORS CLUB (club)",
    "define ephemeral": "ephemeral (n.): Something which lasts for a short period of time",
    "wiki Ada Lovelace": "Ada Lovelace was an English mathematician.",
    "score dolphins": "Dolphins (1-13) final: MIA 7 @ GB 28.",
    "meshmap": "Mesh nodes within 30 mi of here: 2.",
    "distance Miami to Orlando": "Miami, FL to Orlando, FL: 204 mi (329 km), heading 339 (NNW).",
    "los 30 6": "Line of sight, 30 ft and 6 ft antennas: about 11.2 mi",
    "fresnel 10": "Fresnel, 10 mi at 910.525 MHz: radius 119 ft",
    "wavelength 915": "915 MHz: wavelength 32.8 cm",
    "grid EL87": "EL87 center: 27.5000N 83.0000W.",
    "grid 27.95 -82.46": "Grid for 27.95, -82.46: EL87sw.",
    "dbm 30": "30 dBm = 1 W.",
    "5 w to dbm": "5 W = 37 dBm.",
    "crypto": "Bitcoin: $88,123.00 USD",
    "metals": "Per troy oz: Gold $3,657.75",
    "stock TSLA": "Tesla (TSLA): $393.33, +4.60%",
    "market": "S&P 500 6,812.60, +0.33%; Dow 48,134.90, -0.34%; Nasdaq 23,195.20, +0.80%",
    "rates": "Treasury yields: 3m 3.61%, 5y 3.72%, 10y 4.13%, 30y 4.79%",
    "oil": "WTI crude $58.42, +0.71%; Brent crude $62.17, +0.44%",
    "100 usd in eur": "100 USD = 93.62 EUR (1 USD = 0.9362 EUR)",
    "time Tokyo": "Tokyo: 9:09 AM Mon Dec 21 (JST)",
    "72f in c": "72F = 22.2C",
    "15% of 80": "15% of 80 = 12",
    "days until christmas": "5 days until Christmas (Fri Dec 25, 2026).",
    "holidays": "Next: Christmas Fri Dec 25 (5 days)",
    "joke": "",  # one of JOKES, checked below
    "moon": "Moon: waxing gibbous",
}


# ---------------------------------------------------------------- instant
def test_holidays():
    assert local_answer("holidays", NOW_ET) == (
        "Next: Christmas Fri Dec 25 (5 days), New Year's Day Fri Jan 1 (12), MLK Day Mon Jan 18 (29)."
    )
    xmas = datetime(2026, 12, 25, 9, 0, tzinfo=ET)
    assert local_answer("next holiday", xmas).startswith("Next: Christmas Fri Dec 25 (today)")


@pytest.mark.parametrize(
    ("year", "day"),
    [
        (2024, date(2024, 3, 31)),
        (2026, date(2026, 4, 5)),
        (2027, date(2027, 3, 28)),
        (2000, date(2000, 4, 23)),
    ],
)
def test_easter(year, day):
    assert easter(year) == day


def test_moving_holidays_2027():
    days = dict(next_holidays(date(2027, 1, 2), count=12))
    assert days["MLK Day"] == date(2027, 1, 18)
    assert days["Presidents Day"] == date(2027, 2, 15)
    assert days["Mother's Day"] == date(2027, 5, 9)
    assert days["Memorial Day"] == date(2027, 5, 31)
    assert days["Father's Day"] == date(2027, 6, 20)
    assert days["Labor Day"] == date(2027, 9, 6)
    assert days["Columbus Day"] == date(2027, 10, 11)


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        # 1.41 x (sqrt 30 + sqrt 6) = 11.2 mi (k=4/3 radio horizon)
        (
            "los 30 6",
            "Line of sight, 30 ft and 6 ft antennas: about 11.2 mi (18 km) over smooth earth, k=4/3.",
        ),
        # r = 17.32 sqrt(16.09 km / (4 x 0.9105 GHz)) = 36.4 m = 119 ft; 60% = 72 ft;
        # bulge = d^2 / (8 k R) = 3.81 m = 12.5 ft
        (
            "fresnel 10",
            "Fresnel, 10 mi at 910.525 MHz: radius 119 ft; keep 60% (72 ft) clear, "
            "plus 12.5 ft earth bulge mid-path.",
        ),
        # 299.792458 / 915 = 0.3276 m
        (
            "wavelength 915",
            "915 MHz: wavelength 32.8 cm (12.9 in); 1/4 wave 8.2 cm (3.2 in), "
            "1/2 wave 16.4 cm (6.4 in) (free space).",
        ),
        ("grid 27.9506 -82.4572", "Grid for 27.9506, -82.4572: EL87sw."),
        ("grid EL87sw", "EL87sw center: 27.9375N 82.4583W."),
        ("30 dbm in watts", "30 dBm = 1 W."),
        ("5 w in dbm", "5 W = 37 dBm."),
        ("100 mw to dbm", "100 mW = 20 dBm."),
        ("convert 30 c", "30C = 86F"),
    ],
)
def test_radio_math(question, answer):
    assert short(local_answer(question, NOW_ET)) == answer


def test_maidenhead_by_hand():
    # W1AW: callook's own grid for 41.714707, -72.728411
    assert maidenhead(41.714707, -72.728411) == "FN31pr"
    assert maidenhead(27.9506, -82.4572) == "EL87sw"
    assert grid_center("FN31") == (41.5, -73.0)


def test_distance_math():
    assert kw._km(0, 0, 1, 0) == pytest.approx(111.19, abs=0.01)
    assert kw._bearing(0, 0, 1, 0) == pytest.approx(0)
    assert kw._bearing(0, 0, 0, 1) == pytest.approx(90)
    assert kw.compass(337.5) == "NNW"
    assert kw.compass(350) == "N"
    assert kw.compass(100, 8) == "E"
    assert kw._rough(3) == "under 5 mi"
    assert kw._rough(30) == "about 20 mi"  # 18.6 mi, in 5-mile steps


def test_cap_cuts_at_a_word():
    text = "word " * 40
    assert kw._cap(text) == short(kw._cap(text))
    assert kw._cap(text).endswith("word...")


# ---------------------------------------------------------------- parsers
def test_parse_tides():
    after = datetime(2026, 12, 21, 7, 0)
    events = kw.parse_tides(TIDES, after)
    assert events[0] == (datetime(2026, 12, 21, 14, 22), 1.455, "H")
    assert len(events) == 4  # through the next morning
    with pytest.raises(FetchError):
        kw.parse_tides({"error": {"message": "No data"}}, after)


def test_nearest_tide_station():
    station, km = kw.nearest_station(*MY)
    assert station[2] == "FL" and km < 30


def test_parse_sun_after_sunset_is_tomorrow():
    day, rise, sets = kw.parse_sun(SUN, NOW)
    assert (day, rise, sets) == (1, datetime(2026, 12, 21, 7, 17), datetime(2026, 12, 21, 17, 39))
    noon = datetime(2026, 12, 20, 12, 0, tzinfo=ET).timestamp()
    assert kw.parse_sun(SUN, noon)[0] == 0


def test_levels():
    assert [kw.uv_level(x) for x in (0, 3, 6, 8, 11)] == [
        "low",
        "moderate",
        "high",
        "very high",
        "extreme",
    ]
    assert [kw.aqi_level(x) for x in (49, 51, 120, 180, 250, 400)] == [
        "good",
        "moderate",
        "unhealthy for sensitive groups",
        "unhealthy",
        "very unhealthy",
        "hazardous",
    ]
    assert [kw.kp_level(x) for x in (3, 4, 5, 8, 9.3)] == [
        "quiet",
        "active",
        "G1 storm",
        "G4 storm",
        "G5 storm",
    ]


def test_parse_quakes():
    quakes = kw.parse_quakes(QUAKES)
    assert [q[0] for q in quakes] == [4.4, 3.5, 2.9, 5.8]
    assert quakes[0][1:] == ("Banda Sea", 1797806025.79, -6.429, 129.1208)
    assert [q[1] for q in quakes if kw._area("california").search(q[1])] == [
        "11 km SSW of Tres Pinos, CA"
    ]
    assert [q[1] for q in quakes if kw._area("ak").search(q[1])] == [
        "26 km SSE of Denali National Park, Alaska"
    ]


def test_parse_storms():
    lines = kw.parse_storms(STORMS, kw.DEFAULT_PLACE)
    # nearest first; 100 kt = cat 3, 115 mph; 45 kt = 50 mph
    assert lines[0].startswith("Hurricane Beryl (cat 3) 115 mph, ")
    assert lines[0].endswith(" mi from Tampa, FL")
    assert lines[1].startswith("Tropical Storm Acme 50 mph, ")
    assert kw.parse_storms({"activeStorms": []}, kw.DEFAULT_PLACE) == []
    assert [kw._hurricane_cat(k) for k in (64, 83, 96, 113, 137)] == [1, 2, 3, 4, 5]


def test_parse_kp_both_shapes():
    assert kw.parse_kp(KP)[-1] == ("2026-12-20T21:00:00", 3.0)
    assert kw.parse_kp(KP_ROWS) == [
        ("2026-12-20 18:00:00.000", 1.33),
        ("2026-12-20 21:00:00.000", 8.0),
    ]
    with pytest.raises(FetchError):
        kw.parse_kp([["time_tag", "Kp"]])


def test_parse_solar():
    s = kw.parse_solar(SOLAR)
    assert (s["sfi"], s["sn"], s["a"], s["k"]) == ("84", "35", "5", "1")
    assert s["bands"]["80-40m"] == {"day": "Fair", "night": "Good"}
    for evil in (
        '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><solar>&a;</solar>',
        "<!ENTITY x SYSTEM 'file:///etc/passwd'>",
    ):
        with pytest.raises(FetchError):
            kw.parse_solar(evil)


def test_parse_launches():
    lines = kw.parse_launches(LAUNCHES, ET, world=False, now=NOW)
    assert lines == [
        "Falcon 9 Starlink 10-30, Tue Dec 22 ~6 AM, SLC-40 (go)",
        "Atlas V N22 Starliner-1, Tue Jan 19 2:35 PM ET, SLC-41",
        "Mystery Rocket Test, NET Jan",
    ]
    world = kw.parse_launches(LAUNCHES, ET, world=True, now=NOW)
    assert world[0].endswith(", Cape Canaveral SFS (go)")
    assert world[-1] == "Mystery Rocket Test, NET Jan, Unknown Location"


@pytest.mark.parametrize(
    ("text", "callsign"),
    [
        ("AA100", "AAL100"),
        ("aa 100", "AAL100"),
        ("AAL100", "AAL100"),
        ("dl2345", "DAL2345"),
        ("B6 23", "JBU23"),
        ("N123AB", "N123AB"),
        ("hello", None),
        ("100", None),
    ],
)
def test_flight_callsign(text, callsign):
    assert kw.flight_callsign(text) == callsign


def test_parse_flight():
    here = Place("here", 28.0, -82.5, here=True)
    assert kw.parse_flight(FLIGHT_GROUND, "AAL100", here) == (
        "AAL100 (B77W) is on the ground, near 40.6N 73.8W, about 1,005 mi from here."
    )
    air = kw.parse_flight(FLIGHT_AIR, "DAL2345", here)
    assert air.startswith("DAL2345 (A321): 35,000 ft, 452 kt, heading 187, near 30.1N 81.2W, ")
    assert kw.parse_flight({"ac": []}, "UAL1", here) == (
        "UAL1 isn't showing in the air right now (live ADS-B)."
    )


def test_ham_callsign():
    assert kw.ham_callsign("w1aw") == "W1AW"
    assert kw.ham_callsign("kk4abc/m") == "KK4ABC"
    assert kw.ham_callsign("mom") is None


def test_parse_callook():
    assert kw.parse_callook(CALLOOK_PERSON, "KK4ABC") == (
        "KK4ABC: Doe, Jane Q, Extra class, Springfield, FL, grid EM70ed, expires 05/01/2030."
    )
    assert kw.parse_callook(CALLOOK_CLUB, "W1AW") == (
        "W1AW: ARRL HQ OPERATORS CLUB (club), Newington, CT, grid FN31pr, expires 02/26/2031."
    )
    assert kw.parse_callook(CALLOOK_BAD, "KK4ZZZ") == (
        "KK4ZZZ isn't in the FCC database (US calls only)."
    )


def test_parse_definition():
    assert kw.parse_definition(DEFINE, "ephemeral") == (
        "ephemeral (n.): Something which lasts for a short period of time; "
        "(adj.) Lasting for a short period of time."
    )
    not_found = {"title": "No Definitions Found", "message": "Sorry pal"}
    assert kw.parse_definition(not_found, "zzqx") is None


def test_wiki_sentences():
    text = (
        "Ada Lovelace (1815-1852) was an English mathematician and writer. She is chiefly "
        "known for her work on the Analytical Engine. Her notes include the first algorithm."
    )
    assert short(kw._sentences(text)) == (
        "Ada Lovelace was an English mathematician and writer. "
        "She is chiefly known for her work on the Analytical Engine."
    )
    assert kw._sentences("x" * 300).endswith("...")


@pytest.mark.parametrize(
    ("text", "league", "team_id"),
    [
        ("dolphins", "nfl", "15"),
        ("the fins", "nfl", "15"),
        ("hurricanes", "cfb", "2390"),
        ("panthers", "nhl", "26"),
        ("heat", "nba", "14"),
        ("marlins", "mlb", "28"),
        ("inter miami", "mls", "20232"),
        ("lakers", "nba", None),
    ],
)
def test_resolve_team(text, league, team_id):
    found = kw.resolve_team(text)
    assert found is not None and found[0] == league
    if team_id:
        assert found[1][0] == team_id


def test_resolve_team_league_words():
    assert kw.resolve_team("panthers nfl")[1][1] == "CAR"
    assert kw.resolve_team("nfl") == ("nfl", None)
    assert kw.resolve_team("fresnel") is None
    assert kw.resolve_team("") is None


class TestTeamReply:
    def test_final_today_then_the_next_from_the_schedule(self):
        out = kw.team_reply(dolphins(GB_FINAL), NOW, ET, SCHEDULE, name="Dolphins")
        assert out == "Dolphins (1-13) final: MIA 7 @ GB 28. Next: vs LAC, Sun Dec 27 1:00 PM ET"

    def test_played_days_ago(self):
        tue = datetime(2026, 12, 22, 12, 0, tzinfo=ET).timestamp()
        assert kw.team_reply(dolphins(GB_FINAL), tue, ET, SCHEDULE) == (
            "Dolphins (1-13): no game today. Next: vs LAC, Sun Dec 27 1:00 PM ET"
        )
        assert kw.team_reply(dolphins(GB_FINAL), tue, ET) == (
            "Dolphins (1-13): no game today. Last: MIA 7 @ GB 28 (Sun Dec 20)"
        )

    def test_next_game_later(self):
        nxt = game("2026-12-27T18:00Z", "pre", mia_home=True, opp=("24", "LAC"))
        assert kw.team_reply(dolphins(nxt), NOW, ET) == (
            "Dolphins (1-13): no game today. Next: vs LAC, Sun Dec 27 1:00 PM ET"
        )

    def test_game_today(self):
        morning = datetime(2026, 12, 20, 9, 0, tzinfo=ET).timestamp()
        pre = game("2026-12-20T18:00Z", "pre")
        assert kw.team_reply(dolphins(pre), morning, ET) == (
            "Dolphins (1-13) play today: MIA @ GB, 1:00 PM ET"
        )
        live = game("2026-12-20T18:00Z", "in", mia=7, them=21, detail="7:12 - 3rd")
        assert kw.team_reply(dolphins(live), morning, ET) == (
            "Dolphins (1-13): MIA 7 @ GB 21, 7:12 - 3rd"
        )

    def test_time_not_set_yet(self):
        tbd = game("2027-01-10T18:00Z", "pre", opp=("17", "NE"), valid=False)
        assert kw.team_reply(dolphins(tbd), NOW, ET) == (
            "Dolphins (1-13): no game today. Next: at NE, Sun Jan 10"
        )

    def test_nothing_listed(self):
        assert kw.team_reply(dolphins(), NOW, ET) == (
            "Dolphins (1-13): no game today, and no next game listed."
        )
        with pytest.raises(FetchError):
            kw.team_reply({"code": 404}, NOW, ET)


def test_scoreboard_reply():
    assert short(kw.scoreboard_reply(ESPN_NFL, "nfl")).startswith("NFL: ")
    assert kw.scoreboard_reply({"events": []}, "nba") == "NBA: no games on today's scoreboard."


# ---------------------------------------------------------------- the lookups
SKY = ("api.open-meteo.com", "/v1/forecast")
ROUTES = {
    ("api.tidesandcurrents.noaa.gov", "/api/prod/datagetter"): TIDES,
    SKY: SUN,
    ("air-quality-api.open-meteo.com", "/v1/air-quality"): AQI,
    ("earthquake.usgs.gov", "/earthquakes/feed/v1.0/summary/2.5_day.geojson"): QUAKES,
    ("www.nhc.noaa.gov", "/CurrentStorms.json"): STORMS,
    ("services.swpc.noaa.gov", "/products/noaa-planetary-k-index.json"): KP,
    ("www.hamqsl.com", "/solarxml.php"): httpx.Response(200, text=SOLAR),
    ("ll.thespacedevs.com", "/2.3.0/launches/upcoming/"): LAUNCHES,
    ("api.wheretheiss.at", "/v1/satellites/25544"): ISS,
    ("api.adsb.lol", "/v2/callsign/AAL100"): FLIGHT_GROUND,
    ("callook.info", "/W1AW/json"): CALLOOK_CLUB,
    ("callook.info", "/KK4ZZZ/json"): CALLOOK_BAD,
    ("api.dictionaryapi.dev", "/api/v2/entries/en/ephemeral"): DEFINE,
    ("geocoding-api.open-meteo.com", "/v1/search"): GEO,
    ("site.api.espn.com", "/apis/site/v2/sports/football/nfl/teams/15"): dolphins(GB_FINAL),
    ("site.api.espn.com", "/apis/site/v2/sports/football/nfl/teams/15/schedule"): SCHEDULE,
    ("site.api.espn.com", "/apis/site/v2/sports/football/nfl/scoreboard"): ESPN_NFL,
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("question", "reply"),
    [
        (
            "tide",
            "Tides, West Tampa, Hillsborough River, FL: low Mon 6:54 AM -0.4 ft, "
            "high Mon 2:22 PM 1.5 ft, low Mon 4:03 PM 0.9 ft",
        ),
        ("sun", "Sun here tomorrow: rise 7:17 AM, set 5:39 PM, 10h 22m of daylight."),
        (
            "sunrise in tampa",
            "Sun in Tampa, FL tomorrow: rise 7:17 AM, set 5:39 PM, 10h 22m of daylight.",
        ),
        ("uv", "UV here: 0 now (low), tomorrow's max 2.5 (low)."),
        ("air quality", "Air quality here: AQI 49 (good), PM2.5 15.1 ug/m3."),
        (
            "quakes",
            "M2.5+ quakes, past day: 4; biggest M5.8 South Sandwich Islands region, 23h ago; "
            "latest M4.4 Banda Sea, 2h ago",
        ),
        (
            "quakes in california",
            "M2.5+ quakes in California, past day: 1; biggest M2.9 11 km SSW of Tres Pinos, CA, 9h ago",
        ),
        ("quakes in japan", "No M2.5+ quakes in Japan in the past day (USGS)."),
        ("kp", "Kp 3.0 now (quiet), max 3.0 in the past day. Aurora in Florida needs Kp 8+."),
        (
            "solar",
            "Solar: SFI 84, SN 35, A 5, K 1. Day/night: 80-40m Fair/Good, 30-20m Fair/Fair, "
            "17-15m Poor/Poor, 12-10m Poor/Poor",
        ),
        (
            "band conditions",
            "HF bands day/night: 80-40m Fair/Good, 30-20m Fair/Fair, 17-15m Poor/Poor, "
            "12-10m Poor/Poor | SFI 84, K 1",
        ),
        (
            "iss",
            "ISS now: over 43.3N 51.3E, 262 mi up, 17,144 mph, in Earth's shadow, "
            "about 6,705 mi from here.",
        ),
        (
            "flight aa100",
            "AAL100 (B77W) is on the ground, near 40.6N 73.8W, about 1,005 mi from here.",
        ),
        (
            "call w1aw",
            "W1AW: ARRL HQ OPERATORS CLUB (club), Newington, CT, grid FN31pr, expires 02/26/2031.",
        ),
        ("call kk4zzz", "KK4ZZZ isn't in the FCC database (US calls only)."),
        (
            "define ephemeral",
            "ephemeral (n.): Something which lasts for a short period of time; "
            "(adj.) Lasting for a short period of time.",
        ),
        (
            "score dolphins",
            "Dolphins (1-13) final: MIA 7 @ GB 28. Next: vs LAC, Sun Dec 27 1:00 PM ET",
        ),
    ],
)
async def test_keyword_lookups(question, reply):
    look, _ = session(ROUTES)
    f = await ask(look, question)
    assert f.ok and short(f.best) == reply


@pytest.mark.asyncio
async def test_storms_and_launches_fit_one_reply():
    look, _ = session(ROUTES)
    storms = await ask(look, "storms")
    assert short(storms.best).startswith(
        "Active storms (2): Hurricane Beryl (cat 3) 115 mph, about "
    )
    launch = await ask(look, "launches")
    assert short(launch.best).startswith(
        "Next from Florida: Falcon 9 Starlink 10-30, Tue Dec 22 ~6 AM, SLC-40 (go)"
    )


@pytest.mark.asyncio
async def test_launches_ask_florida_pads_and_cache_longer():
    look, api = session(ROUTES)
    await ask(look, "launch")
    params = api.requests[-1].url.params
    assert params["location__ids"] == kw.FLORIDA_SITES == "12,27"
    await ask(look, "launches worldwide")
    assert "location__ids" not in api.requests[-1].url.params
    assert kw.SLOW_TTL["ll.thespacedevs.com"] == 900 and kw.TTL_SECONDS == 600


@pytest.mark.asyncio
async def test_no_place_and_no_station():
    look, _ = session({("geocoding-api.open-meteo.com", "/v1/search"): {"results": []}})
    f = await ask(look, "tide for zzqqx")
    assert f.ok and f.best == "Can't find a place called zzqqx."
    paris = {
        "results": [
            {
                "name": "Paris",
                "latitude": 48.85,
                "longitude": 2.35,
                "country_code": "FR",
                "country": "France",
                "timezone": "Europe/Paris",
            }
        ]
    }
    look, _ = session({("geocoding-api.open-meteo.com", "/v1/search"): paris})
    f = await ask(look, "tide in paris")
    assert f.best == "No NOAA tide station within 100 mi of Paris, France."


ZIP_LA = {
    "post code": "90001",
    "places": [
        {
            "place name": "Los Angeles",
            "longitude": "-118.2479",
            "latitude": "33.9731",
            "state": "California",
            "state abbreviation": "CA",
        }
    ],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("zone", [{"timezone": "America/Los_Angeles"}, {"error": True}, "down"])
async def test_a_zip_code_the_geocoder_lacks(zone):
    def forecast(request):
        assert request.url.params["timezone"] == "auto"
        return httpx.Response(503) if zone == "down" else httpx.Response(200, json=zone)

    look, _ = session(
        {
            ("geocoding-api.open-meteo.com", "/v1/search"): {"generationtime_ms": 0.1},
            ("api.zippopotam.us", "/us/90001"): ZIP_LA,
            ("api.open-meteo.com", "/v1/forecast"): forecast,
            ("api.tidesandcurrents.noaa.gov", "/api/prod/datagetter"): TIDES,
        }
    )
    if zone != {"timezone": "America/Los_Angeles"}:  # which tides are still to come?
        with pytest.raises(kw.FetchError):
            await kw._tide(look, "90001")
    else:
        assert (await kw._tide(look, "90001")).startswith("Tides, ")
    place = await kw._place(look, "90001-1234")
    assert place is not None and place.label == "Los Angeles, CA"
    assert (place.lat, place.lon) == (33.9731, -118.2479)
    assert place.tz == (zone["timezone"] if isinstance(zone, dict) and "timezone" in zone else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [httpx.Response(404, json={}), {}, {"places": [{}]}])
async def test_no_such_zip_code(answer):
    look, _ = session(
        {
            ("geocoding-api.open-meteo.com", "/v1/search"): {},
            ("api.zippopotam.us", "/us/99999"): (lambda request: answer)
            if isinstance(answer, httpx.Response)
            else answer,
        }
    )
    f = await ask(look, "tide for 99999")
    assert f.best == "Can't find a place called 99999."


@pytest.mark.asyncio
async def test_unknown_word_falls_back_to_wikipedia():
    wiki_search = ["meshcore", ["MeshCore"], [""], ["https://en.wikipedia.org/wiki/MeshCore"]]
    summary = {
        "type": "standard",
        "title": "MeshCore",
        "extract": "MeshCore is a LoRa mesh radio firmware. It routes text between small radios.",
    }
    look, api = session(
        {
            ("en.wikipedia.org", "/w/api.php"): wiki_search,
            ("en.wikipedia.org", "/api/rest_v1/page/summary/MeshCore"): summary,
        }
    )
    f = await ask(look, "define meshcore")  # the dictionary says 404
    assert short(f.best) == (
        "MeshCore is a LoRa mesh radio firmware. It routes text between small radios."
    )
    assert api.hosts() == ["api.dictionaryapi.dev", "en.wikipedia.org", "en.wikipedia.org"]


@pytest.mark.asyncio
async def test_distance_between_two_places_and_from_here():
    def geocode(request):
        name = request.url.params["name"].lower()
        spots = {
            "miami": ("Miami", 25.7743, -80.1937),
            "orlando": ("Orlando", 28.5383, -81.3792),
        }
        n, lat, lon = spots[name]
        row = {
            "name": n,
            "latitude": lat,
            "longitude": lon,
            "country_code": "US",
            "admin1": "Florida",
            "timezone": "America/New_York",
        }
        return httpx.Response(200, json={"results": [row]})

    look, _ = session({("geocoding-api.open-meteo.com", "/v1/search"): geocode})
    f = await ask(look, "distance miami to orlando")
    # haversine 329 km = 204 mi; initial bearing 339 (NNW)
    assert short(f.best) == "Miami, FL to Orlando, FL: 204 mi (329 km), heading 339 (NNW)."
    f = await ask(look, "distance to orlando")
    # from here (28.0, -82.5): 78 mi, in 5-mile steps; bearing 61, 8 points
    assert short(f.best) == "Orlando, FL is about 80 mi NE of here."
    f = await ask(look, "distance miami to miami")
    assert f.best == "That is the same place."


@pytest.mark.asyncio
async def test_meshmap_is_local_and_rough_from_here():
    mesh = Mesh()
    look, api = session(mesh=mesh)
    look.local_only = True  # a mesh question: no outside lookup at all
    f = await ask(look, "meshmap")
    assert short(f.best) == (
        "Mesh nodes within 30 mi of here: 2. Closest: Acme Ridge about 5 mi, Ada about 15 mi"
    )
    assert api.requests == []
    assert mesh.calls == [NOW - 7 * 86400]
    look, _ = session(mesh=mesh, here=None)
    f = await ask(look, "meshmap")
    assert f.best.startswith("Mesh nodes within 30 mi of Tampa, FL: 2. Closest: Acme Ridge ")


@pytest.mark.asyncio
async def test_the_cache_saves_a_second_call():
    look, api = session(ROUTES)
    await ask(look, "kp")
    await ask(look, "kp")
    assert len(api.requests) == 1
    kw.clear_cache()
    await ask(look, "kp")
    assert len(api.requests) == 2


@pytest.mark.asyncio
async def test_failed_fetches_are_not_cached():
    look, api = session({("api.wheretheiss.at", "/v1/satellites/25544"): httpx.Response(503)})
    assert not (await ask(look, "iss")).ok
    assert not (await ask(look, "iss")).ok
    assert len(api.requests) == 2


@pytest.mark.asyncio
async def test_outside_apis_get_our_position_rounded():
    look, api = session(ROUTES, here=HERE)
    await ask(look, "sun")
    params = api.requests[-1].url.params
    assert (params["latitude"], params["longitude"]) == ("28.0000", "-82.5000")
    assert "28.0012" not in str(api.requests[-1].url)


def test_every_keyword_host_is_allowed():
    hosts = {
        "api.tidesandcurrents.noaa.gov",
        "api.open-meteo.com",
        "air-quality-api.open-meteo.com",
        "geocoding-api.open-meteo.com",
        "api.zippopotam.us",
        "earthquake.usgs.gov",
        "www.nhc.noaa.gov",
        "services.swpc.noaa.gov",
        "www.hamqsl.com",
        "ll.thespacedevs.com",
        "api.wheretheiss.at",
        "api.adsb.lol",
        "callook.info",
        "api.dictionaryapi.dev",
        "en.wikipedia.org",
        "site.api.espn.com",
    }
    assert hosts <= set(lookup.API_HOSTS)


@pytest.mark.asyncio
async def test_keyword_tools_are_not_offered_to_the_model():
    assert KEYWORD_TOOLS == kw.KINDS
    assert not KEYWORD_TOOLS & TOOL_NAMES
    look, api = session(ROUTES)
    assert await look.call("tide", {"arg": ""}) == "(unknown tool)"
    assert api.requests == []


# ---------------------------------------------------------------- on air
YAHOO = "query1.finance.yahoo.com"


def yields():
    out = {}
    for sym, price in (("^IRX", 3.61), ("^FVX", 3.72), ("^TNX", 4.13), ("^TYX", 4.79)):
        out[(YAHOO, f"/v8/finance/chart/{sym}")] = chart(
            symbol=sym, currency="USD", instrumentType="INDEX", regularMarketPrice=price
        )
    return out


def _geocode(request):
    """Miami and Orlando where they are; any other name is Tampa."""
    spots = {"miami": ("Miami", 25.7743, -80.1937), "orlando": ("Orlando", 28.5383, -81.3792)}
    found = spots.get(request.url.params["name"].lower())
    if found is None:
        return httpx.Response(200, json=GEO)
    n, lat, lon = found
    row = {
        "name": n,
        "latitude": lat,
        "longitude": lon,
        "country_code": "US",
        "admin1": "Florida",
        "timezone": "America/New_York",
    }
    return httpx.Response(200, json={"results": [row]})


def _quote(symbol, name, kind, price, previous):
    return chart(
        symbol=symbol,
        shortName=name,
        currency="USD",
        instrumentType=kind,
        regularMarketPrice=price,
        chartPreviousClose=previous,
        regularMarketTime=FRI_CLOSE,
    )


# Wikipedia, Yahoo quotes and named places for the topic page examples.
PAGE_ROUTES = {
    ("geocoding-api.open-meteo.com", "/v1/search"): _geocode,
    ("en.wikipedia.org", "/w/api.php"): [
        "ada lovelace",
        ["Ada Lovelace"],
        [""],
        ["https://en.wikipedia.org/wiki/Ada_Lovelace"],
    ],
    ("en.wikipedia.org", "/api/rest_v1/page/summary/Ada_Lovelace"): {
        "title": "Ada Lovelace",
        "extract": "Ada Lovelace was an English mathematician.",
    },
    (YAHOO, "/v8/finance/chart/TSLA"): TSLA,
    (YAHOO, "/v8/finance/chart/^GSPC"): _quote("^GSPC", "S&P 500", "INDEX", 6812.6, 6790.1),
    (YAHOO, "/v8/finance/chart/^DJI"): _quote("^DJI", "Dow Jones", "INDEX", 48134.9, 48300.2),
    (YAHOO, "/v8/finance/chart/^IXIC"): _quote("^IXIC", "Nasdaq", "INDEX", 23195.2, 23010.7),
    (YAHOO, "/v8/finance/chart/CL=F"): _quote("CL=F", "Crude Oil Feb 27", "FUTURE", 58.42, 58.01),
    (YAHOO, "/v8/finance/chart/BZ=F"): _quote("BZ=F", "Brent Crude Oil", "FUTURE", 62.17, 61.9),
    (YAHOO, "/v8/finance/chart/USDEUR=X"): chart(
        symbol="EUR=X", currency="EUR", instrumentType="CURRENCY", regularMarketPrice=0.9362
    ),
}


def on_air():
    s = on_settings(
        commands={"ask": True, "help": True},
        limits={
            "global_seconds": 0,
            "per_user_seconds": 0,
            "per_channel_seconds": 0,
            "llm_user_daily": 0,
            "llm_global_daily": 0,
        },
        timezone="America/New_York",
    )
    eng, _, sent = make_engine(s)
    eng.wall = lambda: NOW
    eng.llm = NoLlm()
    eng.radio_location = lambda: MY
    eng.mesh = Mesh()
    routes = {
        **ROUTES,
        **yields(),
        **PAGE_ROUTES,
        ("api.gold-api.com", "/price/XAU"): GOLD,
        ("api.gold-api.com", "/price/XAG"): {
            **GOLD,
            "name": "Silver",
            "symbol": "XAG",
            "price": 66.1,
        },
        ("api.gold-api.com", "/price/XPT"): {
            **GOLD,
            "name": "Platinum",
            "symbol": "XPT",
            "price": 1702.4,
        },
        ("api.coingecko.com", "/api/v3/simple/price"): {
            "bitcoin": {"usd": 88123},
            "ethereum": {"usd": 3021.5},
            "solana": {"usd": 127.42},
        },
    }
    eng.lookups, api, _ = lookups(routes)
    return eng, sent, api


@pytest.mark.asyncio
@pytest.mark.usefixtures("bot_db")
async def test_keyword_asks_on_air_skip_the_llm_and_its_caps():
    NoLlm.calls = 0
    eng, sent, _ = on_air()
    expect = {
        "ask tide": "Tides, West Tampa, Hillsborough River",
        "ask sun?": "Sun here tomorrow: rise 7:17 AM",
        "ask iss": "ISS now: over 43.3N 51.3E",
        "ask kp": "Kp 3.0 now (quiet)",
        "ask holidays": "Next: Christmas Fri Dec 25 (5 days)",
        "ask fresnel 10": "Fresnel, 10 mi at 910.525 MHz",
        "ask los 30 6": "Line of sight, 30 ft and 6 ft antennas",
        "ask metals": "Per troy oz: Gold $3,657.75, Silver $66.10, Platinum $1,702.40",
        "ask rates": "Treasury yields: 3m 3.61%, 5y 3.72%, 10y 4.13%, 30y 4.79%",
        "ask crypto": "Bitcoin",
        "ask meshmap": "Mesh nodes within 30 mi of here: 2.",
        "ask score dolphins": "Dolphins (1-13) final: MIA 7 @ GB 28.",
    }
    for question, start in expect.items():
        out = await eng.process(chan(question))
        assert out.decision == policy.REPLIED, question
        text = sent[-1][1]
        assert text.startswith("@[Ada] bot: "), text
        body = short(text.removeprefix("@[Ada] bot: "))
        assert body.startswith(start), (question, body)
    assert len(sent) == len(expect)
    assert NoLlm.calls == 0
    # an ordinary question still meets the cap of 0
    out = await eng.process(chan("ask what is meshcore"))
    assert out.decision == policy.RATE_LIMITED and len(sent) == len(expect)


@pytest.mark.asyncio
@pytest.mark.usefixtures("bot_db")
async def test_a_keyword_lookup_that_fails_says_busy():
    eng, sent, _ = on_air()
    eng.lookups, _, _ = lookups(
        {("api.wheretheiss.at", "/v1/satellites/25544"): httpx.Response(500)}
    )
    out = await eng.process(chan("ask iss"))
    assert out.decision == policy.REPLIED
    assert sent[-1][1].endswith("busy, ask again in a minute")


@pytest.mark.asyncio
@pytest.mark.usefixtures("bot_db")
async def test_an_llm_question_is_not_a_keyword_on_air():
    NoLlm.calls = 0
    eng, sent, api = on_air()
    for question in ("ask what time is the dolphins game", "ask how to make a fire"):
        out = await eng.process(chan(question))
        assert out.decision == policy.RATE_LIMITED  # the LLM cap (0), not a lookup
    assert sent == [] and api.requests == [] and NoLlm.calls == 0


@pytest.mark.asyncio
async def test_positioned_reads_contacts_with_a_position(test_db, monkeypatch):
    from app.repository import contacts as contacts_repo

    monkeypatch.setattr(contacts_repo, "db", test_db)
    rows = [
        ("aa" * 32, "Acme Ridge", 2, 27.9, -82.4, NOW - 60),
        ("bb" * 32, "No Spot", 1, None, None, NOW - 60),
        ("cc" * 32, "Zero", 1, 0.0, 0.0, NOW - 60),
        ("dd" * 32, "Old", 1, 28.0, -82.5, NOW - 30 * 86400),
    ]
    async with test_db.tx() as conn:
        for r in rows:
            await conn.execute(
                "INSERT INTO contacts (public_key, name, type, lat, lon, last_seen)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                r,
            )
    found = await MeshInfo().positioned(since=NOW - 7 * 86400)
    assert [(h.name, h.lat, h.lon) for h in found] == [("Acme Ridge", 27.9, -82.4)]


# ---------------------------------------------------------------- help
def fits_one_message(texts, name, *, channel=True):
    for t in texts:
        assert blen(t) + prefix_bytes(name, is_channel=channel) <= MAX_PAYLOAD_BYTES, t


LIST = "ping, test, path, weather, ask, nodes, repeaters, whois"
HELP_ASK = [
    "ask anything, 135 chars | extras: tide sun uv air quake storms kp solar bands launch iss"
    " flight call define wiki score meshmap distance",
    "los fresnel wavelength grid dbm crypto metals stock market rates oil time convert holiday"
    " joke moon | help wx, look, radio, money, misc",
]
PAGES = {
    "wx": "ask tide, sun, uv, air, quake in <place> | storms, kp, solar, bands"
    " | e.g. ask sun in Miami",
    "look": "ask launch, iss, flight AA100, call W1AW, define <word>, wiki <topic>,"
    " score <US team>, meshmap, distance A to B",
    "radio": "ask los 30 6, fresnel 10, wavelength 915, grid <locator or lat lon>,"
    " dbm 30, 5 w to dbm",
    "money": "ask crypto, metals, stock TSLA, market, rates, oil, 100 usd in eur",
    "misc": "ask time Tokyo, 72f in c, 15% of 80, days until christmas, holidays, joke, moon",
}
# "help ask" on a channel with the short names above: each message holds
# 131 bytes of text (155-byte messages), so "distance" starts the second one
# and the topic pointer waits for a DM or shorter names.
CHANNEL_HELP_ASK = [
    HELP_ASK[0].removesuffix(" distance"),
    "distance " + HELP_ASK[1].removesuffix(" | help wx, look, radio, money, misc"),
]
# 31-byte radio and sender names: 81 bytes for the text of each message.
LONG_RADIO = "Acme Outdoor Ridge Repeater 011"
LONG_SENDER = "Bartholomew-Longname-Ridgeway01"
TIGHT_HELP_ASK = [
    "ask anything, 135 chars | extras: tide sun uv air quake storms kp solar bands",
    "launch iss flight call define wiki score meshmap distance los fresnel wavelength",
    "grid dbm crypto metals stock market rates oil time convert holiday joke moon",
]
TIGHT_PAGES = {
    "wx": "ask tide, sun, uv, air, quake in <place> | storms, kp, solar, bands",
    "look": "ask launch, iss, flight AA100, call W1AW, define <word>, wiki <topic>",
    "radio": "ask los 30 6, fresnel 10, wavelength 915, grid <locator or lat lon>, dbm 30",
    "money": PAGES["money"],
    "misc": PAGES["misc"],
}


def switched(eng, **on):
    eng.settings = eng.settings.model_copy(update={"commands": {**eng.settings.commands, **on}})
    return eng


def tight_engine():
    eng, sent = engine()
    eng.radio_name = lambda: LONG_RADIO
    assert blen(LONG_RADIO) == blen(LONG_SENDER) == 31
    return eng, sent


@pytest.mark.asyncio
@pytest.mark.usefixtures("bot_db")
class TestHelp:
    @pytest.mark.parametrize(
        ("ask", "games", "tail"),
        [
            (True, False, " | help ask for extras"),
            (True, True, " | !games | help ask for extras"),
            (False, True, " | !games | help <cmd> for more"),
            (False, False, " | help <cmd> for more"),
        ],
    )
    async def test_bare_help_points_to_the_extras_when_ask_is_on(self, ask, games, tail):
        eng, sent = engine()
        switched(eng, ask=ask, games=games)
        await eng.process(chan("help"))
        listing = LIST if ask else LIST.replace(" ask,", "")
        assert [t for _, t in sent] == [f"@[Ada] bot: {listing}{tail}"]
        fits_one_message([t for _, t in sent], "Acme Base")

    async def test_bare_help_fits_the_tightest_room(self):
        eng, sent = tight_engine()
        switched(eng, games=True)
        await eng.process(chan("help", sender=LONG_SENDER))
        # 31-byte names leave 81 bytes: the full list (86) loses its last
        # command, the pointers stay
        assert blen(f"{LIST} | !games | help ask for extras") == 86
        body = "ping, test, path, weather, ask, nodes, repeaters | !games | help ask for extras"
        assert blen(body) == 79
        assert [t for _, t in sent] == [f"@[{LONG_SENDER}] bot: {body}"]
        fits_one_message([t for _, t in sent], LONG_RADIO)
        # less room still: more commands go from the end, the pointers stay
        s = switched(eng, games=True).settings
        assert reply_help(s, room=78, more=("!games", HELP_EXTRAS)) == (
            "ping, test, path, weather, ask, nodes | !games | help ask for extras"
        )

    async def test_help_ask_is_two_messages_with_every_keyword(self):
        eng, sent = engine()
        await eng.process(chan("help ask"))
        texts = [t for _, t in sent]
        assert texts == [f"@[Ada] bot: {t}" for t in CHANNEL_HELP_ASK]
        assert all(len(t) <= 135 for t in HELP_ASK + CHANNEL_HELP_ASK)
        for parts in (HELP_ASK, CHANNEL_HELP_ASK):
            words = " ".join(parts).split(" | extras: ")[1].split(" | ")[0].split()
            assert words == list(ASK_KEYWORDS)
        fits_one_message(texts, "Acme Base")

    async def test_the_configured_answer_length_is_said(self):
        eng, sent = engine(llm={"answer_max_chars": 120})
        await eng.process(dm("help ask"))
        assert [t for _, t in sent] == [
            "bot: " + HELP_ASK[0].replace("135", "120"),
            "bot: " + HELP_ASK[1],
        ]

    async def test_a_tight_room_keeps_every_keyword_in_a_third_message(self):
        eng, sent = tight_engine()
        await eng.process(chan("help ask", sender=LONG_SENDER))
        texts = [t for _, t in sent]
        assert texts == [f"@[{LONG_SENDER}] bot: {t}" for t in TIGHT_HELP_ASK]
        fits_one_message(texts, LONG_RADIO)
        assert all(blen(t) <= 81 for t in TIGHT_HELP_ASK)
        words = " ".join(TIGHT_HELP_ASK).split(" | extras: ")[1].split()
        assert words == list(ASK_KEYWORDS)

    async def test_help_ask_with_ask_off_is_its_usage_line(self):
        eng, sent = engine()
        switched(eng, ask=False)
        await eng.process(chan("help ask"))
        assert [t for _, t in sent] == [
            "@[Ada] bot: ask <question> (off) - live web answer, 135 chars"
        ]

    @pytest.mark.parametrize("name", list(PAGES))
    async def test_each_topic_page_is_one_message(self, name):
        assert HELP_TOPICS[name] == PAGES[name]
        eng, sent = engine()
        await eng.process(chan(f"help {name}"))
        assert [t for _, t in sent] == [f"@[Ada] bot: {PAGES[name]}"]
        assert len(PAGES[name]) <= 135
        fits_one_message([t for _, t in sent], "Acme Base")
        eng, sent = tight_engine()
        await eng.process(chan(f"Help {name.upper()}?", sender=LONG_SENDER))
        assert [t for _, t in sent] == [f"@[{LONG_SENDER}] bot: {TIGHT_PAGES[name]}"]
        fits_one_message([t for _, t in sent], LONG_RADIO)
        assert PAGES[name].startswith(TIGHT_PAGES[name])

    async def test_topic_pages_need_ask_on(self):
        eng, sent = engine()
        switched(eng, ask=False, games=True)
        # "help wx" and "help money" are the weather and !money commands' help;
        # "help look", "help radio" and "help misc" are no command at all
        for name in ("look", "radio", "misc"):
            ctx = chan(f"help {name}")
            assert eng.command_for(ctx) is None
            assert await eng.process(ctx) is None
        assert eng.command_for(chan("help wx")) == Command("help", "weather")
        assert eng.command_for(chan("help money")) == Command("help", "bal")
        await eng.process(chan("help wx"))
        await eng.process(chan("help money"))
        assert [t for _, t in sent] == [
            "@[Ada] bot: weather <place> - current weather for a place",
            sent[1][1],
        ]
        assert sent[1][1].startswith("@[Ada] bot: !bal")
        # with ask on, the game's help is still "help !money"
        switched(eng, ask=True)
        assert eng.command_for(chan("help !money")) == Command("help", "bal")
        assert eng.command_for(chan("help money")) == Command("help", "money")

    async def test_first_contact_is_one_welcome(self):
        eng, sent = engine(onboarding={"text": "Welcome to the Acme mesh.", "first_contact": True})
        await eng.process(dm("hello there"))
        texts = [t for _, t in sent]
        assert len(texts) == 1
        assert texts == [
            "bot: Welcome to the Acme mesh. Try: ping, test, path, help, weather <place>,"
            " ask <question>, nodes, repeaters, whois <name>"
        ]
        assert not any("extras:" in t for t in texts)


@pytest.mark.parametrize("room", [40, 60, 81, 86, 100, 110, 121, 128, 131, 134, 135, 155, None])
def test_help_ask_always_has_every_keyword(room):
    s = on_settings(commands={"ask": True})
    parts = reply_ask_help(s, room)
    limit = 135 if room is None else min(room, 135)
    assert all(blen(p) <= limit for p in parts)
    body = " ".join(parts).split(" | extras: ", 1)[1].split(" | ")[0]
    assert body.split() == list(ASK_KEYWORDS)
    if room is None or room >= 135:
        assert parts == HELP_ASK
    elif room >= 121:  # two messages hold the keywords only: the pointer goes first
        assert len(parts) == 2 and "help wx" not in parts[-1]
    else:  # a third message rather than a lost keyword
        assert len(parts) >= 3


@pytest.mark.parametrize("room", [40, 60, 81, 86, 100, 131, 135, None])
@pytest.mark.parametrize("name", list(PAGES))
def test_topic_pages_drop_whole_items(name, room):
    text = reply_help_topic(name, room)
    assert blen(text) <= (135 if room is None else min(room, 135))
    assert PAGES[name].startswith(text) and text.startswith("ask ")
    rest = PAGES[name][len(text) :]
    assert rest == "" or rest.startswith((", ", " | "))


# ---------------------------------------------------------------- the public doc
ASK_EXAMPLES_DOC = Path(__file__).resolve().parents[2] / "docs" / "ASK-EXAMPLES.md"


def doc_keyword_lines() -> list[list[str]]:
    """The "Keyword asks" lines of docs/ASK-EXAMPLES.md: each line's `ask ...`
    examples, without "ask "."""
    import re

    text = ASK_EXAMPLES_DOC.read_text(encoding="utf-8")
    section = text.split("## Keyword asks", 1)[1].split("\n## ", 1)[0]
    lines = [ln for ln in section.splitlines() if ln.startswith("- ")]
    return [
        [ex.removeprefix("ask ") for ex in re.findall(r"`(ask [^`]+)`", ln.split(": ")[0])]
        for ln in lines
    ]


def test_the_doc_lists_every_keyword_in_help_order():
    lines = doc_keyword_lines()
    assert len(lines) == len(ASK_KEYWORDS)
    for keyword, examples in zip(ASK_KEYWORDS, lines, strict=True):
        assert examples, keyword
        assert examples[0].lower().split()[0].startswith(keyword), (keyword, examples)


@pytest.mark.asyncio
@pytest.mark.usefixtures("bot_db")
async def test_every_doc_keyword_example_is_a_lookup_on_air():
    NoLlm.calls = 0
    eng, sent, _ = on_air()
    examples = [ex for line in doc_keyword_lines() for ex in line]
    for example in examples:
        assert direct_kind(example) != "", example
        cmd = parse_command(f"ask {example}")
        assert cmd is not None and cmd.name == "ask" and cmd.direct, example
        out = await eng.process(chan(f"ask {example}"))
        assert out.decision == policy.REPLIED, (example, out)
        body = sent[-1][1].removeprefix("@[Ada] bot: ")
        assert "busy" not in body and body not in ASK_HINTS.values(), (example, body)
        print(f"{example!r} -> {body}")
    assert len(sent) == len(examples) and NoLlm.calls == 0


@pytest.mark.asyncio
async def test_the_time_zone_of_a_zip_code_is_asked_for_twice():
    asked = []

    def forecast(_request):
        asked.append(1)
        if len(asked) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"timezone": "America/Los_Angeles"})

    look, _ = session(
        {
            ("geocoding-api.open-meteo.com", "/v1/search"): {"generationtime_ms": 0.1},
            ("api.zippopotam.us", "/us/90001"): ZIP_LA,
            ("api.open-meteo.com", "/v1/forecast"): forecast,
        }
    )
    place = await kw._place(look, "90001")
    assert place is not None and place.tz == "America/Los_Angeles" and len(asked) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first", [{}, {"timezone": "Not/AZone"}, {"timezone": "America"}, {"timezone": 5}]
)
@pytest.mark.parametrize("again", [True, False])
async def test_a_first_answer_without_a_time_zone_is_not_asked_of_the_cache(first, again):
    good = {"timezone": "America/Los_Angeles"}
    asked = []

    def forecast(_request):
        asked.append(1)
        return httpx.Response(200, json=good if again and len(asked) > 1 else first)

    look, _ = session(
        {
            ("geocoding-api.open-meteo.com", "/v1/search"): {"generationtime_ms": 0.1},
            ("api.zippopotam.us", "/us/90001"): ZIP_LA,
            ("api.open-meteo.com", "/v1/forecast"): forecast,
            ("api.tidesandcurrents.noaa.gov", "/api/prod/datagetter"): TIDES,
        }
    )
    place = await kw._place(look, "90001")
    assert place is not None and len(asked) == 2
    assert place.tz == (good["timezone"] if again else None)
    if not again:
        with pytest.raises(kw.FetchError):
            await kw._tide(look, "90001")
