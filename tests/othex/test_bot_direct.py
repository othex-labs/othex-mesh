"""Asks answered without the LLM (1.1.2): math, units, times, countdowns and
dice worked out here; spot prices and market quotes from one live lookup.
None of them count toward the daily ask caps. Also the weather place fixes
and whole-sentence trimming. No network, no real LLM, no radio."""

from __future__ import annotations

import random
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.othex.bot import lookup, policy
from app.othex.bot.commands import parse_command
from app.othex.bot.instant import direct_kind, local_answer
from app.othex.bot.lookup import parse_market, parse_quote, quote_ask
from app.othex.bot.split import cap_answer
from app.othex.bot.weather import place_and_units, split_state
from tests.othex.test_bot import chan, make_engine, on_settings
from tests.othex.test_bot_lookup import lookups
from tests.othex.test_bot_loops import bot_db  # noqa: F401

NOW = datetime(2026, 12, 20, 18, 45, tzinfo=ZoneInfo("America/New_York"))
NO_GAPS = {"global_seconds": 0, "per_user_seconds": 0, "per_channel_seconds": 0}


# ---------------------------------------------------------------- instant
@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("2+2*3", "2+2*3 = 8"),
        ("what is 7 times 8", "7 times 8 = 56"),
        ("whats 2+2?", "2+2 = 4"),
        ("100 - 37", "100 - 37 = 63"),
        ("1,000 * 3", "1,000 * 3 = 3,000"),
        ("2^10", "2^10 = 1,024"),
        ("10 squared", "10 squared = 100"),
        ("square root of 144", "square root of 144 = 12"),
        ("5!", "5! = 120"),
        ("factorial 10", "factorial 10 = 3,628,800"),
        ("1/3 as a decimal", "1/3 as a decimal = 0.33333"),
        ("100/0", "100/0 is undefined (divide by zero)"),
        ("is 97 prime", "Yes, 97 is prime."),
        ("is 91 prime", "No, 91 = 7 x 13."),
        ("15% of 80", "15% of 80 = 12"),
        ("what's 18 percent of 245", "18% of 245 = 44.1"),
        ("tip on $80", "20% tip on $80.00: $16.00, total $96.00"),
        ("72f in c", "72F = 22.2C"),
        ("350f to c", "350F = 176.7C"),
        ("convert 100 km to miles", "100 km = 62.1371 mi"),
        ("how many feet in a mile", "1 mi = 5,280 ft"),
        ("how many cups in a gallon", "1 gal = 16 cups"),
        ("3 cups in oz", "3 cups = 24 fl oz"),
        ("1 gallon in liters", "1 gal = 3.78541 L"),
        ("100 kg in lbs", "100 kg = 220.462 lb"),
        ("time in tokyo", "Tokyo: 8:45 AM Mon Dec 21 (JST)"),
        ("what time is it in london", "London: 11:45 PM Sun Dec 20 (GMT)"),
        ("time utc", "23:45 UTC, Sun Dec 20"),
        ("tampa time", "Tampa: 6:45 PM Sun Dec 20 (EST)"),
        ("days until christmas", "5 days until Christmas (Fri Dec 25, 2026)."),
        ("how long until thanksgiving", "340 days until Thanksgiving (Thu Nov 25, 2027)."),
        ("days until march 1", "71 days until Mar 1 (Mon Mar 1, 2027)."),
    ],
)
def test_instant_answers(question, answer):
    assert local_answer(question, NOW) == answer
    assert direct_kind(question) == "instant"


@pytest.mark.parametrize(
    "question",
    [
        "33602",  # a ZIP code, not a number to read back
        "813-555-1234",  # a phone number
        "33602-1234",
        "12/25",  # a date
        "what is 2+2 and why",
        "what is love",
        "hi",
        "dinner time",
        "9**9**9",  # too big to work out
        "weather Paris",
    ],
)
def test_not_instant(question):
    assert local_answer(question, NOW) is None


def test_coins_and_dice():
    rng = random.Random(7)
    assert local_answer("flip a coin", NOW, rng) in ("Heads!", "Tails!")
    roll = local_answer("roll 3d6", NOW, rng)
    assert roll.startswith("3d6: ") and 3 <= int(roll.rsplit("= ", 1)[1]) <= 18
    assert 1 <= int(local_answer("pick a number between 1 and 10", NOW, rng)) <= 10


# ---------------------------------------------------------------- routing
@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("gold price", "prices"),
        ("what is the current spot price of gold", "prices"),
        ("bitcoin", "prices"),
        ("how much is a bitcoin", "prices"),
        ("btc to usd", "prices"),
        ("tsla", "quote"),
        ("$NVDA", "quote"),
        ("stock quote aapl", "quote"),
        ("apple stock", "quote"),
        ("s&p 500", "quote"),
        ("nasdaq today", "quote"),
        ("oil price", "quote"),
        ("10 year treasury yield", "quote"),
        ("usd to jpy", "quote"),
        ("100 usd in eur", "quote"),
        ("ethereum in euros", "quote"),
        ("how is the market today", "quote"),
        # The model answers these.
        ("price of gold per gram", ""),
        ("gold vs silver ratio", ""),
        ("golf price", ""),
        ("why is tesla stock down", ""),
        ("apple", ""),
        ("what is meshcore", ""),
    ],
)
def test_direct_kind(question, kind):
    assert direct_kind(question) == kind


def test_parse_command_marks_direct_asks():
    assert parse_command("ask 2+2").direct == "instant"
    assert parse_command("Ask gold price").direct == "prices"
    assert parse_command("ask tsla").direct == "quote"
    assert parse_command("ask what is meshcore").direct == ""


@pytest.mark.parametrize("words", ["wiki Ada", "tide near Ada", "weather near Ada", "gold price"])
def test_a_mesh_question_is_never_a_direct_ask(words):
    assert parse_command(f"ask {words}").direct or parse_command(f"ask {words}").name != "ask"
    cmd = parse_command(f"ask {words} on the mesh")
    assert (cmd.name, cmd.direct) == ("ask", "")


def test_quote_symbols():
    assert quote_ask("how is the market today").symbols == ("^GSPC", "^DJI", "^IXIC")
    assert quote_ask("usd to jpy").symbols == ("USDJPY=X",)
    ask = quote_ask("100 usd in eur")
    assert ask.symbols == ("USDEUR=X",) and ask.amount == 100
    assert quote_ask("ethereum in euros").symbols == ("ETH-EUR",)
    assert quote_ask("brent crude price").symbols == ("BZ=F",)
    assert quote_ask("palantir stock").symbols == ("PLTR",)  # listed: no search
    assert quote_ask("palantir") is None  # a bare name may be anything
    assert quote_ask("rocket lab", loose=True).search == "rocket lab"
    assert quote_ask("dow chemical") is None
    assert quote_ask("spacex stock") is None  # not listed: a question for the web


# ---------------------------------------------------------------- quotes
def chart(**meta):
    return {"chart": {"result": [{"meta": meta}], "error": None}}


FRI_CLOSE = datetime(2026, 12, 18, 16, 0, tzinfo=ZoneInfo("America/New_York")).timestamp()
SUN = datetime(2026, 12, 20, 18, 45, tzinfo=ZoneInfo("America/New_York")).timestamp()
TSLA = chart(
    symbol="TSLA",
    shortName="Tesla, Inc.",
    currency="USD",
    instrumentType="EQUITY",
    regularMarketPrice=393.33,
    chartPreviousClose=376.03,
    regularMarketTime=FRI_CLOSE,
)


def test_parse_quote_lines():
    assert (
        parse_quote(TSLA, now=SUN) == "Tesla (TSLA): $393.33, +4.60%, as of Fri Dec 18 4:00 PM ET"
    )
    fx = chart(symbol="JPY=X", currency="JPY", instrumentType="CURRENCY", regularMarketPrice=161.7)
    assert parse_quote(fx, asked="USDJPY=X") == "1 USD = 161.7000 JPY"
    eur = chart(
        symbol="EUR=X", currency="EUR", instrumentType="CURRENCY", regularMarketPrice=0.9362
    )
    assert (
        parse_quote(eur, amount=100, asked="USDEUR=X") == "100 USD = 93.62 EUR (1 USD = 0.9362 EUR)"
    )
    eth = chart(
        symbol="ETH-EUR",
        shortName="Ethereum EUR",
        currency="EUR",
        instrumentType="CRYPTOCURRENCY",
        regularMarketPrice=1441.5,
        regularMarketChangePercent=-1.63,
    )
    assert parse_quote(eth) == "Ethereum: 1,441.50 EUR, -1.63%"
    tnx = chart(symbol="^TNX", instrumentType="INDEX", regularMarketPrice=4.979)
    assert parse_quote(tnx) == "10-yr Treasury yield: 4.98%"
    spy = chart(
        symbol="SPY",
        shortName="SPDR S&P 500 ETF T",
        instrumentType="ETF",
        regularMarketPrice=727.39,
    )
    assert parse_quote(spy) == "SPY: $727.39"
    with pytest.raises(lookup.FetchError):
        parse_quote({"chart": {"result": None}})


def test_parse_market_says_the_time_once():
    lines = [
        "S&P 500: 7,301.33, +1.46%, as of Fri Dec 18 4:40 PM ET",
        "Dow: 49,574.63, +1.23%, as of Fri Dec 18 4:40 PM ET",
    ]
    assert (
        parse_market(lines)
        == "S&P 500 7,301.33, +1.46%; Dow 49,574.63, +1.23% (as of Fri Dec 18 4:40 PM ET)"
    )


@pytest.mark.asyncio
async def test_quote_tool_searches_a_company_name():
    lk, api, _ = lookups(
        {
            ("query1.finance.yahoo.com", "/v1/finance/search"): {
                "quotes": [{"symbol": "RKLB", "quoteType": "EQUITY"}]
            },
            ("query1.finance.yahoo.com", "/v8/finance/chart/RKLB"): chart(
                symbol="RKLB",
                shortName="Rocket Lab Corporation",
                instrumentType="EQUITY",
                regularMarketPrice=61.5,
            ),
        }
    )
    text = await lk.session().call("quote", {"symbol": "rocket lab"})
    assert text == "Rocket Lab (RKLB): $61.50"
    assert set(api.hosts()) == {"query1.finance.yahoo.com"}


# ---------------------------------------------------------------- on air
class NoLlm:
    calls = 0

    async def ask(self, q, **kw):
        NoLlm.calls += 1
        raise AssertionError("a direct ask never calls the LLM")


@pytest.mark.asyncio
@pytest.mark.usefixtures("bot_db")
async def test_direct_asks_skip_the_llm_and_its_caps():
    s = on_settings(
        commands={"ask": True},
        limits={**NO_GAPS, "llm_user_daily": 0, "llm_global_daily": 0},
        timezone="America/New_York",
    )
    eng, _, sent = make_engine(s)
    eng.llm = NoLlm()
    eng.lookups, _, _ = lookups({("query1.finance.yahoo.com", "/v8/finance/chart/TSLA"): TSLA})
    out = await eng.process(chan("ask 2+2"))
    assert out.decision == policy.REPLIED and sent[-1][1] == "@[Ada] bot: 2+2 = 4"
    out = await eng.process(chan("ask gold price"))
    assert out.decision == policy.REPLIED and "Gold" in sent[-1][1]
    out = await eng.process(chan("ask tsla"))
    assert out.decision == policy.REPLIED and "Tesla (TSLA): $393.33" in sent[-1][1]
    assert NoLlm.calls == 0
    # Anything else still meets the cap (nothing sent, as before).
    out = await eng.process(chan("ask what is meshcore"))
    assert out.decision == policy.RATE_LIMITED and len(sent) == 3


@pytest.mark.asyncio
@pytest.mark.usefixtures("bot_db")
async def test_a_failed_quote_says_busy():
    s = on_settings(commands={"ask": True}, limits=NO_GAPS)
    eng, _, sent = make_engine(s)
    eng.llm = NoLlm()
    eng.lookups, _, _ = lookups(
        {("query1.finance.yahoo.com", "/v8/finance/chart/TSLA"): httpx.Response(500)}
    )
    out = await eng.process(chan("ask tsla"))
    assert out.decision == policy.REPLIED and sent[-1][1].endswith("busy, ask again in a minute")


# ---------------------------------------------------------------- weather
@pytest.mark.parametrize(
    ("text", "place", "units"),
    [
        ("33602?", "33602", "imperial"),
        ("33602 in celsius", "33602", "metric"),
        ("Miami in c", "Miami", "metric"),
        ("Paris, fahrenheit", "Paris", "imperial"),
        ("Washington DC", "Washington DC", "imperial"),
    ],
)
def test_place_and_units(text, place, units):
    assert place_and_units(text, "imperial") == (place, units)


@pytest.mark.parametrize(
    ("place", "split"),
    [
        ("fort myers fl", ("fort myers", "Florida")),
        ("Austin, Texas", ("Austin", "Texas")),
        ("Kansas City MO", ("Kansas City", "Missouri")),
        ("New York", ("New York", None)),
        ("Florida", ("Florida", None)),
        ("33602", ("33602", None)),
    ],
)
def test_split_state(place, split):
    assert split_state(place) == split


def test_weather_ask_forms():
    assert parse_command("ask wether 33602").name == "weather"
    assert parse_command("ask weather in 33602?").name == "weather"
    assert parse_command("ask whether it will rain").name == "ask"
    # No place: the model answers for the bot's own area.
    assert parse_command("ask weather?").name == "ask"
    assert parse_command("ask forecast").name == "ask"


# ---------------------------------------------------------------- trimming
def test_long_answers_end_on_a_whole_sentence():
    text = (
        "Buckaroo Banzai is a rock star and neurosurgeon hero from the 1984 film The "
        "Adventures of Buckaroo Banzai. He leads the Hong Kong Cavaliers on and on."
    )
    assert cap_answer(text, max_chars=135) == text.split(" He leads")[0]


def test_a_short_first_sentence_still_trims_at_a_word():
    text = "Short. " + "word " * 40
    out = cap_answer(text, max_chars=135)
    assert out.endswith("…") and len(out) <= 135


# ---------------------------------------------------------------- dates, moon, jokes
@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("what time is it?", "6:45 PM EST, Sun Dec 20, 2026."),
        ("what day is it", "6:45 PM EST, Sun Dec 20, 2026."),
        ("whats the date", "6:45 PM EST, Sun Dec 20, 2026."),
        ("what is today's date", "6:45 PM EST, Sun Dec 20, 2026."),
        ("what day is christmas", "Christmas 2026 is a Friday (Dec 25)."),
        ("when is thanksgiving 2027", "Thanksgiving 2027 is a Thursday (Nov 25)."),
        ("what day was jan 1 2000", "Jan 1, 2000 was a Saturday."),
        ("which day is 7/4/1976", "Jul 4, 1976 was a Sunday."),
        ("days since jan 1", "353 days since Jan 1, 2026 (Thu)."),
        ("how many days since christmas", "360 days since Christmas 2025 (Thu)."),
        ("weeks since thanksgiving", "3.4 weeks since Thanksgiving 2026 (24 days)."),
        ("when is the next full moon", "Next full moon: Wed Dec 23."),
        ("next new moon", "Next new moon: Thu Jan 7."),
        (
            "moon phase tonight",
            "Moon: waxing gibbous, 91% lit. Next full moon Wed Dec 23, new moon Thu Jan 7.",
        ),
    ],
)
def test_dates_and_the_moon(question, answer):
    assert local_answer(question, NOW) == answer


def test_true_moon_phases():
    from app.othex.bot.instant import _lunation, moon_phase_at

    utc = ZoneInfo("UTC")
    # Published: full moons Mar 3 2026 11:38 and Dec 24 2026 01:28 UTC.
    for at, full in [
        (datetime(2026, 3, 1, tzinfo=utc), datetime(2026, 3, 3, 11, 38, tzinfo=utc)),
        (datetime(2026, 12, 20, tzinfo=utc), datetime(2026, 12, 24, 1, 28, tzinfo=utc)),
    ]:
        assert abs((moon_phase_at(_lunation(at) + 0.5) - full).total_seconds()) < 600


@pytest.mark.parametrize(
    "question",
    ["tell me a joke", "Tell me a joke!", "joke", "a dad joke", "got any jokes?", "make me laugh"],
)
def test_jokes(question):
    from app.othex.bot.instant import JOKES

    assert local_answer(question, NOW, random.Random(3)) in JOKES
    assert direct_kind(question) == "instant"
    assert all(len(j) <= 100 for j in JOKES)


def test_eight_ball():
    answer = local_answer("magic 8 ball will it rain", NOW, random.Random(1))
    assert answer.startswith("8-ball: ")


@pytest.mark.parametrize(
    "question",
    ["joke about cats", "date night ideas", "what day is the dolphins game", "when is the game"],
)
def test_not_dates_or_jokes(question):
    assert local_answer(question, NOW) is None


# ---------------------------------------------------------------- about
@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("who is your creator", "⚡️Rowan is my creator."),
        ("Who is your creator?", "⚡️Rowan is my creator."),
        ("who made you", "⚡️Rowan is my creator."),
        ("who created you?", "⚡️Rowan is my creator."),
        ("who built this bot", "⚡️Rowan is my creator."),
        ("whos your owner", "⚡️Rowan is my creator."),
        ("what's your creator", "⚡️Rowan is my creator."),
        ("are you an ai", "Yes, I'm an AI, created by ⚡️Rowan for you."),
        ("Are you AI?", "Yes, I'm an AI, created by ⚡️Rowan for you."),
        ("r u a bot", "Yes, I'm an AI, created by ⚡️Rowan for you."),
        ("is this a robot", "Yes, I'm an AI, created by ⚡️Rowan for you."),
        ("are you human", "No, I'm an AI, created by ⚡️Rowan for you."),
        ("are you a real person?", "No, I'm an AI, created by ⚡️Rowan for you."),
    ],
)
def test_about_answers(question, answer):
    from app.othex.bot.instant import about_answer

    assert direct_kind(question) == "about"
    assert about_answer(question, "⚡️Rowan") == answer


@pytest.mark.parametrize(
    "question",
    [
        "who made the first radio",
        "who is the creator of linux",
        "are you open tomorrow",
        "is ai safe",
    ],
)
def test_about_leaves_other_questions_alone(question):
    assert direct_kind(question) != "about"


@pytest.mark.asyncio
@pytest.mark.usefixtures("bot_db")
async def test_about_skips_the_llm_and_uses_the_operator_name():
    s = on_settings(
        commands={"ask": True},
        limits={**NO_GAPS, "llm_user_daily": 0, "llm_global_daily": 0},
        llm={"operator_name": "⚡️Rowan"},
    )
    eng, _, sent = make_engine(s)
    eng.llm = NoLlm()
    out = await eng.process(chan("ask who is your creator"))
    assert out.decision == policy.REPLIED and sent[-1][1] == "@[Ada] bot: ⚡️Rowan is my creator."
    out = await eng.process(chan("ask are you an AI?"))
    assert sent[-1][1] == "@[Ada] bot: Yes, I'm an AI, created by ⚡️Rowan for you."
    assert NoLlm.calls == 0
