"""1.1.1 finishing fixes: radio names the channel decoder splits, clock and
sports follow-up routing, one-sided records, key-named contacts, mesh asks
kept local, every kind of named site, the last tool round, refunds, the send
queue bound, gaps from completion, a lookup answer cancelled mid-send, the
restart hook and the test network barrier.

Fake radio, fake mesh, fake HTTP and DNS, fake LLM: nothing is transmitted
and nothing reaches the network (see conftest.py).
"""

from __future__ import annotations

import asyncio
import json
import socket

import httpx
import pytest

from app.othex.bot import lookup, policy, store
from app.othex.bot.commands import is_marked_reply
from app.othex.bot.engine import name_round_trips
from app.othex.bot.llm import INCOMPLETE_ANSWER, UNFINISHED_THINKING, LlmClient, LlmResult
from app.othex.bot.lookup import (
    is_clock_question,
    node_name,
    parse_scoreboard,
    question_hosts,
    route,
)
from app.othex.bot.meshinfo import Heard
from app.radio_sync import _split_channel_sender_and_text
from tests.othex.test_bot import ADA, CHAN, OTHER_CHAN, chan, dm, on_settings
from tests.othex.test_bot_lookup import ESPN_NFL, _answer, _call, _key, lookups
from tests.othex.test_bot_loops import NO_GAPS, TalkativeLlm, engine
from tests.othex.test_bot_review import StubLookups, _a_replies, _with_records


@pytest.fixture
async def bot_db(test_db):
    store.db = test_db
    store._ready_for = None
    try:
        yield test_db
    finally:
        store.db = None
        store._ready_for = None


def _heard(packet: str) -> tuple[str | None, str]:
    """What another radio's decoder makes of a channel packet."""
    return _split_channel_sender_and_text(packet)


# Radio names the channel decoder splits wrongly: at their own ": ", or not
# at all (brackets).
ODD_NAMES = ["Alpha: Ask", "Beta: Help", "Ping [A]", "Ping [B]", "x: ping"]


class TestOddRadioNames:
    @pytest.mark.parametrize("name", ["Acme Base", "Cy Ödön 🛰", "acme-bot", "K4: X"[:2]])
    def test_plain_names_round_trip(self, name):
        assert name_round_trips(name)

    @pytest.mark.parametrize("name", ODD_NAMES)
    def test_odd_names_do_not(self, name):
        assert not name_round_trips(name)

    def test_unknown_name_is_fine(self):
        assert name_round_trips(None) and name_round_trips("")

    @pytest.mark.parametrize("name", ODD_NAMES)
    async def test_no_channel_reply_under_an_odd_name(self, bot_db, name):
        eng, sent = engine()
        eng.radio_name = lambda: name
        out = await eng.process(chan("ping"))
        assert out.decision == policy.DISABLED and "radio name" in out.reason
        assert sent == []

    async def test_dms_still_answer(self, bot_db):
        eng, sent = engine(dm_open=True)
        eng.radio_name = lambda: "Alpha: Ask"
        out = await eng.process(dm("ping", key=ADA))
        assert out.decision == policy.REPLIED and sent

    @pytest.mark.parametrize(
        "a_name,b_name", [("Alpha: Ask", "Beta: Ask"), ("Ping [A]", "Ping [B]")]
    )
    async def test_two_odd_bots_never_loop(self, bot_db, a_name, b_name):
        # Even if a radio with an odd name did send (an older build), what the
        # other side decodes still carries the mark and schedules nothing.
        sent = await _a_replies()
        b, b_sent = engine(label="Othex Ask", dm_open=True)
        b.radio_name = lambda: b_name
        scheduled = []
        b._handle_safe = lambda data, secondary=None: scheduled.append(data)  # type: ignore[method-assign]
        for restarted in (False, True):
            if restarted:
                b.settings = None
            for ctx, part in sent:
                if ctx.is_dm:
                    continue
                sender, text = _heard(f"{a_name}: {part}")
                assert is_marked_reply(text), (sender, text)
                for channel in (CHAN, OTHER_CHAN):
                    b.on_message(
                        {
                            "type": "CHAN",
                            "conversation_key": channel,
                            "text": text if sender else f"{a_name}: {part}",
                            "sender_name": sender,
                        }
                    )
        assert scheduled == [] and b._tasks == set() and b_sent == []

    @pytest.mark.parametrize(
        "text",
        [
            "Ask: bot: ask what is meshcore",
            "Ask: @[Ada] bot: help",
            "Ping [A]: (2/3) ask what",
            "Help: @[Cy] @[Ada] bot: ping",
        ],
    )
    def test_a_mark_behind_part_of_a_name_counts(self, text):
        assert is_marked_reply(text)

    @pytest.mark.parametrize(
        "text",
        ["ask: what is a bot: a program?", "Ada: ask what time is it", "help ask"],
    )
    def test_people_are_not_marked(self, text):
        # "bot:" only counts right after a name split or a mention.
        assert not is_marked_reply(text) or text.startswith("bot")


class TestClockRoutes:
    @pytest.mark.parametrize(
        "q",
        [
            "what is the current local time?",
            "what is today's date and time?",
            "what's the exact time",
            "what is the date and time",
        ],
    )
    def test_clock_forms(self, q):
        assert is_clock_question(q)

    @pytest.mark.parametrize("q", ["what time is the dolphins game", "time in Tokyo"])
    def test_not_clock(self, q):
        assert not is_clock_question(q)

    async def test_no_tools_for_the_local_time(self, bot_db):
        eng, sent = engine()
        eng.lookups, api, web = lookups()
        eng.llm = llm = TalkativeLlm("It is 12:00.")
        await eng.process(chan("ask what is the current local time?"))
        assert api.requests == [] and web.requests == []
        assert llm.calls[0][1]["tools"] is None


class TestSportsFollowUps:
    @pytest.mark.parametrize("q", ["Saturn rings", "how far is the moon", "Skyler"])
    def test_a_new_topic_is_not_a_follow_up(self, q):
        assert [r.tool for r in route(q, previous="dolphins score")] == ["web_search"]

    @pytest.mark.parametrize("q", ["and next game?", "who won?", "did they win"])
    def test_a_real_follow_up_reruns_the_scores(self, q):
        first = route(q, previous="dolphins score")[0]
        assert (first.tool, first.args) == ("scores", {"league": "nfl", "team": "dolphins"})


class TestRecords:
    def test_one_sided_record(self):
        board = json.loads(json.dumps(ESPN_NFL))
        event = _with_records(board["events"][1], "3-11", "1-13")
        for c in event["competitions"][0]["competitors"]:
            if c["homeAway"] == "away":
                c["records"] = []
        assert parse_scoreboard(board, "MIA", "nfl") == [
            "NYJ 14 @ MIA 20, 4:50 - 4th (record MIA 1-13)"
        ]


class TestKeyNames:
    def test_a_name_set_to_a_key_is_cut(self):
        key = "ab" * 32
        h = Heard(key, key, 2, 0, 2, None, None)
        assert node_name(h) == key[:12]
        h = Heard(f"Node {key} West", key, 2, 0, 2, None, None)
        assert key not in node_name(h) and key[:12] in node_name(h)

    async def test_mesh_lines_never_carry_a_full_key(self):
        key = "cd" * 32

        class KeyMesh:
            nodes = [Heard(key, key, 2, 1000, 2, None, None)]

            async def find_any(self, names, starts, limit=5, marks=""):
                return self.nodes

            async def counts_since(self, since):
                return {"total": 1, "repeaters": 1, "rooms": 0}

            async def recent_repeaters(self, limit=8):
                return self.nodes

            async def newest(self, limit=5):
                return self.nodes

            async def busiest_repeaters(self, since, limit=5):
                return [(self.nodes[0], 3)]

        lk, _, _ = lookups()
        look = lk.session(mesh=KeyMesh(), now=2000)
        for q in ("busiest repeaters", "newest nodes", f"who is {key[:8]}", "repeaters"):
            text = await look.call("mesh_info", {"query": q})
            assert key not in text, (q, text)
        assert key not in look.best() and key not in look.sources()


class _NoOneMesh:
    async def find_any(self, names, starts, limit=5, marks=""):
        return []

    def __getattr__(self, name):
        raise AssertionError(f"mesh_info must not read {name}")


class TestMeshStaysLocal:
    async def test_the_model_cannot_search_after_a_mesh_ask(self):
        lk, api, web = lookups()
        look = lk.session(mesh=_NoOneMesh())
        await look.presearch("who is KZ4DE-7")
        for name, args in (
            ("web_search", {"query": "KZ4DE-7"}),
            ("news", {"query": "KZ4DE-7"}),
            ("read_page", {"url": "https://acme.example/kz4de"}),
            ("wikipedia", {"query": "KZ4DE-7"}),
        ):
            text = await look.call(name, args)
            assert text.startswith("(not searched"), (name, text)
        assert api.requests == [] and web.requests == []

    async def test_other_asks_still_search(self):
        lk, api, _ = lookups()
        look = lk.session()
        await look.presearch("how far is the moon")
        assert not look.local_only and api.requests


class TestNamedHosts:
    @pytest.mark.parametrize(
        "q,host",
        [
            ("what does http://203.0.113.7/x say", "203.0.113.7"),
            ("what is at 203.0.113.7", "203.0.113.7"),
            ("read https://[2001:db8::1]/page", "2001:db8::1"),
            ("read https://[2001:DB8:0:0::1]/page", "2001:db8::1"),
            ("what does bücher.example say", "xn--bcher-kva.example"),
            ("what does WWW.Acme.Example. say", "acme.example"),
            ("what does ftp://files.acme.example/a say", "files.acme.example"),
        ],
    )
    def test_every_kind_of_site_is_found(self, q, host):
        assert host in question_hosts(q)

    async def test_an_ip_in_the_question_is_never_read(self):
        lk, _, web = lookups(pages={("203.0.113.7", "/x"): httpx.Response(200, text="hi")})
        look = lk.session()
        await look.presearch("what does http://203.0.113.7/x say")
        assert "203.0.113.7" in look.refuse_hosts
        text = await look.call("read_page", {"url": "http://203.0.113.7/x"})
        assert text.startswith("(refused")
        assert all(r.url.host != "203.0.113.7" for r in web.requests)

    async def test_a_site_from_the_previous_ask_is_refused_to_the_model(self, bot_db):
        eng, sent = engine(limits={**NO_GAPS, "llm_user_daily": 100})
        seen = []

        class Asker:
            async def ask(self, q, **kw):
                if kw.get("run_tool"):
                    seen.append(
                        await kw["run_tool"](
                            "read_page", json.dumps({"url": "https://acme.example/x"})
                        )
                    )
                return LlmResult(ok=True, text="Done.", tokens_in=1, tokens_out=1)

        eng.lookups, _, web = lookups()
        eng.llm = Asker()
        await eng.process(chan("ask what does acme.example say about trails"))
        await eng.process(chan("ask and what about the ridge?"))
        assert seen and all(s.startswith("(refused") for s in seen)
        assert all(r.url.host != "acme.example" for r in web.requests)


class TestLastToolRound:
    async def test_tool_calls_at_the_last_round_are_not_an_answer(self, tmp_path):
        async def provider(request):
            return _answer("Let me look that up.", calls=[_call(1, "web_search", {"query": "x"})])

        async def run_tool(name, args):
            return "nothing"

        res = await LlmClient(transport=httpx.MockTransport(provider)).ask(
            "q",
            base_url="https://llm.example/v1",
            model="m",
            key_file=_key(tmp_path),
            tools=lookup.TOOLS,
            run_tool=run_tool,
        )
        assert not res.ok and res.error == INCOMPLETE_ANSWER and res.text != "Let me look that up."

    async def test_a_last_request_without_tools_gets_the_answer(self, tmp_path):
        bodies = []

        async def provider(request):
            body = json.loads(request.content)
            bodies.append(body)
            if "tools" in body:
                return _answer(
                    "Let me look that up.", calls=[_call(1, "web_search", {"query": "x"})]
                )
            return _answer("TSLA closed at $393.33 Friday.")

        async def run_tool(name, args):
            return "TSLA 393.33"

        res = await LlmClient(transport=httpx.MockTransport(provider)).ask(
            "q",
            base_url="https://llm.example/v1",
            model="m",
            key_file=_key(tmp_path),
            tools=lookup.TOOLS,
            run_tool=run_tool,
        )
        assert res.ok and res.text == "TSLA closed at $393.33 Friday."
        last = bodies[-1]
        assert "tools" not in last and "tool_choice" not in last
        assert not any(m["role"] == "tool" or m.get("tool_calls") for m in last["messages"])
        assert "TSLA 393.33" in last["messages"][-1]["content"]

    async def test_tool_markup_in_the_text_gets_one_more_try(self, tmp_path):
        calls = []

        async def provider(request):
            calls.append(json.loads(request.content))
            if len(calls) == 1:
                return _answer('<｜DSML｜function_calls><｜DSML｜invoke name="read_page">')
            return _answer("Packers 28, Dolphins 7.")

        res = await LlmClient(transport=httpx.MockTransport(provider)).ask(
            "q",
            base_url="https://llm.example/v1",
            model="m",
            key_file=_key(tmp_path),
            tools=lookup.TOOLS,
            run_tool=lambda n, a: "x",
        )
        assert res.ok and res.text == "Packers 28, Dolphins 7." and len(calls) == 2

    def test_a_web_snippet_is_never_the_fallback(self):
        look = lookup.Lookups().session()
        look.found = [
            lookup.Found("wikipedia", ok=True, best="Panthers Schwenningen is a club", rank=3),
            lookup.Found("news", ok=True, best="A headline", rank=4),
        ]
        assert look.best() == ""
        look.found.append(lookup.Found("scores", ok=True, best="Panthers 45, Bengals 20", rank=1))
        assert look.best() == "Panthers 45, Bengals 20"

    async def test_the_engine_falls_back_to_the_lookup(self, bot_db):
        eng, sent = engine()
        eng.lookups = StubLookups("Gold (XAU): $3,657.75")

        class Preamble:
            async def ask(self, q, **kw):
                return LlmResult(ok=False, error=INCOMPLETE_ANSWER, tokens_in=5, tokens_out=5)

        eng.llm = Preamble()
        # (A bare "ask gold price" is answered directly since 1.1.2.)
        await eng.process(chan("ask is gold up this week"))
        assert sent[-1][1] == "@[Ada] bot: Gold (XAU): $3,657.75"


class TestRefunds:
    @pytest.mark.parametrize("error", [UNFINISHED_THINKING, INCOMPLETE_ANSWER, "timeout"])
    async def test_a_billed_failure_with_nothing_sent_is_given_back(self, bot_db, error):
        eng, sent = engine(limits={**NO_GAPS, "llm_global_daily": 1})
        eng.lookups = StubLookups("")

        class Billed:
            async def ask(self, q, **kw):
                return LlmResult(ok=False, error=error, tokens_in=100, tokens_out=900)

        eng.llm = Billed()
        await eng.process(chan("ask anything"))
        assert "busy" in sent[-1][1]
        assert await store.llm_calls_on(eng.day(eng.settings), store.GLOBAL) == 0


class TestSendQueueBound:
    def test_replies_waiting_to_send_count_toward_the_queue(self):
        s = on_settings(limits={**NO_GAPS, "global_seconds": 10, "cooldown_queue_seconds": 30})
        rate = policy.RateState()
        rate.commit(s, chan("ping", sender="Ada"), 0.0)
        assert rate.check(s, chan("ping", sender="Cy"), 1.0, admin=False).decision == (
            policy.QUEUED
        )
        rate.send_waiting = policy.MAX_QUEUED
        v = rate.check(s, chan("ping", sender="Cy"), 1.0, admin=False)
        assert v.decision == policy.RATE_LIMITED

    async def test_the_counter_settles(self, bot_db):
        eng, sent = engine(limits={**NO_GAPS, "global_seconds": 5, "cooldown_queue_seconds": 30})
        await asyncio.gather(
            eng.process(chan("ping", sender="Ada")),
            eng.process(chan("ping", sender="Cy")),
        )
        assert eng.rate.send_waiting == 0


class TestGapFromCompletion:
    async def test_the_gap_counts_from_when_the_send_finished(self, bot_db):
        eng, sent = engine()
        clock = eng.clock

        async def slow_send(ctx, text):
            clock.t += 7.0  # the radio took 7 s
            sent.append((ctx, text))

        eng.send = slow_send
        start = clock()
        await eng.process(chan("ping"))
        assert eng._reply_tx_global == start + 7.0
        assert eng._reply_tx_channel[CHAN] == start + 7.0


class TestFallbackCancelledMidSend:
    async def test_a_lookup_answer_cancelled_after_its_first_part_stays_counted(self, bot_db):
        eng, sent = engine(limits={**NO_GAPS, "llm_global_daily": 1})
        eng.lookups = StubLookups("NYJ 14 @ MIA 20, 4:50 - 4th")

        class Fails:
            async def ask(self, q, **kw):
                return LlmResult(ok=False, error="timeout")

        eng.llm = Fails()
        started = asyncio.Event()
        release = asyncio.Event()

        async def hang_send(ctx, text):
            started.set()
            await release.wait()
            sent.append((ctx, text))

        eng.send = hang_send
        task = asyncio.ensure_future(eng.process(chan("ask dolphins score")))
        await started.wait()
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)
        assert await store.llm_calls_on(eng.day(eng.settings), store.GLOBAL) == 1


class TestRestartMention:
    async def test_a_mention_of_our_label_waits_for_the_settings(self, bot_db):
        eng, sent = engine(label="Acme Helper")
        eng.radio_name = lambda: "Zed Base"
        eng.llm = TalkativeLlm("A LoRa mesh.")
        await store.save_settings(eng.settings)
        eng.settings = None
        eng.on_message(
            {
                "type": "CHAN",
                "conversation_key": CHAN,
                "text": "@[Acme Helper] ask: what is meshcore",
                "sender_name": "Ada",
            }
        )
        assert len(eng._tasks) == 1
        await asyncio.gather(*list(eng._tasks))
        assert [t for _, t in sent] == ["@[Ada] bot: A LoRa mesh."]


class TestBarrier:
    @pytest.mark.parametrize("fn", ["gethostbyname", "gethostbyname_ex", "gethostbyaddr"])
    def test_name_lookups_are_off(self, fn):
        with pytest.raises(socket.gaierror):
            getattr(socket, fn)("acme.example")

    def test_getnameinfo_is_off(self):
        with pytest.raises(socket.gaierror):
            socket.getnameinfo(("203.0.113.7", 53), 0)

    def test_udp_sendto_is_off(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # The barrier's class as pytest loaded the conftest (not this import).
            with pytest.raises(OSError, match="network is off in tests"):
                s.sendto(b"x", ("203.0.113.7", 53))
        finally:
            s.close()

    def test_loopback_still_works(self):
        assert socket.gethostbyname("localhost")


class TestGeneralWho:
    @pytest.mark.parametrize(
        "q",
        ["who is the current governor of Florida", "who is Buckaroo Banzai", "who's Ada Lovelace?"],
    )
    async def test_no_such_node_and_not_a_radio_name_goes_to_the_web(self, q):
        lk, api, _ = lookups()
        look = lk.session(mesh=_NoOneMesh())
        await look.presearch(q)
        assert look.used[:2] == ["mesh_info", "web_search"]
        assert not look.local_only and api.requests

    @pytest.mark.parametrize(
        "q",
        ["who is KZ4DE-7", "who is Ridge Base 2", "who is ACME", "who is 🛰 Sat", "who is acme bot"],
    )
    async def test_radio_shaped_names_stay_local(self, q):
        lk, api, web = lookups()
        look = lk.session(mesh=_NoOneMesh())
        await look.presearch(q)
        assert look.used == ["mesh_info"] and look.local_only
        assert api.requests == [] and web.requests == []

    async def test_a_node_that_is_heard_stays_local(self):
        key = "ab" * 32

        class OneMesh:
            async def find_any(self, names, starts, limit=5, marks=""):
                return [Heard("Buckaroo Banzai", key, 1, 1000, 0, None, None)]

        lk, api, _ = lookups()
        look = lk.session(mesh=OneMesh(), now=2000)
        await look.presearch("who is Buckaroo Banzai")
        assert look.used == ["mesh_info"] and look.local_only and api.requests == []


ZIP_ORLANDO = {
    "place name": "Orlando",
    "longitude": "-81.3727",
    "latitude": "28.5399",
    "state": "Florida",
    "state abbreviation": "FL",
}


class TestWeatherPlaces:
    @staticmethod
    def _client(results, seen):
        from app.othex.bot.weather import WeatherClient

        def handler(request: httpx.Request) -> httpx.Response:
            if "geocoding" in request.url.host:
                seen.append(dict(request.url.params))
                return httpx.Response(200, json={"results": results})
            return httpx.Response(
                200,
                json={
                    "current": {
                        "temperature_2m": 70.2,
                        "relative_humidity_2m": 70,
                        "weather_code": 3,
                        "wind_speed_10m": 6.0,
                    },
                    "daily": {"temperature_2m_max": [75.0], "temperature_2m_min": [64.0]},
                },
            )

        return WeatherClient(transport=httpx.MockTransport(handler))

    @pytest.mark.parametrize("place", ["33602", "33602-1234"])
    async def test_a_zip_code_is_looked_up_in_the_us(self, place):
        seen = []
        wx = self._client(
            [
                {
                    "name": "Tampa",
                    "admin1": "Florida",
                    "country_code": "US",
                    "latitude": 27.9,
                    "longitude": -82.5,
                }
            ],
            seen,
        )
        text = await wx.lookup(place)
        assert seen[0]["countryCode"] == "US" and seen[0]["name"] == "33602"
        assert text.startswith("Tampa, Florida")

    @pytest.mark.parametrize(
        ("status", "body", "starts"),
        [
            (200, {"places": [ZIP_ORLANDO]}, "Orlando, Florida: 70F"),
            (404, {}, "weather: no place called 32801"),
            (200, {"places": [ZIP_ORLANDO | {"latitude": "x"}]}, "weather: no place called"),
            (200, ["odd"], "weather: no place called"),
            (503, {}, "weather: not available right now"),
        ],
    )
    async def test_a_zip_code_the_geocoder_lacks(self, status, body, starts, caplog):
        from app.othex.bot.weather import WeatherClient

        asked = []

        def handler(request: httpx.Request) -> httpx.Response:
            asked.append(request.url)
            if "geocoding" in request.url.host:
                return httpx.Response(200, json={"generationtime_ms": 0.1})
            if request.url.host == "api.zippopotam.us":
                assert request.url.path == "/us/32801"
                return httpx.Response(status, json=body)
            return httpx.Response(200, json={"current": {"temperature_2m": 70.2}})

        wx = WeatherClient(transport=httpx.MockTransport(handler))
        with caplog.at_level("INFO"):
            assert (await wx.lookup("32801")).startswith(starts)
        assert "https://api.zippopotam.us " in caplog.text and "32801" not in caplog.text
        if len(asked) == 3:
            assert asked[2].params["latitude"] == "28.5399"

    async def test_a_florida_place_wins(self):
        seen = []
        wx = self._client(
            [
                {
                    "name": "Naples",
                    "admin1": "Campania",
                    "country_code": "IT",
                    "latitude": 40.8,
                    "longitude": 14.2,
                },
                {
                    "name": "Naples",
                    "admin1": "Florida",
                    "country_code": "US",
                    "latitude": 26.1,
                    "longitude": -81.8,
                },
            ],
            seen,
        )
        assert (await wx.lookup("Naples")).startswith("Naples, Florida")
        assert "countryCode" not in seen[0]

    async def test_elsewhere_the_first_match(self):
        seen = []
        wx = self._client(
            [
                {
                    "name": "Paris",
                    "admin1": "Île-de-France",
                    "country_code": "FR",
                    "latitude": 48.9,
                    "longitude": 2.3,
                },
                {
                    "name": "Paris",
                    "admin1": "Texas",
                    "country_code": "US",
                    "latitude": 33.7,
                    "longitude": -95.6,
                },
            ],
            seen,
        )
        assert (await wx.lookup("Paris")).startswith("Paris, Île-de-France")


class TestToolMarkup:
    @pytest.mark.parametrize(
        "content",
        [
            '<｜DSML｜ calls> <｜DSML｜ invoke name="read_page"> <｜DSML｜ parameter name="url"',
            '<|DSML|function_calls><|DSML|invoke name="scores">',
            '<tool_call>{"name": "scores"}</tool_call>',
            '<think>x</think><invoke name="web_search">',
        ],
    )
    def test_markup_is_never_an_answer(self, content):
        from app.othex.bot.llm import _parse

        res = _parse(
            {
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5},
            }
        )
        assert not res.ok and res.error == INCOMPLETE_ANSWER

    def test_plain_text_with_angle_brackets_is_fine(self):
        from app.othex.bot.llm import _parse

        res = _parse(
            {
                "choices": [{"message": {"content": "Use 3 < 5 and <b> tags sparingly."}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5},
            }
        )
        assert res.ok
