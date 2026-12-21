"""Live lookups for "ask" (web search, news, scores, prices, Wikipedia, mesh
facts, reading result pages), the tool loop and the thinking answer.

Everything runs on fake HTTP and fake DNS: no network, no real LLM, no radio.
"""

from __future__ import annotations

import asyncio
import json
import re
import time

import httpx
import pytest

from app.othex.bot import lookup, policy
from app.othex.bot.llm import LlmClient, LlmResult, _parse, final_answer, system_prompt
from app.othex.bot.lookup import (
    BlockedError,
    Lookups,
    PublicOnlyBackend,
    parse_ddg_lite,
    parse_news_rss,
    parse_scoreboard,
    pinned_page_transport,
    public_address,
    route,
)
from app.othex.bot.meshinfo import Heard
from tests.othex.test_bot import chan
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
