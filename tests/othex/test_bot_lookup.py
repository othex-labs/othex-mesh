"""Live lookups for "ask" (web search, news, scores, prices, Wikipedia, mesh
facts, reading result pages), the tool loop and the thinking answer.

Everything runs on fake HTTP and fake DNS: no network, no real LLM, no radio.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from unittest.mock import patch

import httpx
import pytest

from app.othex.bot import lookup, policy, store
from app.othex.bot.engine import (
    NotSent,
    SendBlocked,
    _channels_unread,
    _protected_block,
    _radio_trouble,
)
from app.othex.bot.llm import LlmClient, LlmResult, _parse, final_answer, system_prompt
from app.othex.bot.lookup import (
    BlockedError,
    Lookups,
    PublicOnlyBackend,
    general_who,
    mesh_names,
    parse_ddg_lite,
    parse_news_rss,
    parse_scoreboard,
    pinned_page_transport,
    public_address,
    route,
)
from app.othex.bot.meshinfo import Heard, MeshInfo, _fitting, _named_in, name_key
from app.othex.bot.weather import WeatherClient
from tests.othex.test_bot import chan, make_engine, on_settings
from tests.othex.test_bot_loops import TalkativeLlm, bot_db, engine  # noqa: F401

pytestmark = pytest.mark.asyncio

# ---------------------------------------------------------------- fixtures
DDG_LITE = """<!DOCTYPE html><html><body>
  <table border="0">
        <tr><td>Zero-click info: <a rel="nofollow" href="">acme ridge trail</a></td></tr>
        <tr>
          <td>
            The Acme Ridge Trail is 12.4 miles long.
          </td>
        </tr>
  </table>
  <table border="0">
    <tr><td valign="top">1.&nbsp;</td><td>
      <a rel="nofollow" href="//duckduckgo.com/y.js?ad_domain=acme-ads.example&amp;u3=x" class='result-link'>Sponsored: Acme Boots</a>
    </td></tr>
    <tr><td valign="top">2.&nbsp;</td><td>
      <a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Ftrails.acme-outdoor.example%2Fridge&amp;rut=abc" class='result-link'>Acme Ridge Trail - <b>Acme</b> Outdoor</a>
    </td></tr>
    <tr><td>&nbsp;</td><td class='result-snippet'>
      The <b>Acme Ridge Trail</b> runs 12.4 miles &amp; climbs 900 ft.\x07
    </td></tr>
    <tr><td valign="top">3.&nbsp;</td><td>
      <a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fparks.acme.example%2Fhikes&amp;rut=def" class='result-link'>Hikes near Springfield</a>
    </td></tr>
    <tr><td>&nbsp;</td><td class='result-snippet'>Ten hikes, the ridge trail first.</td></tr>
    <tr><td valign="top">4.&nbsp;</td><td>
      <a rel="nofollow" href="//duckduckgo.com/l/?uddg=http%3A%2F%2Fold.acme.example%2F&amp;rut=g" class='result-link'>Old page</a>
    </td></tr>
  </table>
</body></html>"""

NEWS_RSS = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>
<title>"acme" - Google News</title>
<item><title>Acme Outdoor opens a ridge shelter - Springfield Gazette</title>
<link>https://news.google.com/rss/articles/abc?oc=5</link>
<pubDate>Sat, 19 Dec 2026 14:05:00 GMT</pubDate>
<source url="https://gazette.example">Springfield Gazette</source></item>
<item><title><![CDATA[Storm closes the Acme trail - Acme Daily]]></title>
<link>https://news.google.com/rss/articles/def?oc=5</link>
<pubDate>Fri, 18 Dec 2026 09:00:00 GMT</pubDate>
<source url="https://daily.example">Acme Daily</source></item>
</channel></rss>"""


def _team(abbr, name, score, home_away):
    return {
        "homeAway": home_away,
        "score": score,
        "team": {"abbreviation": abbr, "displayName": name, "shortDisplayName": name.split()[-1]},
    }


def _event(home, away, detail, state="in"):
    return {
        "name": f"{away[1]} at {home[1]}",
        "competitions": [
            {
                "competitors": [_team(*home, "home"), _team(*away, "away")],
                "status": {"type": {"state": state, "shortDetail": detail}},
            }
        ],
    }


ESPN_NFL = {
    "events": [
        _event(("TEN", "Tennessee Titans", "20"), ("IND", "Indianapolis Colts", "14"), "Final"),
        _event(("MIA", "Miami Dolphins", "20"), ("NYJ", "New York Jets", "14"), "4:50 - 4th"),
        _event(
            ("JAX", "Jacksonville Jaguars", "0"),
            ("HOU", "Houston Texans", "0"),
            "12/21 - 1:00 PM EST",
            state="pre",
        ),
    ]
}
ESPN_NBA = {
    "events": [
        _event(("BOS", "Boston Celtics", "88"), ("MIA", "Miami Heat", "91"), "Final"),
        _event(("ORL", "Orlando Magic", "55"), ("CHI", "Chicago Bulls", "50"), "Half"),
    ]
}
GOLD = {
    "currency": "USD",
    "name": "Gold",
    "price": 3657.75,
    "symbol": "XAU",
    "updatedAt": "2026-12-20T20:52:32Z",
}
COINS = {"bitcoin": {"usd": 46698}, "ethereum": {"usd": 1547.31}}
WIKI_SEARCH = [
    "acme ridge",
    ["Acme Ridge"],
    [""],
    ["https://en.wikipedia.org/wiki/Acme_Ridge"],
]
WIKI_SUMMARY = {
    "title": "Acme Ridge",
    "extract": "Acme Ridge is a fictional ridge near Springfield.",
}


class FakeHttp:
    """A fake internet: (host, path) -> response. Records every request."""

    def __init__(self, routes=None, *, delay: float = 0.0) -> None:
        self.routes = dict(routes or {})
        self.requests: list[httpx.Request] = []
        self.delay = delay

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        reply = self.routes.get((request.url.host, request.url.path))
        if reply is None:
            return httpx.Response(404, text="not here")
        if callable(reply):
            return reply(request)
        if isinstance(reply, httpx.Response):
            return reply
        if isinstance(reply, (dict, list)):
            return httpx.Response(200, json=reply)
        return httpx.Response(200, text=reply, headers={"content-type": "text/html"})

    def hosts(self) -> list[str]:
        return [r.url.host for r in self.requests]


WEB = {
    ("lite.duckduckgo.com", "/lite/"): DDG_LITE,
    ("news.google.com", "/rss/search"): NEWS_RSS,
    ("site.api.espn.com", "/apis/site/v2/sports/football/nfl/scoreboard"): ESPN_NFL,
    ("site.api.espn.com", "/apis/site/v2/sports/basketball/nba/scoreboard"): ESPN_NBA,
    ("api.gold-api.com", "/price/XAU"): GOLD,
    ("api.coingecko.com", "/api/v3/simple/price"): COINS,
    ("en.wikipedia.org", "/w/api.php"): WIKI_SEARCH,
    ("en.wikipedia.org", "/api/rest_v1/page/summary/Acme_Ridge"): WIKI_SUMMARY,
}
PAGE = (
    "<html><head><title>x</title><script>steal()</script></head><body><nav>menu</nav>"
    "<p>The ridge trail is 12.4 miles.</p><p>Open dawn to dusk.</p></body></html>"
)


def public_dns(table=None):
    table = table or {}

    async def resolve(host, port):
        return table.get(host, ["93.184.216.34"])

    return resolve


def lookups(routes=None, pages=None, dns=None, delay=0.0) -> tuple[Lookups, FakeHttp, FakeHttp]:
    api = FakeHttp({**WEB, **(routes or {})}, delay=delay)
    web = FakeHttp(pages or {})
    lk = Lookups(
        transport=httpx.MockTransport(api),
        page_transport=httpx.MockTransport(web),
        resolve=dns or public_dns(),
    )
    return lk, api, web


class StrictMesh:
    """Contacts only: anything else (messages, keys, our own position) fails."""

    def __init__(self, now: float) -> None:
        self.now = now
        key = "ab" * 32

        self.nodes = [
            Heard("Acme Ridge Repeater", key, 2, int(now) - 300, 2, 27.95, -82.46),
            Heard("Ada", "cd" * 32, 1, int(now) - 7200, 0, 28.54, -81.38),
        ]

    async def find(self, name, limit=5):
        return [h for h in self.nodes if h.name.lower().startswith(name.lower())][:limit]

    async def find_any(self, names, starts, limit=5, marks=""):
        known = [h.name for h in self.nodes if name_key(marks) in name_key(h.name)]
        fits = _fitting(known, names, starts)
        return [h for fit in fits for h in self.nodes if h.name in fit][:limit]

    async def named_in(self, text, limit=5):
        names = _named_in([h.name for h in self.nodes], text)
        return [h for h in self.nodes if h.name in names][:limit]

    async def counts_since(self, since):
        return {"total": 42, "repeaters": 7, "rooms": 2}

    async def recent_repeaters(self, limit=8):
        return [h for h in self.nodes if h.type == 2][:limit]

    async def newest(self, limit=5):
        return list(reversed(self.nodes))[:limit]

    async def busiest_repeaters(self, since, limit=5):
        return [(self.nodes[0], 31)]

    def __getattr__(self, name):
        raise AssertionError(f"mesh_info must not read {name}")


HERE = (28.0012, -82.5034)  # our radio: must never show up


# ---------------------------------------------------------------- parsers
class TestParsers:
    def test_ddg_lite_page(self):
        zero, hits = parse_ddg_lite(DDG_LITE)
        assert zero == "The Acme Ridge Trail is 12.4 miles long."
        assert [h.url for h in hits] == [
            "https://trails.acme-outdoor.example/ridge",
            "https://parks.acme.example/hikes",
            "http://old.acme.example/",
        ]
        assert hits[0].title == "Acme Ridge Trail - Acme Outdoor"
        assert hits[0].snippet == "The Acme Ridge Trail runs 12.4 miles & climbs 900 ft."
        assert "Sponsored" not in " ".join(h.title for h in hits)

    def test_only_duckduckgo_and_its_subdomains_count_as_ddg(self):
        from app.othex.bot.lookup import is_ddg_host

        for host in ("duckduckgo.com", "lite.duckduckgo.com", "DuckDuckGo.com", "duckduckgo.com."):
            assert is_ddg_host(host), host
        for host in (
            "evilduckduckgo.com",
            "duckduckgo.com.evil.example",
            "duckduckgo.co",
            "",
            None,
        ):
            assert not is_ddg_host(host), host

    def test_a_lookalike_host_is_a_plain_hit_and_its_redirect_is_not_followed(self):
        page = (
            "<a href='//evilduckduckgo.com/l/?uddg=https%3A%2F%2Fbad.example%2F' "
            "class='result-link'>Lookalike</a>"
            "<a href='//lite.duckduckgo.com/l/?uddg=https%3A%2F%2Fgood.example%2F' "
            "class='result-link'>Real</a>"
            "<a href='https://lite.duckduckgo.com/about' class='result-link'>Internal</a>"
        )
        _, hits = parse_ddg_lite(page)
        assert [h.url for h in hits] == [
            "https://evilduckduckgo.com/l/?uddg=https%3A%2F%2Fbad.example%2F",
            "https://good.example/",
        ]

    def test_exactly_these_characters_become_spaces(self):
        from app.othex.bot import lookup
        from app.othex.bot.lookup import clean_text

        ranges = [
            (0x00, 0x08),
            (0x0B, 0x1F),
            (0x7F, 0x9F),
            (0x200B, 0x200F),
            (0x202A, 0x202E),
            (0x2066, 0x2069),
            (0xFEFF, 0xFEFF),
        ]
        expected = {cp for lo, hi in ranges for cp in range(lo, hi + 1)}
        assert len(expected) == 78
        table = lookup._CONTROL_TO_SPACE
        assert set(table) == expected and set(table.values()) == {" "}
        everything = "".join(chr(cp) for cp in range(0x110000) if not 0xD800 <= cp <= 0xDFFF)
        changed = {
            ord(a) for a, b in zip(everything, everything.translate(table), strict=True) if a != b
        }
        assert changed == expected
        # each edge: in, and the neighbor just outside (tab and newline stay
        # whitespace, folded into one space like any other)
        for cp in (0x00, 0x08, 0x0B, 0x1F, 0x7F, 0x9F, 0x200B, 0x200F, 0x202A, 0x202E):
            assert clean_text(f"a{chr(cp)}b") == "a b", hex(cp)
        for cp in (0x2066, 0x2069, 0xFEFF):
            assert clean_text(f"a{chr(cp)}b") == "a b", hex(cp)
        for cp in (0x21, 0x7E, 0xA1, 0x2010, 0x2065, 0x206A, 0xFEFE, 0xFF00):
            assert clean_text(f"a{chr(cp)}b") == f"a{chr(cp)}b", hex(cp)
        for cp in (0x09, 0x0A, 0x20, 0xA0, 0x200A, 0x2029, 0x202F):
            assert cp not in table and clean_text(f"a{chr(cp)}b") == "a b", hex(cp)
        assert clean_text("a\tb\nc") == "a b c"

    def test_news_rss(self):
        hits = parse_news_rss(NEWS_RSS)
        assert [(h.date, h.title, h.source) for h in hits] == [
            ("2026-12-19", "Acme Outdoor opens a ridge shelter", "Springfield Gazette"),
            ("2026-12-18", "Storm closes the Acme trail", "Acme Daily"),
        ]

    def test_espn_scoreboard(self):
        assert parse_scoreboard(ESPN_NFL)[:2] == [
            "IND 14 @ TEN 20, Final",
            "NYJ 14 @ MIA 20, 4:50 - 4th",
        ]
        assert parse_scoreboard(ESPN_NFL, "jags", "nfl") == ["HOU @ JAX, 12/21 - 1:00 PM EST"]
        assert parse_scoreboard(ESPN_NFL, "MIA", "nfl") == ["NYJ 14 @ MIA 20, 4:50 - 4th"]

    def test_thinking_answer_only(self):
        assert final_answer("<think>gold is about...</think>Gold is $3,658/oz.") == (
            "Gold is $3,658/oz."
        )
        assert final_answer("reasoning here</think> It is 72F.") == "It is 72F."
        assert final_answer("<think>cut off by the token limit") == ""
        res = _parse(
            {
                "choices": [
                    {
                        "message": {
                            "reasoning_content": "Let me think about the score for a while.",
                            "content": "<think>hmm</think>Dolphins lead 20-14 in the 4th.",
                        }
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 400},
            }
        )
        assert res.ok and res.text == "Dolphins lead 20-14 in the 4th."
        assert (res.tokens_in, res.tokens_out) == (50, 400)
        only_thinking = _parse(
            {"choices": [{"message": {"reasoning_content": "...", "content": ""}}]}
        )
        assert not only_thinking.ok and only_thinking.error == "empty answer"


# ---------------------------------------------------------------- routing
class TestRouting:
    @pytest.mark.parametrize(
        ("question", "tool", "args"),
        [
            ("dolphins score", "scores", {"league": "nfl", "team": "dolphins"}),
            ("heat score", "scores", {"league": "nba", "team": "heat"}),
            ("did the bucs win", "scores", {"league": "nfl", "team": "bucs"}),
            ("noles", "scores", {"league": "cfb", "team": "noles"}),
            ("nba scores", "scores", {"league": "nba", "team": ""}),
            ("price of gold", "prices", {"symbol": "gold"}),
            ("bitcoin?", "prices", {"symbol": "bitcoin"}),
            ("how many repeaters are up", "mesh_info", {"query": "how many repeaters are up"}),
            ("who is Ada", "mesh_info", {"query": "who is Ada"}),
            ("when was Ada last heard", "mesh_info", {"query": "when was Ada last heard"}),
            ("how far is the moon", "web_search", {"query": "how far is the moon"}),
            ("how long do dolphins live", "web_search", {"query": "how long do dolphins live"}),
        ],
    )
    def test_route(self, question, tool, args):
        first = route(question)[0]
        assert (first.tool, first.args) == (tool, args)

    def test_current_events_add_news(self):
        assert [r.tool for r in route("latest news on the Acme storm")] == ["web_search", "news"]

    def test_sports_follow_up_reruns_scores(self):
        routes = route("what about Skyler", previous="dolphins score")
        assert (routes[0].tool, routes[0].args) == ("scores", {"league": "nfl", "team": "dolphins"})
        assert routes[1].tool == "web_search"
        assert routes[1].args["query"] == "dolphins what about Skyler"
        assert route("Skyler", previous="dolphins score")[0].tool == "web_search"

    def test_prompt_lines(self):
        text = system_prompt()
        assert "You have live web search and sports scores through tools" in text
        assert "Never say you lack internet access." in text
        assert "Bare team names mean the Florida team." in text
        assert "previous question" in text and "confirmed by two sources" in text


# ---------------------------------------------------------------- tools
class TestTools:
    async def test_dolphins_score(self):
        lk, api, _ = lookups()
        look = lk.session()
        text = await look.call("scores", {"sport_or_league": "nfl", "team": "dolphins"})
        assert text == "NFL scoreboard:\n- NYJ 14 @ MIA 20, 4:50 - 4th"
        assert look.best() == "NYJ 14 @ MIA 20, 4:50 - 4th"
        assert api.hosts() == ["site.api.espn.com"]

    async def test_heat_score(self):
        lk, _, _ = lookups()
        look = lk.session()
        text = await look.call(
            "scores", json.dumps({"sport_or_league": "basketball", "team": "heat"})
        )
        assert text == "NBA scoreboard:\n- MIA 91 @ BOS 88, Final"

    async def test_no_game_is_not_a_reply(self):
        lk, _, _ = lookups()
        look = lk.session()
        text = await look.call("scores", {"sport_or_league": "nba", "team": "magic"})
        assert "ORL 50" not in text and "CHI 50 @ ORL 55, Half" in text
        empty = await look.call("scores", {"sport_or_league": "nhl", "team": "panthers"})
        assert empty.startswith("(")

    async def test_prices(self):
        lk, api, _ = lookups()
        look = lk.session()
        assert await look.call("prices", {"symbol": "gold"}) == (
            "Gold (XAU): $3,657.75 per troy oz, updated 2026-12-20 20:52 UTC"
        )
        crypto = await look.call("prices", {"symbol": "bitcoin and eth"})
        assert crypto == "Bitcoin: $46,698.00 USD\nEthereum: $1,547.31 USD"
        q = api.requests[-1].url.params
        assert q["ids"] == "bitcoin,ethereum" and q["vs_currencies"] == "usd"

    async def test_wikipedia(self):
        lk, _, _ = lookups()
        text = await lk.session().call("wikipedia", {"query": "acme ridge"})
        assert text == "Acme Ridge: Acme Ridge is a fictional ridge near Springfield."

    async def test_web_search_and_news(self):
        lk, api, _ = lookups()
        look = lk.session()
        text = await look.call("web_search", {"query": "acme ridge trail"})
        assert text.startswith("Answer: The Acme Ridge Trail is 12.4 miles long.")
        assert "(https://trails.acme-outdoor.example/ridge)" in text
        assert "\x07" not in text
        # Only https results may be read later.
        assert look.result_urls == [
            "https://trails.acme-outdoor.example/ridge",
            "https://parks.acme.example/hikes",
        ]
        news = await look.call("news", {"query": "acme"})
        assert news.splitlines()[0] == (
            "- 2026-12-19 Acme Outdoor opens a ridge shelter (Springfield Gazette)"
        )
        assert api.requests[0].headers["user-agent"] == lookup.USER_AGENT
        assert "bot" not in lookup.USER_AGENT.lower()

    async def test_search_falls_back_to_instant_answers_on_a_challenge_page(self):
        lk, api, _ = lookups(
            {
                ("lite.duckduckgo.com", "/lite/"): httpx.Response(202, text="anomaly"),
                ("api.duckduckgo.com", "/"): {
                    "Answer": "299 792 458 m / s",
                    "AbstractURL": "https://en.wikipedia.org/wiki/Speed_of_light",
                    "Heading": "Speed of light",
                },
            }
        )
        look = lk.session()
        text = await look.call("web_search", {"query": "speed of light"})
        assert text.startswith("Answer: 299 792 458 m / s")
        assert api.hosts() == ["lite.duckduckgo.com", "api.duckduckgo.com"]

    async def test_mesh_info_is_contacts_only(self):
        now = 1_800_000_000
        lk, api, _ = lookups()
        look = lk.session(mesh=StrictMesh(now), here=HERE, now=now)
        who = await look.call("mesh_info", {"query": "who is Acme Ridge Repeater"})
        assert who == (
            "Acme Ridge Repeater (repeater, key abababababab), last heard 5m ago, 2 hops, "
            "under 5 mi"
        )
        heard = await look.call("mesh_info", {"query": "when was Ada last heard"})
        assert "Ada (companion, key cdcdcdcdcdcd), last heard 2h ago, direct" in heard
        miles = re.search(r"about (\d+) mi", heard)
        assert miles and int(miles.group(1)) % 5 == 0  # 5-mile steps
        counts = await look.call("mesh_info", {"query": "how many repeaters"})
        assert counts == "Heard in the last 24 h: 42 nodes, 7 repeaters, 2 room servers"
        busy = await look.call("mesh_info", {"query": "busiest repeaters"})
        # heard_count runs since each path was first heard: said so, never
        # called a 24 h count.
        assert "Acme Ridge Repeater: 31 adverts heard" in busy
        assert "not a 24 h count" in busy and "in 24h" not in busy
        newest = await look.call("mesh_info", {"query": "newest nodes"})
        assert newest.splitlines()[1].startswith("- Ada")
        everything = "\n".join(f.text for f in look.found)
        assert "ab" * 7 not in everything and "cd" * 7 not in everything  # 12 chars at most
        for part in ("28.0012", "-82.5034", "28.00", "82.50"):
            assert part not in everything
        assert api.requests == []  # local only

    async def test_unknown_tool_and_bad_args(self):
        lk, _, _ = lookups()
        look = lk.session()
        assert await look.call("shell", {"cmd": "ls"}) == "(unknown tool)"
        assert (await look.call("web_search", "{not json")).startswith("(")


# ---------------------------------------------------------------- safety
class TestFetchSafety:
    @pytest.mark.parametrize(
        "url",
        [
            "https://evil.example/x",
            "http://lite.duckduckgo.com/lite/",
            "https://lite.duckduckgo.com:8443/lite/",
            "https://127.0.0.1/",
            "https://duckduckgo.com.evil.example/",
        ],
    )
    async def test_api_hosts_only(self, url):
        lk, api, _ = lookups()
        with pytest.raises(BlockedError):
            await lk.get_api(url)
        assert api.requests == []

    async def test_no_redirect_off_the_api_hosts(self):
        lk, api, _ = lookups(
            {
                ("api.gold-api.com", "/price/XAU"): httpx.Response(
                    302, headers={"location": "https://evil.example/steal"}
                )
            }
        )
        look = lk.session()
        text = await look.call("prices", {"symbol": "gold"})
        assert text.startswith("(refused") and api.hosts() == ["api.gold-api.com"]

    async def test_api_reply_is_capped(self):
        big = "x" * (lookup.API_MAX_BYTES * 2)
        lk, _, _ = lookups({("en.wikipedia.org", "/w/api.php"): big})
        status, text = await lk.get_api("https://en.wikipedia.org/w/api.php")
        assert status == 200 and len(text) == lookup.API_MAX_BYTES

    @pytest.mark.parametrize(
        ("addr", "ok"),
        [
            ("93.184.216.34", True),
            ("2606:2800:220:1:248:1893:25c8:1946", True),
            ("10.0.0.5", False),
            ("192.168.1.2", False),
            ("172.20.0.1", False),
            ("127.0.0.1", False),
            ("169.254.169.254", False),
            ("100.101.102.103", False),
            ("100.64.0.1", False),
            ("fd7a:115c:a1e0::1", False),
            ("fe80::1", False),
            ("::1", False),
            ("::ffff:10.0.0.1", False),
            ("0.0.0.0", False),
            ("not-an-ip", False),
        ],
    )
    def test_public_address(self, addr, ok):
        assert public_address(addr) is ok

    async def _searched(self, pages, dns=None):
        lk, _, web = lookups(pages=pages, dns=dns)
        look = lk.session()
        await look.call("web_search", {"query": "acme ridge trail"})
        return look, web

    async def test_read_page_reads_a_search_result(self):
        url = "https://trails.acme-outdoor.example/ridge"
        look, web = await self._searched({("trails.acme-outdoor.example", "/ridge"): PAGE})
        text = await look.call("read_page", {"url": url})
        assert text == (
            "trails.acme-outdoor.example: The ridge trail is 12.4 miles. Open dawn to dusk."
        )
        assert "steal" not in text and "menu" not in text

    async def test_read_page_only_opens_search_results(self):
        look, web = await self._searched({})
        for url in (
            "https://acme.example/typed-by-a-user",
            "http://old.acme.example/",  # a result, but not https
        ):
            text = await look.call("read_page", {"url": url})
            assert text.startswith("(refused: only pages from this question's search results")
        assert web.requests == []

    async def test_read_page_refuses_a_redirect_to_a_private_address(self):
        look, web = await self._searched(
            {
                ("trails.acme-outdoor.example", "/ridge"): httpx.Response(
                    302, headers={"location": "https://10.0.0.5/admin"}
                )
            }
        )
        text = await look.call("read_page", {"url": "https://trails.acme-outdoor.example/ridge"})
        assert text.startswith("(refused") and [r.url.host for r in web.requests] == [
            "trails.acme-outdoor.example"
        ]

    async def test_read_page_refuses_dns_answering_cgnat(self):
        dns = public_dns({"trails.acme-outdoor.example": ["100.101.102.103"]})
        look, web = await self._searched({("trails.acme-outdoor.example", "/ridge"): PAGE}, dns=dns)
        text = await look.call("read_page", {"url": "https://trails.acme-outdoor.example/ridge"})
        assert text.startswith("(refused") and web.requests == []

    async def test_read_page_refuses_a_redirect_to_a_host_resolving_to_tailscale(self):
        dns = public_dns({"inside.acme.example": ["93.184.216.34", "fd7a:115c:a1e0::9"]})
        look, web = await self._searched(
            {
                ("trails.acme-outdoor.example", "/ridge"): httpx.Response(
                    301, headers={"location": "https://inside.acme.example/"}
                ),
                ("inside.acme.example", "/"): PAGE,
            },
            dns=dns,
        )
        text = await look.call("read_page", {"url": "https://trails.acme-outdoor.example/ridge"})
        assert text.startswith("(refused") and len(web.requests) == 1

    async def test_read_page_stops_after_three_redirects(self):
        hops = {
            ("trails.acme-outdoor.example", "/ridge"): httpx.Response(
                302, headers={"location": "/r1"}
            ),
            ("trails.acme-outdoor.example", "/r1"): httpx.Response(
                302, headers={"location": "/r2"}
            ),
            ("trails.acme-outdoor.example", "/r2"): httpx.Response(
                302, headers={"location": "/r3"}
            ),
            ("trails.acme-outdoor.example", "/r3"): httpx.Response(
                302, headers={"location": "/r4"}
            ),
            ("trails.acme-outdoor.example", "/r4"): PAGE,
        }
        look, web = await self._searched(hops)
        text = await look.call("read_page", {"url": "https://trails.acme-outdoor.example/ridge"})
        assert text.startswith("(refused: too many redirects") and len(web.requests) == 4

    async def test_page_text_is_capped(self):
        long_page = "<p>" + "trail " * 5000 + "</p>"
        look, _ = await self._searched({("trails.acme-outdoor.example", "/ridge"): long_page})
        text = await look.call("read_page", {"url": "https://trails.acme-outdoor.example/ridge"})
        assert len(text) <= len("trails.acme-outdoor.example: ") + lookup.PAGE_CHARS + 3

    async def test_pinned_backend_never_connects_to_a_private_answer(self):
        async def rebinding(host, port):
            return ["10.1.2.3"]

        backend = PublicOnlyBackend(rebinding)
        with pytest.raises(BlockedError):
            await backend.connect_tcp("trails.acme-outdoor.example", 443)

    def test_pinned_transport_is_built(self):
        # The conftest swaps the module attribute out; this is the real builder,
        # imported before that happens.
        built = pinned_page_transport(public_dns())
        assert isinstance(built._pool._network_backend, PublicOnlyBackend)


# ---------------------------------------------------------------- the LLM tool loop
def _key(tmp_path):
    f = tmp_path / "k"
    f.write_text("sk-test-123")
    f.chmod(0o600)
    return str(f)


def _answer(content="", calls=None, tokens=(10, 5)):
    message = {"content": content}
    if calls:
        message["tool_calls"] = calls
    return httpx.Response(
        200,
        json={
            "choices": [{"message": message}],
            "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]},
        },
    )


def _call(i, name, args):
    return {
        "id": f"c{i}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


class TestToolLoop:
    async def test_two_tool_rounds_then_an_answer(self, tmp_path):
        bodies = []

        async def provider(request):
            body = json.loads(request.content)
            bodies.append(body)
            if len(bodies) < 3:
                return _answer(calls=[_call(len(bodies), "scores", {"sport_or_league": "nfl"})])
            return _answer("<think>done</think>Dolphins 20, Jets 14, 4th quarter.")

        ran = []

        async def run_tool(name, args):
            ran.append((name, json.loads(args)))
            return "NFL scoreboard:\n- NYJ 14 @ MIA 20, 4:50 - 4th"

        res = await LlmClient(transport=httpx.MockTransport(provider)).ask(
            "dolphins score",
            base_url="https://llm.example/v1",
            model="m",
            key_file=_key(tmp_path),
            tools=lookup.TOOLS,
            run_tool=run_tool,
        )
        assert res.ok and res.text == "Dolphins 20, Jets 14, 4th quarter."
        assert len(bodies) == 3 and len(ran) == 2
        assert bodies[0]["tool_choice"] == "auto" and bodies[2]["tool_choice"] == "none"
        assert [m["role"] for m in bodies[2]["messages"]][-4:] == [
            "assistant",
            "tool",
            "assistant",
            "tool",
        ]
        assert (res.tokens_in, res.tokens_out) == (30, 15)
        assert "thinking" not in bodies[0]

    async def test_tools_rejected_falls_back_to_the_presearch(self, tmp_path):
        bodies = []

        async def provider(request):
            body = json.loads(request.content)
            bodies.append(body)
            if "tools" in body:
                return httpx.Response(400, json={"error": {"message": "tools are not supported"}})
            return _answer("Gold is $3,658 an ounce.")

        res = await LlmClient(transport=httpx.MockTransport(provider)).ask(
            "gold price",
            base_url="https://llm.example/v1",
            model="m",
            key_file=_key(tmp_path),
            context="Lookup results ...<<<\n[prices]\nGold (XAU): $3,657.75\n>>>",
            tools=lookup.TOOLS,
            run_tool=lambda n, a: None,
        )
        assert res.ok and res.tools_rejected and res.text == "Gold is $3,658 an ounce."
        assert "Gold (XAU): $3,657.75" in bodies[-1]["messages"][-1]["content"]

    async def test_the_budget_bounds_the_whole_exchange(self, tmp_path):
        async def slow(request):
            await asyncio.sleep(5)
            return _answer("late")

        start = time.monotonic()
        res = await LlmClient(transport=httpx.MockTransport(slow)).ask(
            "q",
            base_url="https://llm.example/v1",
            model="m",
            key_file=_key(tmp_path),
            timeout=20,
            budget=0.3,
        )
        assert not res.ok and res.error == "timeout" and time.monotonic() - start < 2


# ---------------------------------------------------------------- the engine
class FailingLlm:
    def __init__(self):
        self.calls = []

    async def ask(self, q, **kw):
        self.calls.append((q, kw))
        return LlmResult(ok=False, error="timeout")


@pytest.mark.usefixtures("bot_db")
class TestEngineAsk:
    def eng(self, **kw):
        eng, sent = engine(label="acme-bot", **kw)
        eng.lookups, api, web = lookups()
        return eng, sent, api, web

    async def test_a_plain_question_searches_first(self):
        eng, sent, api, web = self.eng()
        eng.llm = llm = TalkativeLlm("The ridge trail is 12.4 miles.")
        out = await eng.process(chan("ask how long is the acme ridge trail"))
        assert out.decision == policy.REPLIED
        q, kw = llm.calls[0]
        assert q == "how long is the acme ridge trail"
        assert "<<<" in kw["context"] and "The Acme Ridge Trail runs 12.4 miles" in kw["context"]
        assert kw["tools"] is lookup.TOOLS and callable(kw["run_tool"])
        assert out.llm["lookup"][0] == "web_search"
        entry = eng.log[-1]
        assert entry["lookup"] == out.llm["lookup"]
        # One ask against the quota, lookups included.
        from app.othex.bot import store

        assert await store.llm_calls_on(eng.day(eng.settings), store.GLOBAL) == 1

    async def test_llm_failure_answers_with_the_lookup(self):
        eng, sent, _, _ = self.eng()
        eng.llm = FailingLlm()
        await eng.process(chan("ask dolphins score"))
        assert sent[-1][1] == "@[Ada] bot: NYJ 14 @ MIA 20, 4:50 - 4th"
        assert eng.log[-1]["llm"]["fallback"] == "lookup"

    async def test_heat_score_fallback(self):
        eng, sent, _, _ = self.eng()
        eng.llm = FailingLlm()
        await eng.process(chan("ask heat score"))
        assert sent[-1][1] == "@[Ada] bot: MIA 91 @ BOS 88, Final"

    async def test_busy_only_when_nothing_came_back(self):
        eng, sent = engine(label="acme-bot")  # the conftest network: refuses everything
        eng.llm = FailingLlm()
        await eng.process(chan("ask how long is the acme ridge trail"))
        assert sent[-1][1] == "@[Ada] bot: busy, ask again in a minute"

    async def test_slow_lookups_give_a_best_effort_answer(self):
        eng, sent = engine(label="acme-bot")
        eng.lookups, _, _ = lookups(delay=10)
        eng.lookups.presearch_seconds = 0.2
        eng.llm = llm = TalkativeLlm("About 12 miles.")
        start = time.monotonic()
        await eng.process(chan("ask how long is the acme ridge trail"))
        assert time.monotonic() - start < 2
        assert sent[-1][1] == "@[Ada] bot: About 12 miles."
        assert "context" not in llm.calls[0][1]

    async def test_the_ask_budget(self):
        eng, sent = engine(label="acme-bot")
        eng.lookups, _, _ = lookups(delay=10)
        eng.ask_budget = 0.3
        eng.llm = llm = TalkativeLlm("About 12 miles.")
        await eng.process(chan("ask how long is the acme ridge trail"))
        kw = llm.calls[0][1]
        # The LLM gets the same absolute deadline the pre-search had: no
        # fresh second on top of a used-up budget.
        # The event loop may wake a timer up to one clock tick early (about
        # 16 ms on Windows), so allow that much.
        loop = asyncio.get_running_loop()
        tick = time.get_clock_info("monotonic").resolution
        assert kw["deadline"] <= loop.time() + tick and kw["timeout"] <= 0.3
        assert "budget" not in kw

    async def test_sports_follow_up_reruns_scores(self):
        eng, sent, api, _ = self.eng()
        eng.llm = TalkativeLlm("Dolphins 20-14.")
        await eng.process(chan("ask dolphins score"))
        api.requests.clear()
        eng.llm = FailingLlm()
        await eng.process(chan("ask and who won?"))
        assert any(r.url.host == "site.api.espn.com" for r in api.requests)
        assert sent[-1][1] == "@[Ada] bot: NYJ 14 @ MIA 20, 4:50 - 4th"

    @pytest.mark.parametrize("when", ["the search", "a tool of the model"])
    async def test_switched_off_during_a_lookup_asks_the_model_no_more(self, when, tmp_path):
        from app.othex.bot import store

        eng, sent, _api, _web = self.eng()
        requests = []

        async def off():
            await eng.set_settings(eng.settings.model_copy(update={"commands": {"ask": False}}))

        def provider(request):
            requests.append(request)
            call = {"id": "c1", "function": {"name": "scores", "arguments": "{}"}}
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "", "tool_calls": [call]}}],
                    "usage": {"prompt_tokens": 7, "completion_tokens": 3},
                },
            )

        session = eng.lookups.session

        def watched(**kw):
            look = session(**kw)
            name = "presearch" if when == "the search" else "call"
            inner = getattr(look, name)

            async def then_off(*args, **kwargs):
                result = await inner(*args, **kwargs)
                if name == "presearch" or requests:  # the search uses the same calls
                    await off()
                return result

            setattr(look, name, then_off)
            return look

        eng.lookups.session = watched
        key = tmp_path / "key"
        key.write_text("synthetic-key")
        key.chmod(0o600)
        with patch("app.othex.bot.engine.key_file_path", lambda: str(key)):
            eng.llm = LlmClient(transport=httpx.MockTransport(provider))
            out = await eng.process(chan("ask how long is the acme ridge trail"))
        assert out.decision == policy.DISABLED and sent == []
        assert len(requests) == (0 if when == "the search" else 1)
        day = eng.day(eng.settings)
        assert await store.llm_calls_on(day, store.GLOBAL) == 0  # given back

    async def test_model_tools_go_through_the_same_rules(self):
        eng, sent, api, web = self.eng()

        class ToolLlm:
            async def ask(self, q, **kw):
                run = kw["run_tool"]
                self.typed = await run("read_page", json.dumps({"url": "https://10.0.0.5/"}))
                self.score = await run(
                    "scores", json.dumps({"sport_or_league": "nba", "team": "heat"})
                )
                return LlmResult(ok=True, text="Heat won 91-88.", tokens_in=5, tokens_out=5)

        eng.llm = llm = ToolLlm()
        await eng.process(chan("ask how long is the acme ridge trail"))
        assert llm.typed.startswith("(refused") and "MIA 91 @ BOS 88" in llm.score
        assert "10.0.0.5" not in [r.url.host for r in web.requests]
        assert eng.log[-1]["lookup"][-2:] == ["read_page", "scores"]

    async def test_an_ask_in_flight_does_not_hold_up_others(self):
        eng, sent = engine(label="acme-bot", dm_open=True)
        started, release = asyncio.Event(), asyncio.Event()

        class SlowLlm:
            async def ask(self, q, **kw):
                started.set()
                await release.wait()
                return LlmResult(ok=True, text="Done.", tokens_in=1, tokens_out=1)

        eng.llm = SlowLlm()
        task = asyncio.create_task(eng.process(chan("ask how long is the acme ridge trail")))
        await asyncio.wait_for(started.wait(), 5)
        from tests.othex.test_bot import BOB, dm

        out = await asyncio.wait_for(eng.process(dm("ping", key=BOB, sender="Bob")), 2)
        assert out.decision == policy.REPLIED and not task.done()
        release.set()
        await task
        assert [t for _, t in sent][-1] == "@[Ada] bot: Done."


# ---- what a question about the mesh sends out, and to whom (docs/OTHEX.md)
@pytest.mark.usefixtures("bot_db")
class TestWhatLeavesTheServer:
    async def _ask(self, question, tmp_path, nodes=None):
        eng, _, sent = make_engine(on_settings(commands={"ask": True}))
        eng.lookups, api, web = lookups()
        eng.mesh = StrictMesh(eng.wall())
        eng.mesh.nodes = nodes or eng.mesh.nodes
        eng.radio_location = lambda: HERE
        bodies = []

        async def provider(request):
            bodies.append(json.loads(request.content))
            if len(bodies) == 1:  # the model tries the web with the same words
                return _answer(calls=[_call(1, "web_search", {"query": question})])
            return _answer("Here you go.")

        with patch("app.othex.bot.engine.key_file_path", lambda: _key(tmp_path)):
            eng.llm = LlmClient(transport=httpx.MockTransport(provider))
            await eng.process(chan(f"ask {question}"))
        assert len(sent) == 1
        return bodies, api.requests + web.requests

    async def test_a_node_goes_to_the_ai_service_only(self, tmp_path):
        bodies, web = await self._ask("who is Ada", tmp_path)
        assert web == []
        asked = bodies[0]["messages"][-1]["content"]
        assert "who is Ada" in asked
        assert "Ada (companion, key cdcdcdcdcdcd), last heard 2h ago, direct, about " in asked
        everything = json.dumps(bodies)
        assert "cd" * 7 not in everything  # the first 12 characters of a key
        for part in ("28.00", "82.50", "28.54", "81.38"):
            assert part not in everything
        assert "(not searched" in bodies[1]["messages"][-1]["content"]

    @pytest.mark.parametrize("name", ["KZ4DE-7", "ACME", "acme bot"])
    async def test_a_radio_name_no_node_has_goes_to_the_ai_service_only(self, name, tmp_path):
        bodies, web = await self._ask(f"who is {name}", tmp_path)
        assert web == [] and name in bodies[0]["messages"][-1]["content"]

    @pytest.mark.parametrize(
        "question",
        [
            "when was Gold-7 last heard?",
            "last heard from Silver Lake 3",
            "when was Dolphins-2 last seen",
            "who is GOLD-7",
            "who's BTC-1",
            "whos BTC-1",
            "who\u2019s BTC-1",
            "when did we last hear Gold-7?",
            "when was the last time anyone saw Gold-7?",
            "when was the last time anyone saw A-1?",
            "who is node Silver Lake",
            "who is .Hill?",
        ],
    )
    async def test_a_node_named_like_a_price_or_a_team_stays_here_too(self, question, tmp_path):
        assert [r.tool for r in route(question)] == ["mesh_info"]
        bodies, web = await self._ask(question, tmp_path)
        assert web == [] and question in bodies[0]["messages"][-1]["content"]

    @pytest.mark.parametrize(
        "question,name",
        [
            ("when did we last hear Gold-7?", "Gold-7"),
            ("when did you last see Ada?", "Ada"),
            ("when did we last hear A-1?", "A-1"),
            ("when did we last hear from IT-3?", "IT-3"),
            ("when was the last time anyone saw A-1?", "A-1"),
            ("When did anyone last hear from Ada here", "Ada"),
            ("when have you last heard the repeater Hill on the mesh?", "Hill"),
            ("when did the bot hear Gold-7 last", "Gold-7"),
            ("when was the last time you heard from Gold-7?", "Gold-7"),
            ("when was the last time Gold-7 was heard?", "Gold-7"),
            ("when was Gold-7 last heard", "Gold-7"),
            ("last heard from Silver Lake 3", "Silver Lake 3"),
        ],
    )
    async def test_the_node_in_a_question_is_the_one_looked_for(self, question, name):
        assert [r.tool for r in route(question)] == ["mesh_info"]
        asked = []

        class Mesh(StrictMesh):
            async def find_any(self, names, starts, limit=5, marks=""):
                assert name in names
                asked.extend(starts)
                return []

        look = lookups()[0].session(mesh=Mesh(0), now=1_800_000_000)
        assert name in await look.call("mesh_info", {"query": question})
        assert asked[-1] == name

    @pytest.mark.parametrize(
        "question,searched",
        [
            ("when was the last time we saw a snowstorm in Springfield", False),
            ("when did anyone last see it?", False),
            ("last time it rained", True),
        ],
    )
    async def test_other_last_times_are_no_question_about_a_node(
        self, question, searched, tmp_path
    ):
        nodes = [Heard("Italy", "cd" * 32, 1, 1_700_000_000, 0, None, None)]
        bodies, web = await self._ask(question, tmp_path, nodes)
        assert any(question in dict(r.url.params).get("q", "") for r in web) == searched
        assert "Italy" not in bodies[0]["messages"][-1]["content"]

    @pytest.mark.parametrize(
        "question,name",
        [
            ("When was the last time I See It was heard?", "I See It"),
            ("When was the last time we heard A Team last Friday?", "A Team"),
            ("when did we last hear Any Port in the last few days?", "Any Port"),
            ("when did we last see a storm over the bay", "Storm"),
            ("when did anyone last see it at That Old Tower", "That Old Tower"),
            ("when did we last see a \u26a1 over here", "\u26a1"),
            # names that are a common word
            ("When did we last hear a message from Last?", "Last"),
            ("When did we last see a node called Night?", "Night"),
            ("when did we last see any node called night", "Night"),
            ("when did we last hear a word by Night at all?", "Night"),
            ('when did we last hear some "here" on the mesh?', "Here"),
            ("when did we last hear any news from 3?", "3"),
            ("About Hill: when did we last hear it?", "Hill"),
            ("Last, when did we last hear it?", "Last"),
            ("When did we last see a post by 'night'?", "\u26a1Night\u26a1"),
            ("when did we last see a post by \u26a1night?", "\u26a1Night\u26a1"),
            ("When did we last see a post by (\u26a1Night\u26a1)?", "Night"),
            ("When did we last see a post by '3'?", "\u26a1 3"),
            ("When did we last see a post by '!'?", "!"),
            ("when did we last see a post by night?", "Night"),
            ("when did we last see a post by !?", "!"),
            ("night: when did we last hear it?", "Night"),
            ("!: when did we last hear it?", "!"),
            ("Who is node _?", "_"),
            # reads like the answer when there is no such node
            ("when did we last see a post by no node called Ada", "(no node called Ada)"),
            ("who is no node called Ada", "(no node called Ada)"),
            # names that are marks alone
            ("Who is node !?", "!"),
            ("who is !", "!"),
            ("Who is the repeater '!'?", "!"),
            ("Who is node !?", "!?"),
            ("When was ! last heard?", "!"),
            ("When was node ! last heard?", "!"),
            ("when was the last time ! was heard?", "!"),
            ("when did we last hear from ! here?", "!"),
            ("When did we last hear from ... on the mesh?", "..."),
            ("last heard ?", "?"),
        ],
    )
    async def test_no_question_with_a_nodes_name_goes_to_the_web(self, question, name, tmp_path):
        nodes = [Heard(name, "cd" * 32, 1, 1_700_000_000, 0, None, None)]
        bodies, web = await self._ask(question, tmp_path, nodes)
        assert web == []
        assert f"{name} (companion" in bodies[0]["messages"][-1]["content"]

    @pytest.mark.parametrize(
        "question,name",
        [
            ("Who is node !?", "!?"),
            ("who is -?", "-?"),
            ("When was ! last heard?", "!"),
            ("when did we last hear from the repeater '!' lately?", "!"),
            ("who is node ! here?", "!"),
            ("who is _?", "_?"),
            ("Who is node __ here", "__"),
        ],
    )
    async def test_a_name_of_marks_alone_stays_here_also_when_unknown(
        self, question, name, tmp_path
    ):
        bodies, web = await self._ask(question, tmp_path)
        assert web == []
        assert f"(no node called {name} heard here)" in bodies[0]["messages"][-1]["content"]

    @pytest.mark.parametrize("nodes", [["here", "!"], ["Here"], ["Node", "Today"]])
    @pytest.mark.parametrize(
        "question", ["who is node ! here?", "when did we last hear node ! here today?"]
    )
    async def test_the_words_around_a_name_of_marks_are_no_names(self, question, nodes, tmp_path):
        known = [Heard(n, "cd" * 32, 1, 1_700_000_000, 0, None, None) for n in nodes]
        bodies, web = await self._ask(question, tmp_path, known)
        assert web == []
        text = bodies[0]["messages"][-1]["content"]
        assert ("! (companion" if "!" in nodes else "(no node called ! heard here)") in text
        assert not any(f"{n} (companion" in text for n in nodes if n != "!")

    async def test_a_name_that_starts_with_the_marks(self, tmp_path):
        """A node called like the word behind them does not hide it."""
        known = [Heard(n, "cd" * 32, 1, 1_700_000_000, 0, None, None) for n in ("Here", "!Hill")]
        bodies, web = await self._ask("who is node ! here?", tmp_path, known)
        assert web == []
        text = bodies[0]["messages"][-1]["content"]
        assert "!Hill (companion" in text and "Here (companion" not in text

    @pytest.mark.parametrize(
        "question",
        [
            "who is _Hill?",
            "who is hill_top?",
            # far behind in a long question
            "when did we last see a weather update from the repeater North_Hill?",
            "when did we last see a really long and winding weather note from North_Hill?",
            "who is the one that always talks about the weather with North_Hill?",
            "who is the one that always talks about the weather with KD4ABC?",
            "who is the one that always talks about the weather with \u26a1Hill?",
            # about the radio
            "when did we last see a weather update from the repeater Hill?",
            "when did we last hear a message from Hill?",
            "when did we last hear a hello from NORTH?",
            # one word in capitals, and where or when
            "who is NORTH?",
            "who is NORTH here?",
            "who is the NORTH today?",
            "who is WXYZ on the mesh?",
            "who is Hill on the mesh?",
            "who is Hill in our local mesh?",
            "who is 'NORTH' today?",
            "who is \u201cNORTH\u201d right now?",
            "who is NORTH, today?",
            "who is this NORTH?",
            # said behind the name, or before the question
            "when did we last hear a beacon on the mesh?",
            "when did we last see a visit from Hill on the mesh?",
            "when did we last see a visit from Hill over our mesh today?",
            "when did we last hear a song on the radio?",
            "KD4ABC is new here. When did we last see a visit from Hill?",
            "On the mesh, when did we last see a visit from Hill?",
            "when did we last hear a beacon?",
            "On the mesh, who is Hill?",
            "Over our mesh, who is NORTH?",
            "Hey, who is NORTH?",
            "tell me who is Hill_2",
            "Who is NORTH RIGHT NOW?",
            "Who is THIS NORTH?",
            "Who is NORTH here right now?",
            "who is NORTH near the harbor?",
            # written like a name
            "when did we last see a visit from 'NORTH'?",
            "when did we last see a visit from \u201cHill\u201d?",
            "when did we last see a visit from Hill?",
            "when did we last see a visit by hill?",
            "when did we last see something called 'Hill'?",
            # whatever they ask for
            "when did we last see a storm?",
            "when did we last see a hurricane from the Atlantic?",
            "when did we last see a station named Space?",
            "when did we last see a station named Our Base?",
            "when did we last see a station \u00c9CHO?",
            "when did we last see a storm in the past 3 days?",
            "when was the last time we heard a hello from Hill?",
            # places and times in any number
            "Who is NORTH this winter?",
            "Who is NORTH here within the last few days?",
            "Who is NORTH here near the harbor?",
            "who is NORTH down at the harbor these days?",
            "who is \u00c9CHO right now?",
            "Who is NORTH close by?",
            "Who is NORTH a minute ago?",
            "Who is NORTH a minute ago here past the bridge?",
            "Who is NORTH two hours ago at the harbor?",
            "Who is NORTH a couple of days ago past the bridge?",
            "Who is NORTH two miles away?",
            "Who is NORTH upstairs?",
            "Who is NORTH throughout the day?",
            "Right now, who is NORTH?",
            # whatever they ask about the mesh
            "Is Hill on the mesh?",
            "Did you hear 'Hill is on the mesh'?",
            "He said that Hill is new on our mesh, is that so?",
            "Anyone from Springfield in our local mesh?",
            "Is Hill within the mesh?",
            "Hill over mesh, or not?",
        ],
    )
    async def test_an_unknown_name_like_a_radios_stays_here(self, question, tmp_path):
        _, web = await self._ask(question, tmp_path)
        assert web == []

    @pytest.mark.parametrize(
        "question",
        [
            "who is the prime minister of the United Kingdom right now, in 2026?",
            "who is the starting quarterback of the San Francisco 49ers?",
            "who is the best player on the whole hometown team, and why?",
            "who is CEO of Acme Outdoor?",
            "who is 'Ada Lovelace' today?",
            "who is the maker of MeshCore?",
            "who is on SNL tonight?",
            "Hey, who is the governor of Florida?",
            "who is GM in Springfield?",
            "who is PM of Canada right now?",
            "who is Ada Lovelace in the news",
            "who is Ada playing in the movie",
            "what is the news on MeshCore",
            "who sells a mesh for the window",
        ],
    )
    async def test_other_questions_still_go_to_the_web(self, question, tmp_path):
        _, web = await self._ask(question, tmp_path)
        assert web

    @pytest.mark.parametrize("name", ["Hill", "NORTH", "hill"])
    @pytest.mark.parametrize("lead", ["who is ", "Hey, who is this ", "On the mesh, who is "])
    @pytest.mark.parametrize(
        "behind",
        [
            "",
            " right now",
            " RIGHT NOW",
            " here right now",
            ", today",
            " in our local mesh",
            " over the mesh",
            " this winter",
            " here within the last few days",
            " here near the harbor",
            " near the harbor right now",
            " at the moment, please",
            " in the area these days",
            " at the harbor",
            " earlier today",
            " a minute ago",
            " a minute ago here past the bridge",
            " 5 miles away, in the news",
            " a couple of days ago at the harbor",
            " close by",
            " in the news",
            " up at the tower with the big antenna",
            " two miles away",
            ", before the storm came in",
            " upstairs",
            " next door",
        ],
    )
    async def test_a_known_node_is_found_with_a_place_or_time(self, name, lead, behind, tmp_path):
        nodes = [Heard(n, "cd" * 32, 1, 1_700_000_000, 0, None, None) for n in ("Hill", "North")]
        bodies, web = await self._ask(f"{lead}{name}{behind}?", tmp_path, nodes)
        assert web == []
        text = bodies[0]["messages"][-1]["content"]
        assert f"{name.capitalize()} (companion" in text
        assert text.count("(companion") == 1

    @pytest.mark.parametrize("lead", ["", "Hey, ", "tell me ", "On the mesh, ", "Bot: "])
    @pytest.mark.parametrize("name", ["NORTH", "Hill_2", "KD4ABC", "\u26a1Hill", "Hill"])
    def test_however_it_is_written(self, lead, name):
        """No quotes, capitals or words around the name change where the question goes."""
        behind = ["", " here", " RIGHT NOW", " here right now", ", today?", " near the harbor"]
        for who in ("who is ", "Who's ", "WHO IS THE ", "whois this "):
            for left, right in ("  ", "''", '""', "\u201c\u201d", "\u2018\u2019", "()", "<>"):
                for words in (*behind, " on the mesh"):
                    q = f"{lead}{who}{left.strip()}{name}{right.strip()}{words}"
                    there = route(q)[0].tool != "mesh_info" or general_who(q, True)
                    if name != "Hill" or "the mesh" in q.lower():
                        assert not there, q

    @pytest.mark.parametrize(
        "question,tool",
        [
            ("dolphins score, and who is their quarterback?", "scores"),
            ("did the lightning win and who is number 1 in the east", "scores"),
            ("bucs lost. who is the coach, still Bowles?", "scores"),
            ("bucs score and who is QB1", "scores"),
            ("the bucs won, who is next", "scores"),
            ("bitcoin hit 100k and who is buying at $100k", "prices"),
            ("what time is it in Tokyo and who is the PM", "web_search"),
            ("what's the score and who is #1 in the AFC", "web_search"),
            ("weather in Springfield, and who is playing at 7 tonight", "web_search"),
            ("I know who is behind this, do you", "web_search"),
            ("guess who is back", "web_search"),
        ],
    )
    def test_a_question_behind_another_is_looked_up_as_a_whole(self, question, tool):
        assert route(question)[0].tool == tool

    @pytest.mark.parametrize("question", ["who is Hill?", "who is winning the dolphins game"])
    @pytest.mark.parametrize(
        "lead", ["Hey, ", "hi bot ", "tell me ", "Can you please tell us: ", "do you know "]
    )
    def test_a_greeting_changes_nothing(self, question, lead):
        assert route(lead + question)[0].tool == route(question)[0].tool == "mesh_info"
        assert lookup.mesh_names(lead + question) == lookup.mesh_names(question)
        assert general_who(lead + question, True) and general_who(question, True)

    async def test_a_relative_clause_asks_for_nobody(self):
        assert route("the man who is running the show")[0].tool == "web_search"

    @pytest.mark.parametrize("question", ["who is the governor of Florida ?", "who is he ?!"])
    async def test_a_mark_behind_a_space_is_no_name(self, question, tmp_path):
        nodes = [Heard("?", "cd" * 32, 1, 1_700_000_000, 0, None, None)]
        _, web = await self._ask(question, tmp_path, nodes)
        assert web

    async def test_many_names_are_compared_beside_the_event_loop(self, test_db, monkeypatch):
        from app.othex.bot import meshinfo

        await self._heard(test_db, monkeypatch, ["\u26a1", "\u26a1 Hill", "Hill \u2600"])
        where, real = set(), meshinfo.name_key

        def name_key(name):
            if "Hill" in name:
                where.add(threading.current_thread() is threading.main_thread())
            return real(name)

        monkeypatch.setattr(meshinfo, "name_key", name_key)
        found = await MeshInfo().find_any(["\u26a1"], ["\u26a1"], marks="\u26a1")
        assert [h.name for h in found] == ["\u26a1"]
        assert where == {False}

    @pytest.mark.parametrize(
        "question",
        [
            "who is Gold Monday at the marina?",
            "who is Gold back at the marina?",
            "who is Ada Monday morning?",
            "who is Ada a few years ago?",
            "who is Ada on Christmas morning?",
            "who is Hill with the big antenna",
            "who is Hill, the guy near the lake",
            "who is Hill that keeps dropping out",
        ],
    )
    async def test_a_known_node_is_found_with_any_words_behind_it(self, question, tmp_path):
        nodes = [
            Heard(n, "cd" * 32, 1, 1_700_000_000, 0, None, None) for n in ("Hill", "Ada", "Gold")
        ]
        bodies, web = await self._ask(question, tmp_path, nodes)
        assert web == []
        text = bodies[0]["messages"][-1]["content"]
        assert f"{question.split()[2].strip(',')} (companion" in text
        assert text.count("(companion") == 1

    async def test_long_ago_does_not_send_a_radio_name_out(self, tmp_path):
        bodies, web = await self._ask("Who is NORTH a few years ago?", tmp_path)
        assert web == [] and "NORTH" in bodies[0]["messages"][-1]["content"]

    @pytest.mark.parametrize(
        "question",
        [
            "who is Taylor Swift",
            "who is taylor swift",
            "who is Florida governor",
            "who is Miami heat coach",
        ],
    )
    async def test_a_longer_name_is_not_the_node(self, question, tmp_path):
        nodes = [
            Heard(n, "cd" * 32, 1, 1_700_000_000, 0, None, None)
            for n in ("Miami", "Taylor", "Florida")
        ]
        _, web = await self._ask(question, tmp_path, nodes)
        assert web

    @pytest.mark.parametrize("name", ["Hill Top", "New Hope", "Most Wanted"])
    async def test_a_name_with_a_counting_word_is_still_a_name(self, name, tmp_path):
        nodes = [Heard(n, "cd" * 32, 1, 1_700_000_000, 0, None, None) for n in (name, "North")]
        bodies, web = await self._ask(f"Is {name} on the mesh?", tmp_path, nodes)
        assert web == []
        text = bodies[0]["messages"][-1]["content"]
        assert f"{name} (companion" in text and text.count("(companion") == 1

    @pytest.mark.parametrize(
        "question",
        [
            "wiki Ada on the mesh",
            "tide near Ada on the mesh",
            "weather near Ada on the mesh",
            "wiki when was Ada last heard?",
        ],
    )
    async def test_a_command_word_sends_no_mesh_question_out(self, question, tmp_path):
        bodies, web = await self._ask(question, tmp_path)
        assert web == []
        assert "Ada (companion" in bodies[0]["messages"][-1]["content"]

    async def test_who_is_with_more_words_is_not_about_the_node(self, tmp_path):
        _, web = await self._ask("who is Ada playing in the movie", tmp_path)
        assert any("who is Ada playing" in dict(r.url.params).get("q", "") for r in web)

    @pytest.mark.parametrize(
        "question",
        [
            "who is Miami playing tonight",
            "who is Miami Vice tonight",
            "who is up in the polls",
            "who is second in the east",
        ],
    )
    async def test_a_node_with_a_common_name_does_not_get_every_question(self, question, tmp_path):
        nodes = [
            Heard(n, "cd" * 32, 1, 1_700_000_000, 0, None, None) for n in ("Miami", "Up", "Second")
        ]
        _, web = await self._ask(question, tmp_path, nodes)
        assert web

    @pytest.mark.parametrize(
        "question",
        [
            "Is Hill on the mesh?",
            "Did you hear 'Hill is on the mesh'?",
            "is hill online on our local mesh",
            "Is the repeater Hill up over the mesh right now?",
            "How far away is Hill through our mesh?",
        ],
    )
    async def test_a_question_about_the_mesh_finds_the_node_in_it(self, question, tmp_path):
        nodes = [Heard(n, "cd" * 32, 1, 1_700_000_000, 0, None, None) for n in ("Hill", "North")]
        bodies, web = await self._ask(question, tmp_path, nodes)
        assert web == []
        text = bodies[0]["messages"][-1]["content"]
        assert "Hill (companion" in text and text.count("(companion") == 1

    async def test_a_question_about_the_mesh_without_a_known_name(self, tmp_path):
        bodies, web = await self._ask("Is Hill on the mesh?", tmp_path)
        assert web == []
        text = bodies[0]["messages"][-1]["content"]
        assert "no node heard here is named in the question" in text and "42 nodes" in text
        bodies, _ = await self._ask("How many nodes are on the mesh with Ada?", tmp_path)
        text = bodies[0]["messages"][-1]["content"]
        assert "42 nodes" in text and "Ada (companion" not in text

    @pytest.mark.parametrize("lead", ["", "Hey, ", "tell me ", "Right now, "])
    @pytest.mark.parametrize(
        "question,tools",
        [
            ("who is the creator of bitcoin?", ["mesh_info", "web_search"]),
            ("who is buying gold this year?", ["mesh_info", "web_search", "news"]),
            ("who is the quarterback of the bucs?", ["mesh_info", "web_search"]),
            ("who is winning the bucs game?", ["mesh_info", "scores"]),
            ("who is playing the bucs tonight?", ["mesh_info", "scores"]),
            ("who is facing the bucs?", ["mesh_info", "scores"]),
            ("who is beating the heat?", ["mesh_info", "scores"]),
        ],
    )
    async def test_a_greeting_changes_no_lookup(self, lead, question, tools):
        lk, _, _ = lookups()
        ask = lookup.AskLookup(lk, mesh=StrictMesh(0), here=HERE, now=0)
        asked = []

        async def call(tool, _args):
            asked.append(tool)
            found = lookup.Found(tool, ok=True, text="x", nobody=tool == "mesh_info", rank=1)
            ask.found.append(found)
            return "x"

        ask.call = call
        await ask._presearch(lead + question, "")
        if lead == "Right now, " and "web_search" in tools and "news" not in tools:
            tools = [*tools, "news"]  # "right now" asks for the news wherever it stands
        assert [t for t in asked if t != "read_page"] == tools

    @pytest.mark.parametrize(
        "text,found",
        [
            ("we saw a storm, or the A-Team's van", ["A Team", "Storm"]),
            ("we saw a snowstorm", []),
            ("it was here on Silver Lake 3", ["Silver Lake 3"]),
            ("hello \u26a1", ["\u26a1"]),
            ("rain - or some wind. in the past 3 days?", []),  # not the nodes "?", "-", "." and 3
            ("CAF\u00c9 rio", ["cafe Rio", "cafe Rio"]),
            ("", []),
        ],
    )
    async def test_names_in_a_text(self, text, found, test_db, monkeypatch):
        nodes = ["It", "A Team", "Storm", "Silver Lake", "Silver Lake 3", "\u26a1", "Here"]
        nodes += ["?", "-", ".", "3"]
        await self._heard(test_db, monkeypatch, [*nodes, "cafe Rio", "cafe Rio"])
        assert [h.name for h in await MeshInfo().named_in(text)] == found

    @pytest.mark.parametrize(
        "text,found",
        [
            ("When did we last see a storm last night?", []),
            ("Last time it was here at night. When was that?", []),
            ("a word from last", ["Last"]),
            ("a word from the Last here", ["Last"]),
            ("we saw Night last time", ["Night"]),
            ("When did I see it", []),
            ("a word from I", ["I"]),
            ("what's 's'?", ["S"]),
            ("what's that", []),
            ("the repeater 3 or node ?", ["3", "?"]),
        ],
    )
    async def test_a_common_word_as_a_name(self, text, found, test_db, monkeypatch):
        await self._heard(
            test_db, monkeypatch, ["Last", "Night", "When", "Here", "I", "S", "3", "?"]
        )
        assert [h.name for h in await MeshInfo().named_in(text)] == found

    async def test_many_nodes_of_one_name_leave_room_for_the_other(self, test_db, monkeypatch):
        await self._heard(test_db, monkeypatch, ["Hill", "Hill", "Hill", "Ridge"])
        found = await MeshInfo().named_in("a message from Hill and Ridge", limit=3)
        assert [h.name for h in found] == ["Hill", "Hill", "Ridge"]

    @pytest.mark.parametrize(
        "text,found",
        [
            ("a message from Hill and Red Hill", ["Hill", "Red Hill"]),
            ("a message from Red Hill and Hill", ["Hill", "Red Hill"]),
            ("a message from Red Hill", ["Red Hill"]),
            ("the Red Hill Red Hill", ["Red Hill"]),
            ("a word from Night Owl last night", ["Night Owl"]),
            ("a word from Night Owl and Night", ["Night", "Night Owl"]),
            ("Hill hill", ["Hill"]),
            ("red-hill. HILL", ["Hill", "Red Hill"]),
        ],
    )
    async def test_a_name_within_a_longer_one(self, text, found, test_db, monkeypatch):
        await self._heard(test_db, monkeypatch, ["Hill", "Red Hill", "Night", "Night Owl"])
        assert sorted(h.name for h in await MeshInfo().named_in(text)) == found

    @pytest.mark.parametrize(
        "asked,name",
        [
            (".Hill", ".Hill"),
            ("hill", ".Hill"),
            ("\u00e9loise", "\u00c9loise"),
            ("eloise", "\u00c9loise"),
            ("zoe  9", "\u26a1\ufe0fZoe 9"),
            ("Ada", "Ada"),
            ("silver", "Silver Lake"),
            ("\u00e9lo", "\u00c9loise"),
            ("Bob", None),
            ("\u26a1", "\u26a1\ufe0fZoe 9"),
        ],
    )
    async def test_a_name_is_found_however_it_is_typed(self, test_db, monkeypatch, asked, name):
        from app.repository import contacts as contacts_repo

        monkeypatch.setattr(contacts_repo, "db", test_db)
        nodes = [".Hill", "\u00c9loise", "\u26a1\ufe0fZoe 9", "Adam", "Ada", "Silver Lake"]
        async with test_db.tx() as conn:
            for n, node in enumerate(nodes):
                await conn.execute(
                    "INSERT INTO contacts (public_key, name, type, last_seen) VALUES (?, ?, 1, ?)",
                    (f"{n:02x}" * 32, node, 1_700_000_000 - n),
                )
        assert [h.name for h in await MeshInfo().find(asked)] == ([name] if name else [])

    @pytest.mark.parametrize(
        "question,name",
        [
            ("when have we last heard A Star Here?", "A Star Here"),
            ("when did we last see A Team Last?", "A Team Last"),
            ("when did anyone last hear It On The Air", "It On The Air"),
            ("when did we last hear from A Star here lately on the mesh?!", "A Star"),
            ("when did we last hear From A Hill?", "From A Hill"),
            ("when was the last time That Tower was heard?", "That Tower"),
            ("when was the last time we saw That\nTower?", "That Tower"),
            ("when was Last Stop heard?", "Last Stop"),
            ("when was Ada Last heard", "Ada Last"),
            ("when was I See You last heard?", "I See You"),
            ("last heard from A Star Here", "A Star Here"),
            ("who is The Ada Here?", "The Ada Here"),
            ("who is Ada on the mesh?", "Ada"),
            (f"{'please ' * 20}when did we last see A Star Here", "A Star Here"),
        ],
    )
    async def test_every_name_a_question_may_mean_is_looked_for_first(
        self, tmp_path, question, name
    ):
        """No word of a known name is taken for a word of the question."""
        others = [Heard("Adam", "ab" * 32, 1, 1_700_000_000, 0, None, None)]
        node = Heard(name, "cd" * 32, 1, 1_700_000_000, 0, None, None)
        bodies, web = await self._ask(question, tmp_path, [*others, node])
        asked = bodies[0]["messages"][-1]["content"]
        assert web == [] and f"{name} (companion" in asked and "Adam (" not in asked

    @pytest.mark.parametrize(
        "question,text",
        [
            ("when did we last hear A-1?", "(no node called A-1 heard here)"),
            ("when did we last hear Gold?", "Gold-7 (companion"),
            ("when did we last see a storm", "(no node called a storm heard here)"),
            ("when was A-1 last seen on the mesh", "(no node called A-1 heard here)"),
            ("when was the last time we heard A-1", "(no node called A-1 heard here)"),
            ("when was last seen Gold-7", "Gold-7 (companion"),
            ('when did we last hear "Gold-7" here?', "Gold-7 (companion"),
            ("when was We last heard?", "We (companion"),
            ("when did we last hear Last?", "Last (companion"),
            ("when did we last hear We on the mesh", "We (companion"),
        ],
    )
    async def test_a_node_named_like_a_word_of_the_question(self, question, text):
        """It answers only a question about itself."""
        names = ["We", "Last", "On the Mesh", "I", "The", "Heard", "Time", "Gold-7"]
        nodes = [
            Heard(name, f"{n:02x}" * 32, 1, 1_700_000_000, 0, None, None)
            for n, name in enumerate(names)
        ]
        mesh = StrictMesh(1_800_000_000)
        mesh.nodes = nodes
        look = lookups()[0].session(mesh=mesh, now=mesh.now)
        assert (await look.call("mesh_info", {"query": question})).startswith(text)

    @pytest.mark.parametrize(
        "question,nodes,found",
        [
            ("When was Ada last seen here?", ["Ada West", "Here"], ["Ada West"]),
            ("When did we last hear Ada?", ["\u00c1da", "WE"], ["\u00c1da"]),
            ("When did we last see a storm?", ["We"], []),
            ("when was Last Stop heard?", ["Stop", "Last Stop"], ["Last Stop", "Stop"]),
            ("when was last stop heard?", ["Stop", "Last Stop"], ["Last Stop", "Stop"]),
            ("when was Ada Last heard?", ["Ada", "Ada Last"], ["Ada Last", "Ada"]),
            ("when was Ada last heard?", ["Ada Last", "Ada"], ["Ada", "Ada Last"]),
            ("when was \u00c1da Last heard?", ["Ada", "Ada Last"], ["Ada Last", "Ada"]),
            ("when did we last hear Hill Here?", ["Hill", "Hill Here"], ["Hill Here", "Hill"]),
        ],
    )
    async def test_a_question_that_fits_two_nodes_gives_both(
        self, question, nodes, found, test_db, monkeypatch
    ):
        from app.repository import contacts as contacts_repo

        monkeypatch.setattr(contacts_repo, "db", test_db)
        async with test_db.tx() as conn:
            for n, node in enumerate(nodes):
                await conn.execute(
                    "INSERT INTO contacts (public_key, name, type, last_seen) VALUES (?, ?, 1, ?)",
                    (f"{n:02x}" * 32, node, 1_700_000_000 - n),
                )
        look = lookups()[0].session(mesh=MeshInfo(), now=1_800_000_000)
        text = await look.call("mesh_info", {"query": question})
        if found:
            assert [line.split(" (")[0] for line in text.split("\n")] == found
        else:
            assert text.startswith("(no node called")

    @pytest.mark.parametrize(
        "question,found",
        [
            ("When was Last seen here?", ["Last"]),
            ("When was Last heard on the mesh?", ["Last"]),
            ("When was Last heard from?", ["Last"]),
            ("When was Last heard ?", ["Last"]),
            ("When was Last seen yesterday?", ["Last"]),
            ("When was Last heard on air?", ["Last"]),
            ("When was Last heard by me?", ["Last"]),
            ("When was Last seen this morning?", ["Last"]),
            ("When was Last heard in the harbor?", ["Last"]),
            ("When was Last heard over the weekend here?", ["Last"]),
            ("When was the Last seen last night?", ["Last"]),
            ("When was Yesterday last seen yesterday?", ["Yesterday"]),
            ("When was Yesterday heard yesterday?", ["Yesterday"]),
            ("When did we last hear from Yesterday?", ["Yesterday"]),
            ("When did we last hear Last yesterday?", ["Last"]),
            ("When did we last hear Gold-7 this morning?", ["Gold-7"]),
            ("When did we last hear from Gold-7 last night on the mesh?", ["Gold-7"]),
            ("when was last heard on air yesterday?", ["Last"]),
            ("when was last heard near the harbor?", ["Last"]),
            ("when was last heard Gold-7 yesterday?", ["Gold-7"]),
            ("last heard Yesterday", ["Yesterday"]),
            ("When did we last hear Gold-7 near the harbor?", ["Gold-7"]),
            ("When did we last hear from Last an hour ago?", ["Last"]),
            ("When was The last heard again?", ["The"]),
            ("When was the node Heard last heard here?", ["Heard"]),
            ("When was Last heard by anyone here?", ["Last"]),
            ("When was the Last seen here?", ["Last"]),
            ("When was the node Last heard lately?", ["Last"]),
            ("When was Last last heard on the mesh?", ["Last"]),
            ("When was Last here last heard?", ["Last"]),
            ("When was We last seen here?", ["We"]),
            ("When was On the Mesh last heard here?", ["On the Mesh"]),
            ("When did we last hear from Last?", ["Last"]),
            ("When did we last hear from last?", ["Last"]),
            ("When did we last hear from Last here?", ["Last"]),
            ("When did we last hear Last on the mesh?", ["Last"]),
            ("When did we last hear the Last?", ["Last"]),
            ("When did we last hear from \u201cLast\u201d here?", ["Last"]),
            ("When did we last hear from We?", ["We"]),
            ("When did we last hear We last?", ["We"]),
            ("When did we last hear from here?", ["Here"]),
            ("When did we last hear Here here?", ["Here"]),
            ("When did we last hear Here on the mesh?", ["Here"]),
            ("When did we last hear from Here lately?", ["Here"]),
            ("When did we last hear On the Mesh?", ["On the Mesh"]),
            ("When did we last hear On the Mesh here?", ["On the Mesh"]),
            ("When did we last hear the repeater here?", ["Repeater"]),
            ("When did we last hear from the repeater Here?", ["Here"]),
            ("When was the last time we heard Last here?", ["Last"]),
            ("When was the last time Last was heard here?", ["Last"]),
            ("When was the last time we heard from Last?", ["Last"]),
            ("last heard from Last", ["Last"]),
            ("last heard Here", ["Here"]),
            ("when was last seen Here?", ["Here"]),
            ("when was last seen Gold-7 here", ["Gold-7"]),
            ("when was last seen \u201cGold-7\u201d", ["Gold-7"]),
            ("when was last Gold-7 heard?", ["Gold-7"]),
            ("When was Gold-7 last seen here?", ["Gold-7"]),
            ("who is Last?", ["Last"]),
            ("who is the Last here?", ["Last"]),
            ("who is Here on the mesh?", ["Here"]),
            ("Last", ["Last"]),
        ],
    )
    async def test_a_word_of_the_question_or_a_name(self, question, found, test_db, monkeypatch):
        """Nodes are named like every word a question may have around a name."""
        names = ["Here", "We", "Last", "From", "The", "Repeater", "Lately", "Heard", "Seen"]
        await self._heard(test_db, monkeypatch, [*names, "Yesterday", "On the Mesh", "Gold-7"])
        look = lookups()[0].session(mesh=MeshInfo(), now=1_800_000_000)
        text = await look.call("mesh_info", {"query": question})
        assert [line.split(" (")[0] for line in text.split("\n")] == found

    def test_every_way_to_ask_finds_the_name(self):
        """Each question form, with each phrase behind it, for nodes named like the words
        of a question. The first name to try that a node has must be the one asked for."""
        names = ["Here", "We", "Last", "From", "The", "Repeater", "Heard", "Seen", "Yesterday"]
        names += ["Me", "In", "On the Mesh", "By Me", "Harbor", "Hill", "Last Stop", "Node Runner"]
        asked = [
            *("When was {} last heard", "When was {} seen", "When was the node {} last heard"),
            *("When was the last time {} was heard", "When was the last time we heard from {}"),
            *("When did we last hear {}", "When did we last hear from {}", "when did you see {}"),
        ]
        behind = [
            *("", "here", "lately", "today", "this morning", "last night", "on the mesh", "by me"),
            *("near the harbor", "over the hill", "from here", "since yesterday", "around noon"),
            *("last Friday", "this season", "in the last week", "within the past 3 days"),
            *("yesterday morning", "again", "again today", "an hour ago", "the other day", "ever"),
            *("anywhere", "so far", "at all", "with the new antenna", "on Monday", "near Hill"),
        ]
        wrong = []
        for form in asked:
            for name in names:
                for phrase in behind:
                    question = f"{form.format(name)} {phrase}".strip() + "?"
                    found = [n for n in mesh_names(question) if n in names]
                    if found[:1] != [name]:
                        wrong.append((question, found[:1]))
        assert not wrong

    def test_a_long_question_is_read_at_once(self):
        from time import perf_counter

        for words in ("in the ", "a ", "last heard ", "last night ", "yesterday "):
            start = perf_counter()
            assert len(mesh_names("when did we last hear " + words * 60)) < 50
            assert perf_counter() - start < 1

    @staticmethod
    async def _heard(test_db, monkeypatch, nodes):
        """Contacts with these names, the first heard last."""
        from app.repository import contacts as contacts_repo

        monkeypatch.setattr(contacts_repo, "db", test_db)
        async with test_db.tx() as conn:
            for n, node in enumerate(nodes):
                await conn.execute(
                    "INSERT INTO contacts (public_key, name, type, last_seen) VALUES (?, ?, 1, ?)",
                    (f"{n:064x}", node, 1_700_000_000 - n),
                )

    @pytest.mark.parametrize(
        "question,nodes,found",
        [
            (
                "when was Ada last heard?",
                ["Ada", "Ada", "Ada", "Ada Last"],
                ["Ada", "Ada", "Ada Last"],
            ),
            (
                "when was Ada Last heard?",
                ["Ada", "Ada", "Ada", "Ada Last"],
                ["Ada Last", "Ada", "Ada"],
            ),
            (
                "who is Repeater Hill!",
                ["Repeater Hill!", "Repeater Hill", "Hill!", "Hill"] * 2,
                ["Repeater Hill!", "Repeater Hill", "Hill!", "Hill"],
            ),
            ("who is Hill?", ["HILL", "HILL", "hill", "Hill", "Hill"], ["Hill", "Hill", "HILL"]),
            (
                "When did we last hear Walk on Water near the harbor yesterday?",
                ["Walk on Water", "Walk on", "Water", "Harbor", "Yesterday"],
                ["Walk on Water"],
            ),
            (
                "when was \u00e1da last heard?",
                ["\u00c1da", "\u00e1da Last"],
                ["\u00e1da Last", "\u00c1da"],
            ),
            ("when was Ada last heard?", ["\u00c1da", "Ada Last"], ["Ada Last", "\u00c1da"]),
            ("when was Ada last heard?", ["\u26a1Ada", "Ada Last"], ["Ada Last", "\u26a1Ada"]),
            ("when was Ada last heard?", [".Ada", "Ada", "ADA LAST"], ["Ada", "ADA LAST"]),
            ("who is Ada  West?", ["Ada   West", "Ada"], ["Ada West"]),
            ("who is 50%_a?", ["50 xa", "50%_a \\ b", "50%_a"], ["50%_a"]),
            (
                "who is Gold?",
                [*(f"Gold {n}" for n in range(9)), "Gol"],
                ["Gold 0", "Gold 1", "Gold 2"],
            ),
        ],
    )
    async def test_every_name_that_fits_has_a_place(
        self, question, nodes, found, test_db, monkeypatch
    ):
        """However many contacts have the other one, and however it is written."""
        await self._heard(test_db, monkeypatch, nodes)
        look = lookups()[0].session(mesh=MeshInfo(), now=1_800_000_000)
        text = await look.call("mesh_info", {"query": question})
        assert [line.split(" (")[0] for line in text.split("\n")] == found

    async def test_the_very_name_comes_before_ones_like_it(self, test_db, monkeypatch):
        from app.repository import contacts as contacts_repo

        monkeypatch.setattr(contacts_repo, "db", test_db)
        async with test_db.tx() as conn:
            for n, node in enumerate([".Hill", "Hill!", "\u2605Hill", "Hill", "Popeye"]):
                await conn.execute(
                    "INSERT INTO contacts (public_key, name, type, last_seen) VALUES (?, ?, 1, ?)",
                    (f"{n:02x}" * 32, node, 1_700_000_000 - n),
                )
        look = lookups()[0].session(mesh=MeshInfo(), now=1_800_000_000)

        async def lines(question):
            return (await look.call("mesh_info", {"query": question})).split("\n")

        for question, names in (("who is Hill?", ["Hill"]), ("who is Hill!", ["Hill!", "Hill"])):
            assert [line.split(" (")[0] for line in await lines(question)] == names
        assert len(await lines("when did we last hear the repeater *Hill* here?")) == 3
        assert await lines("who is the pope?") == ["(no node called the pope heard here)"]

    @pytest.mark.parametrize(
        "question,best",
        [
            ("who is Repeater Hill", "Repeater Hill (repeater"),
            ("who is node Repeater Hill", "Repeater Hill (repeater"),
            ("who is the repeater Ada", "Ada (companion"),
            ("when was the node Ada last heard", "Ada (companion"),
            ("who is Node Runner", "Node Runner (companion"),
            ("who is Repeater Hil", "Repeater Hill (repeater"),
            ("when did we last hear A Team?", "A Team (companion"),
            ("when did we last see That Tower here", "That Tower (repeater"),
        ],
    )
    async def test_a_node_whose_name_begins_like_a_kind_of_node(self, question, best, tmp_path):
        nodes = [
            Heard("Repeater Hill", "ef" * 32, 2, 1_700_000_000, 1, None, None),
            Heard("Hillary", "ee" * 32, 1, 1_700_000_000, 1, None, None),
            Heard("Runner", "aa" * 32, 1, 1_700_000_000, 1, None, None),
            Heard("Node Runner", "ac" * 32, 1, 1_700_000_000, 1, None, None),
            Heard("Ada", "cd" * 32, 1, 1_700_000_000, 0, None, None),
            Heard("A Team", "ab" * 32, 1, 1_700_000_000, 0, None, None),
            Heard("That Tower", "ba" * 32, 2, 1_700_000_000, 0, None, None),
        ]
        bodies, web = await self._ask(question, tmp_path, nodes)
        assert web == [] and f"{best}, key" in bodies[0]["messages"][-1]["content"]

    @pytest.mark.parametrize("question", ["gold price", "how much is bitcoin", "who sells gold"])
    async def test_a_price_is_still_looked_up(self, question, tmp_path):
        assert [r.tool for r in route(question)] == ["prices"]
        _, web = await self._ask(question, tmp_path)
        assert web

    async def test_another_name_goes_to_the_web(self, tmp_path):
        _, web = await self._ask("who is Buckaroo Banzai", tmp_path)
        assert any("Buckaroo Banzai" in dict(r.url.params).get("q", "") for r in web)


@pytest.mark.usefixtures("bot_db")
@pytest.mark.parametrize("reads", ["the channel", "no channel", "nothing"])
async def test_a_protected_radio_reads_its_channels_before_anyone_is_asked(monkeypatch, reads):
    """The start-up may have skipped them: without the channel no answer could go out."""
    from contextlib import asynccontextmanager

    from app.othex import readonly
    from app.radio import radio_manager
    from app.services.radio_runtime import radio_runtime

    ctx, read = chan("ask how are blue boats made?"), []

    @asynccontextmanager
    async def radio_operation(_name, **_kw):
        yield object()

    async def read_channel_slots(_mc, manager):
        read.append(1)
        if reads == "the channel":
            manager.note_channel_slot_loaded(ctx.channel_key, 3)
        manager.channel_slots_read = reads != "nothing"

    monkeypatch.setattr(readonly, "protect_enabled", lambda: True)
    monkeypatch.setattr(readonly, "read_channel_slots", read_channel_slots)
    monkeypatch.setattr(radio_runtime, "radio_operation", radio_operation, raising=False)
    radio_manager.reset_channel_send_cache()
    eng, _, sent = make_engine(on_settings(commands={"ask": True}))
    eng.lookups, api, web = lookups()
    eng.llm = Says("With paint.")
    eng.protected_block, eng.channels_unread = _protected_block, _channels_unread
    try:
        outcome = await eng.process(ctx)
    finally:
        radio_manager.reset_channel_send_cache()
    assert read == [1]
    if reads == "the channel":
        assert outcome.decision == policy.REPLIED and sent and web.requests
    else:
        assert not sent and api.requests + web.requests == []
        assert outcome.reason.startswith(
            "channel is not on the radio" if reads == "no channel" else "the channels on the"
        )


# ---- switched off meanwhile (1.2.1)
def switch_off(eng) -> None:
    """As a save elsewhere does: the running reply sees the new settings at its next check."""
    eng.settings = eng.settings.model_copy(update={"commands": {"ask": False}})


@pytest.mark.usefixtures("bot_db")
class TestSwitchedOffMeanwhile:
    async def test_the_second_lookup_of_one_answer_is_not_made(self):
        eng, _, sent = make_engine(on_settings(commands={"ask": True}))
        eng.lookups, api, web = lookups()
        seen = []

        class TwoTools:
            async def ask(self, q, *, run_tool, **kw):
                switch_off(eng)
                before = len(api.requests)
                seen.append(await run_tool("news", {"query": "blue boats"}))
                seen.append(await run_tool("wikipedia", {"query": "blue boats"}))
                seen.append(len(api.requests) - before)
                return LlmResult(ok=True, text="42", tokens_in=7, tokens_out=3)

        eng.llm = TwoTools()
        await eng.process(chan("ask how are blue boats made?"))
        assert seen == ["(refused: switched off)", "(refused: switched off)", 0]
        assert sent == []

    @pytest.mark.parametrize("status", [200, 302, 500])
    async def test_nothing_follows_the_first_request(self, status):
        """No instant answers, no result page, no Wikipedia, and no redirect is followed."""
        eng, _, sent = make_engine(on_settings(commands={"ask": True}))

        def first(_request):
            switch_off(eng)
            where = {"location": "https://api.duckduckgo.com/"} if status == 302 else {}
            return httpx.Response(status, text=DDG_LITE if status == 200 else "", headers=where)

        eng.lookups, api, web = lookups({("lite.duckduckgo.com", "/lite/"): first})
        eng.llm = FailingLlm()
        await eng.process(chan("ask how are blue boats made?"))
        assert api.hosts() == ["lite.duckduckgo.com"] and web.requests == []
        assert sent == []

    async def test_a_keyword_question_stops_too(self):
        eng, _, _ = make_engine(on_settings(commands={"ask": True}))
        eng.lookups, api, _ = lookups()
        look = eng.lookups.session(stop=eng._refused(chan("ask x"), test=False))
        switch_off(eng)
        await look.call("tide", {"arg": "Naples"}, keyword=True)
        assert api.requests == []
        # what others ask at the same time is not concerned
        await eng.lookups.session().call("news", {"query": "blue boats"})
        assert api.hosts() == ["news.google.com"]

    async def test_a_weather_question_stops_too(self):
        eng, _, sent = make_engine(on_settings(commands={"weather": True}))
        asked = []

        def places(request):
            asked.append(request.url.host)
            eng.settings = eng.settings.model_copy(update={"commands": {"weather": False}})
            place = {"name": "Springfield", "latitude": 1.0, "longitude": 2.0}
            return httpx.Response(200, json={"results": [place]})

        eng.weather = WeatherClient(transport=httpx.MockTransport(places))
        await eng.process(chan("weather Springfield"))
        assert len(asked) == 1 and sent == []

    @pytest.mark.parametrize("how", ["command", "channel", "cancelled"])
    async def test_an_answer_that_is_not_sent_does_not_count(self, how):
        s = on_settings(commands={"ask": True})
        eng, _, sent = make_engine(s)
        eng.lookups, _, _ = lookups()
        ctx = chan("ask how are blue boats made?")

        class Answers:
            async def ask(self, q, **kw):
                if how == "command":
                    switch_off(eng)
                elif how == "channel":
                    eng.settings = eng.settings.model_copy(update={"channels": {}})
                return LlmResult(ok=True, text="With paint.", tokens_in=7, tokens_out=3)

        async def cancelled(*_args):
            raise asyncio.CancelledError

        eng.llm = Answers()
        if how == "cancelled":
            eng._send_parts = cancelled
            with pytest.raises(asyncio.CancelledError):
                await eng.process(ctx)
        else:
            assert (await eng.process(ctx)).decision == policy.DISABLED
        day = eng.day(s)
        assert sent == []
        assert await store.llm_calls_on(day, store.GLOBAL) == 0
        assert await store.llm_calls_on(day, f"user:{ctx.user_id}") == 0
        totals = await store.daily_totals(1)
        assert totals[0]["tokens_in"] == 7 and totals[0]["tokens_out"] == 3
        assert eng._followup_for(ctx) == []

    async def test_a_send_the_radio_refused_does_not_count(self):
        s = on_settings(commands={"ask": True})
        eng, _, _ = make_engine(s)
        eng.lookups, _, _ = lookups()
        eng.llm = Says("With paint.")

        async def refused(_ctx, _text):
            raise SendBlocked(policy.DISABLED, "turned off before sending")

        eng.send = refused
        ctx = chan("ask how are blue boats made?")
        assert (await eng.process(ctx)).decision == policy.DISABLED
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 0
        assert eng._followup_for(ctx) == []

    async def test_a_radio_that_is_not_connected_costs_nothing(self):
        """No site and no AI service is asked for an answer that cannot go out."""
        s = on_settings(commands={"ask": True, "weather": True})
        eng, _, sent = make_engine(s)
        eng.radio_trouble = _radio_trouble  # the app's own radio: none is connected
        asked = []

        class Asked:
            async def ask(self, q, **_kw):
                asked.append(q)

            async def lookup(self, place, *_args, **_kw):
                asked.append(place)

            def session(self, **_kw):
                asked.append("session")

        eng.llm = eng.weather = eng.lookups = Asked()
        for text in ("ask how are blue boats made?", "ask price of gold", "weather Springfield"):
            ctx = chan(text)
            outcome = await eng.process(ctx)
            assert (outcome.decision, outcome.reason) == (policy.ERROR, "Radio not connected")
        assert asked == [] and sent == []
        day = eng.day(s)
        assert await store.llm_calls_on(day, store.GLOBAL) == 0
        assert await store.llm_calls_on(day, f"user:{ctx.user_id}") == 0
        assert eng.rate.last_global is None and eng._last_tx is None
        assert eng._followup_for(ctx) == []

    async def test_an_ask_waits_for_a_radio_that_is_starting(self):
        s = on_settings(commands={"ask": True})
        eng, clock, sent = make_engine(s)
        eng.lookups, _, _ = lookups()
        eng.llm = Says("With paint.")
        ready = clock() + 20
        eng.radio_trouble = lambda: None if clock() >= ready else "Radio is initializing"
        assert (await eng.process(chan("ask how are blue boats made?"))).decision == policy.REPLIED
        assert len(sent) == 1

    async def test_switched_off_while_an_ask_waits_for_the_radio(self):
        s = on_settings(commands={"ask": True})
        eng, clock, _ = make_engine(s)
        eng.radio_trouble = lambda: "Radio is initializing"
        start, sleep = clock(), eng.sleep

        async def then_off(seconds):
            await sleep(seconds)
            switch_off(eng)

        eng.sleep = then_off
        outcome = await eng.process(chan("ask how are blue boats made?"))
        assert outcome.decision == policy.DISABLED and clock() - start < 3
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 0

    @pytest.mark.parametrize("lost", [True, False])
    async def test_the_limits_hold_when_the_radio_is_lost_while_an_answer_is_made(self, lost):
        """The AI service was asked each time, so nobody can ask it over and over."""
        s = on_settings(commands={"ask": True, "weather": True})
        eng, _, _ = make_engine(s)
        eng.lookups, _, _ = lookups()
        asked = []

        class Answers:
            async def ask(self, q, **_kw):
                asked.append(q)
                return LlmResult(ok=True, text="With paint.", tokens_in=7, tokens_out=3)

        eng.llm = Answers()

        async def refuses(_ctx, _text):  # a region it does not take, say
            raise NotSent("Failed to apply regional override")

        eng.send = eng._core_send if lost else refuses  # finds no radio
        ctx = chan("ask how are blue boats made?")
        first = await eng.process(ctx)
        assert first.decision == policy.ERROR
        for _ in range(3):
            assert (await eng.process(ctx)).decision not in (policy.REPLIED, policy.ERROR)
        assert len(asked) == 1
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 1
        assert await store.llm_calls_on(eng.day(s), f"user:{ctx.user_id}") == 1
        assert eng._last_tx is None and eng._followup_for(ctx) == []

    @pytest.mark.parametrize("told", [False, True])
    async def test_a_failed_send_starts_the_reply_gap_once_the_radio_was_told_to_transmit(
        self, monkeypatch, told
    ):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from app.repository import ChannelRepository
        from app.services import message_send
        from app.services.radio_runtime import radio_runtime

        s = on_settings(commands={"ask": True})
        eng, _, _ = make_engine(s)
        eng.lookups, _, _ = lookups()
        eng.llm = Says("With paint.")
        eng.send = eng._core_send
        on_air = []

        async def send_chan_msg(*args):
            on_air.append(args)
            raise ConnectionError("lost")

        @asynccontextmanager
        async def radio_operation(_name, **_kw):
            if not told:
                raise ConnectionError("lost while it waited")
            yield SimpleNamespace(commands=SimpleNamespace(send_chan_msg=send_chan_msg))

        async def send(*, radio_manager, text, **_kw):
            async with radio_manager.radio_operation("send") as mc:
                await mc.commands.send_chan_msg(0, text)

        async def get_channel(_key):
            return SimpleNamespace(name="#test")

        monkeypatch.setattr(radio_runtime, "require_connected", lambda: None)
        monkeypatch.setattr(radio_runtime, "radio_operation", radio_operation)
        monkeypatch.setattr(ChannelRepository, "get_by_key", staticmethod(get_channel))
        monkeypatch.setattr(message_send, "send_channel_message_to_channel", send)
        await eng.process(chan("ask how are blue boats made?"))
        assert len(on_air) == told
        assert (eng._last_tx is not None) == told
        # The AI service gave an answer either way: it stays counted.
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 1
        assert eng.rate.last_global is not None

    async def test_answered_requests_are_billed_when_a_later_one_is_cancelled(self, tmp_path):
        s = on_settings(commands={"ask": True})
        s.llm.price_in_per_m, s.llm.price_out_per_m = 1.0, 2.0
        eng, _, _ = make_engine(s)
        eng.lookups, _, _ = lookups()
        second = asyncio.Event()
        rounds = []

        async def provider(request):
            rounds.append(request)
            if len(rounds) == 1:
                return _answer(calls=[_call(1, "scores", {"sport_or_league": "nfl"})])
            second.set()
            await asyncio.sleep(3600)

        eng.llm = LlmClient(transport=httpx.MockTransport(provider))
        with patch("app.othex.bot.engine.key_file_path", lambda: _key(tmp_path)):
            task = asyncio.create_task(eng.process(chan("ask how are blue boats made?")))
            await asyncio.wait_for(second.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        today = (await store.daily_totals())[0]
        assert (today["tokens_in"], today["tokens_out"]) == (10, 5) and today["cost"] == 0.00002
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 0

    async def test_a_second_switch_off_does_not_cut_the_giving_back_short(self):
        s = on_settings(commands={"ask": True})
        eng, _, _ = make_engine(s)
        eng.lookups, _, _ = lookups()
        eng.llm = Says("With paint.")
        waiting, giving_back, go_on = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def send(_ctx, _text):
            waiting.set()
            await asyncio.sleep(0.02)
            raise SendBlocked(policy.DISABLED, "turned off before sending")

        reserve = eng._reserve_llm

        async def slow_reserve(day, ctx, *, test, n=1):
            if n < 0:
                giving_back.set()
                await go_on.wait()
            await reserve(day, ctx, test=test, n=n)

        eng.send, eng._reserve_llm = send, slow_reserve
        ctx = chan("ask how are blue boats made?")
        task = asyncio.create_task(eng.process(ctx))
        await asyncio.wait_for(waiting.wait(), 5)
        task.cancel()
        await asyncio.wait_for(giving_back.wait(), 5)
        task.cancel()
        await asyncio.sleep(0.01)
        go_on.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 0
        assert await store.llm_calls_on(eng.day(s), f"user:{ctx.user_id}") == 0

    async def test_switched_off_while_the_first_part_waits_for_the_radio(self):
        """The send is refused then, so nothing of the answer stays taken."""
        s = on_settings(commands={"ask": True})
        eng, _, _ = make_engine(s)
        eng.lookups, _, _ = lookups()
        eng.llm = Says("With paint.")
        waiting, radio_free = asyncio.Event(), asyncio.Event()

        async def refused_later(_ctx, _text):
            waiting.set()
            await radio_free.wait()
            raise SendBlocked(policy.DISABLED, "turned off before sending")

        eng.send = refused_later
        ctx = chan("ask how are blue boats made?")
        task = asyncio.create_task(eng.process(ctx))
        await asyncio.wait_for(waiting.wait(), 5)
        task.cancel()
        await asyncio.sleep(0.01)
        radio_free.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        day = eng.day(s)
        assert await store.llm_calls_on(day, store.GLOBAL) == 0
        assert await store.llm_calls_on(day, f"user:{ctx.user_id}") == 0
        assert eng._followup_for(ctx) == []
        assert eng.rate.last_global is None  # the rate slot is free again too
        assert eng.log[-1]["reason"] == "bot switched off before sending"

    async def test_an_answer_that_went_out_counts_and_is_remembered(self):
        """Also when the reply is cancelled while its first part is on its way."""
        s = on_settings(commands={"ask": True})
        eng, _, _ = make_engine(s)
        eng.lookups, _, _ = lookups()
        eng.llm = Says("With paint.")
        on_air, done = asyncio.Event(), asyncio.Event()

        async def slow_send(_ctx, _text):
            on_air.set()
            await done.wait()

        eng.send = slow_send
        ctx = chan("ask how are blue boats made?")
        task = asyncio.create_task(eng.process(ctx))
        await asyncio.wait_for(on_air.wait(), 5)
        assert eng._followup_for(ctx) == []  # not yet
        for _ in range(2):  # switched off, and saved once more
            task.cancel()
            await asyncio.sleep(0.01)
        done.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 1
        assert eng.log[-1]["reason"] == "bot switched off while sending"
        assert eng._followup_for(ctx) == [("how are blue boats made?", "With paint.")]


class Says:
    def __init__(self, text: str) -> None:
        self.text = text

    async def ask(self, q, **kw):
        return LlmResult(ok=True, text=self.text, tokens_in=7, tokens_out=3)
