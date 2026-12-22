"""1.1.1 review fixes: loop marks, mentions, restart labels, the fetch rules,
fair channel gaps, quota on a lookup answer, one ask deadline, one-packet
busy and usage replies, thinking, follow-ups, scores and clock questions.

Fake radio, fake mesh, fake HTTP and DNS, fake LLM: nothing is transmitted
and nothing reaches the network (see conftest.py).
"""

from __future__ import annotations

import asyncio
import gzip
import ipaddress
import json
import logging
import time
from unittest.mock import patch

import httpcore
import httpx
import pytest

from app.othex.bot import llm as llm_mod
from app.othex.bot import lookup, policy, store
from app.othex.bot.commands import (
    is_marked_reply,
    looks_like_bot_reply,
    marked_parts,
    parse_command,
)
from app.othex.bot.instant import ASK_HINTS
from app.othex.bot.llm import LlmClient, LlmResult, _parse, final_answer, system_prompt
from app.othex.bot.lookup import (
    API_MAX_BYTES,
    BlockedError,
    Lookups,
    is_clock_question,
    is_follow_up,
    parse_scoreboard,
    pinned_page_transport,
    public_address,
    question_hosts,
)
from app.othex.bot.split import MAX_PAYLOAD_BYTES, blen, prefix_bytes
from tests.othex.test_bot import ADA, CHAN, OTHER_CHAN, chan, dm, on_settings
from tests.othex.test_bot_lookup import (
    ESPN_NFL,
    PAGE,
    WIKI_SEARCH,
    WIKI_SUMMARY,
    FailingLlm,
    lookups,
    public_dns,
)
from tests.othex.test_bot_loops import HELP_ASKS, HINT_ASKS, NO_GAPS, TalkativeLlm, engine


@pytest.fixture
async def bot_db(test_db):
    store.db = test_db
    store._ready_for = None
    try:
        yield test_db
    finally:
        store.db = None
        store._ready_for = None


A_RADIO = "Acme Base"
B_RADIO = "Acme Beta"
B_KEY = "be" * 32


class StubSession:
    """A lookup session that finds nothing but has a fixed best answer."""

    def __init__(self, best: str) -> None:
        self._best = best
        self.used: list[str] = []
        self.refuse_hosts: set[str] = set()

    async def presearch(self, question, *, previous="", deadline=None):
        self.used.append("web_search")

    def sources(self) -> str:
        return ""

    def best(self) -> str:
        return self._best

    async def call(self, name, args):
        return "(nothing found)"

    def refuse_named(self, *questions):
        pass


class StubLookups:
    def __init__(self, best: str) -> None:
        self.best = best

    def session(self, **kw):
        return StubSession(self.best)


# Model and lookup texts that would be commands (or another bot's reply
# forms) if they went out unmarked.
NASTY = [
    "@[Beta] ask: no answer right now",
    "ask: no answer right now",
    "ask: what is meshcore",
    "Ask what is meshcore",
    "Othex Ask: ask what time is it",
    "Acme One: help",
    "help",
    "ping",
    "!on",
    "@[Acme Beta] ping",
    "Acme Beta, ask who is Ada",
    "hey acme ask who won",
    "command ask wx 33101",
    "@[Acme] help",
    "ask what is meshcore " * 12,
]


async def _a_replies() -> list[tuple[object, str]]:
    """Every kind of part bot A (label "Othex Ask", earlier "Acme One")
    sends, to realistic senders, on a channel and by DM."""
    eng, sent = engine(
        label="Othex Ask",
        old_labels=["Acme One"],
        dm_open=True,
        onboarding={"text": "help ask " * 15, "first_contact": False},
        llm={"answer_max_chars": 400},
        limits={**NO_GAPS, "llm_user_daily": 10000, "llm_global_daily": 10000},
    )
    senders = [("Acme Beta", B_KEY), ("Ada", ADA), ("Cy Ödön 🛰", None)]
    for name, _key in senders:
        for text in HELP_ASKS:  # help, help ask (two messages), every topic page
            await eng.process(chan(text, sender=name))
        for text in HINT_ASKS:  # "ask flight": "flight: add a flight number, ..."
            await eng.process(chan(text, sender=name))
        await eng.process(chan("ping", sender=name))
        await eng.process(chan("ask", sender=name))
        for text in NASTY:
            eng.llm = TalkativeLlm(text)
            await eng.process(chan("ask what is meshcore", sender=name))
            eng.lookups = StubLookups(text)  # the lookup answer stands in
            eng.llm = FailingLlm()
            await eng.process(chan("ask what is meshcore", sender=name))
        eng.lookups = StubLookups("")
        await eng.process(chan("ask anything", sender=name))  # busy
    eng.llm = TalkativeLlm("@[Beta] ask: no answer right now")
    await eng.process(dm("ask what", key=ADA, sender="Ada"))
    for text in HELP_ASKS + HINT_ASKS:
        await eng.process(dm(text, key=ADA, sender="Ada"))
    assert len(sent) > 100
    texts = [t for _, t in sent]
    # both "help ask" messages and every topic page are in what B hears
    assert any("| extras: tide sun uv" in t for t in texts)
    assert any(t.endswith("| help wx, look, radio, money, misc") for t in texts)
    for page in (
        "ask tide, sun",
        "ask launch, iss",
        "ask los 30 6",
        "ask crypto",
        "ask time Tokyo",
    ):
        assert any(f"bot: {page}" in t for t in texts), page
    for hint in ASK_HINTS.values():
        assert any(t.endswith(f"bot: {hint}") for t in texts), hint
    return sent


class TestTwoEngineLoop:
    @pytest.mark.parametrize("b_label", ["Othex Ask", "Othex bot", "Acme One", "acme-bot"])
    @pytest.mark.parametrize("restarted", [False, True])
    async def test_no_part_of_a_schedules_a_reply_on_b(self, bot_db, b_label, restarted):
        sent = await _a_replies()
        b, b_sent = engine(label=b_label, old_labels=["Othex Ask", "Acme One"], dm_open=True)
        b.radio_name = lambda: B_RADIO
        if restarted:
            b.settings = None  # right after a restart: nothing loaded yet
        scheduled = []
        b._handle_safe = lambda data, secondary=None: scheduled.append(data)  # type: ignore[method-assign]
        for ctx, part in sent:
            if ctx.is_dm:
                b.on_message({"type": "PRIV", "conversation_key": B_KEY, "text": part})
            else:
                for channel in (CHAN, OTHER_CHAN):
                    b.on_message(
                        {
                            "type": "CHAN",
                            "conversation_key": channel,
                            "text": f"{A_RADIO}: {part}",
                            "sender_name": A_RADIO,
                        }
                    )
            assert is_marked_reply(part), part
        assert scheduled == [] and b._tasks == set() and b_sent == []

    async def test_every_part_starts_with_the_reserved_mark(self, bot_db):
        for ctx, part in await _a_replies():
            rest = part
            if not ctx.is_dm and part.startswith("@["):
                rest = part[part.index("] ") + 2 :]
            assert rest.startswith("bot: ") or rest[:1] == "(", part

    @pytest.mark.parametrize(
        "text",
        [
            "Othex Ask: ask what is meshcore",
            "@[Ada] Othex Ask: ask what is meshcore",
            "@[Ada] @[Cy] Othex Ask: help",
            "Acme One: ping",
            "@[Beta] ask: no answer right now",
            "@[Acme Beta] ask: add a question, e.g. ask what is meshcore",
            "@[Ada] bot: ask what",
            "bot: ping",
            "(2/3) ask what is meshcore",
        ],
    )
    def test_marks_are_checked_before_names_are_stripped(self, text):
        labels = ("Othex Ask", "Acme One", "Othex bot")
        names = (*labels, A_RADIO)
        assert is_marked_reply(text, labels)
        assert looks_like_bot_reply(text, labels, names)
        assert parse_command(text, is_dm=False, labels=labels, names=names) is None
        assert parse_command(text, is_dm=True, labels=labels, names=names) is None

    def test_model_output_is_always_marked(self):
        for text in NASTY:
            parts = marked_parts(text, prefix=12, mention="@[Ada] ")
            assert parts[0].startswith("@[Ada] bot: ")
            for p in parts[1:]:
                assert p[:1] == "("


class TestMentions:
    names = ("Othex bot", A_RADIO)

    @pytest.mark.parametrize(
        "text", ["@[Acme Base] ask what", "@[Acme] ask what", "@[acme base] ask what"]
    )
    def test_our_full_name_or_explicit_short_name(self, text):
        cmd = parse_command(text, labels=("Othex bot",), names=self.names)
        assert cmd is not None and cmd.name == "ask" and cmd.arg == "what"

    @pytest.mark.parametrize(
        "text",
        ["@[Acme Basement] ask what", "@[Acme Base 2] ask what", "@[Acme Beta] ask what"],
    )
    def test_a_longer_name_that_starts_like_ours_is_someone_else(self, text):
        assert parse_command(text, labels=("Othex bot",), names=self.names) is None


class TestRestartLabels:
    async def test_saved_label_is_loaded_before_the_hook_filters(self, bot_db):
        eng, sent = engine(label="Acme Helper")
        eng.radio_name = lambda: "Zed Base"
        eng.llm = TalkativeLlm("A LoRa mesh.")
        await store.save_settings(eng.settings)
        eng.settings = None  # a restart: the hook runs before anything loaded them
        eng.on_message(
            {
                "type": "CHAN",
                "conversation_key": CHAN,
                "text": "Ada: acme helper ask what is meshcore",
                "sender_name": "Ada",
            }
        )
        assert len(eng._tasks) == 1
        await asyncio.gather(*list(eng._tasks))
        assert eng.settings is not None and eng.settings.label == "Acme Helper"
        assert [t for _, t in sent] == ["@[Ada] bot: A LoRa mesh."]

    async def test_after_a_restart_an_old_label_reply_is_still_ignored(self, bot_db):
        eng, sent = engine(label="Acme Helper", old_labels=["Acme Old"])
        await store.save_settings(eng.settings)
        eng.settings = None
        eng.on_message(
            {"type": "CHAN", "conversation_key": CHAN, "text": "Bot2: Acme Old: help ping"}
        )
        await asyncio.gather(*list(eng._tasks))
        assert sent == []


class TestQuestionUrls:
    def test_question_hosts(self):
        assert question_hosts("what does https://www.Acme.example/x say") == {"acme.example"}
        assert question_hosts("is trails.acme-outdoor.example open") == {
            "trails.acme-outdoor.example"
        }
        assert question_hosts("what is 3.14 times 2, e.g. pi") == set()

    async def test_a_site_in_the_question_is_never_read(self):
        lk, api, web = lookups(
            pages={
                ("trails.acme-outdoor.example", "/ridge"): PAGE,
                ("parks.acme.example", "/hikes"): PAGE,
            }
        )
        look = lk.session()
        await look.presearch("what does acme-outdoor.example say about the ridge trail")
        hosts = [r.url.host for r in web.requests]
        assert "trails.acme-outdoor.example" not in hosts  # a subdomain of the named site
        assert "parks.acme.example" in hosts
        text = await look.call("read_page", {"url": "https://trails.acme-outdoor.example/ridge"})
        assert text.startswith("(refused: a site named in the question")

    async def test_not_even_through_a_redirect(self):
        lk, api, web = lookups(
            pages={
                ("trails.acme-outdoor.example", "/ridge"): httpx.Response(
                    302, headers={"location": "https://inside.acme.example/"}
                ),
                ("inside.acme.example", "/"): PAGE,
            }
        )
        look = lk.session()
        await look.presearch("is inside.acme.example right about the ridge trail")
        assert "inside.acme.example" not in [r.url.host for r in web.requests]
        assert "trails.acme-outdoor.example" in [r.url.host for r in web.requests]
        assert not any("12.4 miles. Open dawn" in f.text for f in look.found)


class _RawStream(httpx.AsyncByteStream):
    """A body that is NOT read into memory first (like a real socket)."""

    def __init__(self, data: bytes, chunk: int = 8192) -> None:
        self.data, self.chunk = data, chunk
        self.sent = 0

    async def __aiter__(self):
        for i in range(0, len(self.data), self.chunk):
            self.sent += self.chunk
            yield self.data[i : i + self.chunk]


class TestDecompression:
    async def test_identity_is_asked_for(self):
        lk, api, _ = lookups()
        await lk.get_api("https://api.gold-api.com/price/XAU")
        assert api.requests[0].headers["accept-encoding"] == "identity"

    async def test_a_gzip_bomb_is_cut_at_the_decoded_limit(self):
        bomb = gzip.compress(b"[" + b" " * 30_000_000 + b"]", compresslevel=9)
        assert len(bomb) < API_MAX_BYTES  # small on the wire, huge inflated
        stream = _RawStream(bomb)
        lk, api, _ = lookups(
            {
                ("api.gold-api.com", "/price/XAU"): lambda r: httpx.Response(
                    200, headers={"content-encoding": "gzip"}, stream=stream
                )
            }
        )
        status, text = await lk.get_api("https://api.gold-api.com/price/XAU")
        assert status == 200 and len(text.encode()) <= API_MAX_BYTES

    async def test_a_big_wire_body_is_cut_at_the_wire_limit(self):
        stream = _RawStream(b"x" * (API_MAX_BYTES * 20))
        lk, _, _ = lookups(
            {("api.gold-api.com", "/price/XAU"): lambda r: httpx.Response(200, stream=stream)}
        )
        status, text = await lk.get_api("https://api.gold-api.com/price/XAU")
        assert len(text) == API_MAX_BYTES and stream.sent <= API_MAX_BYTES + 8192

    async def test_small_gzip_still_reads(self):
        body = gzip.compress(json.dumps({"price": 1.5, "name": "Gold"}).encode())
        lk, _, _ = lookups(
            {
                ("api.gold-api.com", "/price/XAU"): lambda r: httpx.Response(
                    200, headers={"content-encoding": "gzip"}, stream=_RawStream(body)
                )
            }
        )
        status, text = await lk.get_api("https://api.gold-api.com/price/XAU")
        assert json.loads(text)["price"] == 1.5

    @pytest.mark.parametrize("encoding", ["br", "zstd", "gzip, br"])
    async def test_other_encodings_are_refused(self, encoding):
        lk, _, _ = lookups(
            {
                ("api.gold-api.com", "/price/XAU"): lambda r: httpx.Response(
                    200, headers={"content-encoding": encoding}, stream=_RawStream(b"xx")
                )
            }
        )
        with pytest.raises(BlockedError):
            await lk.get_api("https://api.gold-api.com/price/XAU")


class _NoOneMesh:
    async def find_any(self, names, starts, limit=5, marks=""):
        return []

    def __getattr__(self, name):
        raise AssertionError(f"mesh_info must not read {name}")


class TestMeshNamesStayLocal:
    async def test_a_mesh_name_miss_never_goes_to_a_web_search(self):
        lk, api, web = lookups()
        look = lk.session(mesh=_NoOneMesh())
        await look.presearch("who is KZ4DE-7")
        assert api.requests == [] and web.requests == []
        assert look.used == ["mesh_info"]

    async def test_search_terms_are_cut_from_the_http_log(self, caplog):
        caplog.set_level(logging.INFO, logger="httpx")
        lk, api, _ = lookups()
        look = lk.session()
        await look.call("web_search", {"query": "zebra kumquat question"})
        assert api.requests and "HTTP Request" in caplog.text
        assert "zebra" not in caplog.text and "kumquat" not in caplog.text


class TestChannelFairness:
    def _s(self, global_seconds=0.0):
        return on_settings(
            limits={
                **NO_GAPS,
                "global_seconds": global_seconds,
                "per_channel_seconds": 15,
                "cooldown_queue_seconds": 30,
            }
        )

    def test_a_queued_reply_on_one_channel_never_delays_another(self):
        s, rate = self._s(), policy.RateState()
        a1, a2 = chan("ping", sender="Ada"), chan("ping", sender="Cy")
        b = chan("ping", sender="Dee", channel=OTHER_CHAN)
        assert rate.check(s, a1, 0.0, admin=False).decision == policy.REPLIED
        rate.commit(s, a1, 0.0)
        v = rate.check(s, a2, 2.0, admin=False)
        assert v.decision == policy.QUEUED and v.wait == pytest.approx(13.0)
        rate.commit(s, a2, 15.0)
        v = rate.check(s, b, 3.0, admin=False)
        assert v.decision == policy.REPLIED and v.wait == 0

    def test_the_global_gap_still_holds_around_every_reserved_reply(self):
        s, rate = self._s(global_seconds=5), policy.RateState()
        a1, a2 = chan("ping", sender="Ada"), chan("ping", sender="Cy")
        b = chan("ping", sender="Dee", channel=OTHER_CHAN)
        rate.commit(s, a1, 0.0)
        rate.commit(s, a2, 15.0)
        v = rate.check(s, b, 3.0, admin=False)
        assert v.decision == policy.QUEUED and v.wait == pytest.approx(
            2.0
        )  # at 5: clear of 0 and 15
        rate.commit(s, b, 5.0)
        assert rate.global_slots == [0.0, 5.0, 15.0]
        rate.release(b, 5.0)
        assert rate.global_slots == [0.0, 15.0] and rate.last_global == 15.0

    @pytest.mark.parametrize("order", [(0, 1), (1, 0)])
    def test_two_replies_given_back_leave_nothing_behind(self, order):
        """In either order: the later one never brings the earlier one back."""
        s, rate = self._s(global_seconds=5), policy.RateState()
        kept, ctx = chan("ping", sender="Cy"), chan("ping", sender="Ada")
        rate.commit(s, kept, 0.0)
        times = (20.0, 40.0)
        for at in times:
            rate.commit(s, ctx, at)
        for i in order:
            rate.release(ctx, times[i])
        assert rate.global_slots == [0.0]
        assert rate.user_slots == {kept.user_id: [0.0]} and rate.channel_slots == {CHAN: [0.0]}
        assert rate.check(s, ctx, 20.0, admin=False).decision == policy.REPLIED

    def test_giving_one_back_keeps_another_at_the_same_moment(self):
        s, rate = self._s(), policy.RateState()
        a, b = chan("ping", sender="Ada"), chan("ping", sender="Cy")
        rate.commit(s, a, 20.0)
        rate.commit(s, b, 20.0)
        rate.release(a, 20.0)
        assert rate.channel_slots == {CHAN: [20.0]} and rate.global_slots == [20.0]

    def test_the_last_reply_counts_again_however_long_ago_it_was(self):
        s, rate = self._s(), policy.RateState()
        ctx = chan("ping", sender="Ada")
        for at in (0.0, 10.0, 5000.0):
            rate.commit(s, ctx, at)
        assert rate.global_slots == [10.0, 5000.0]
        rate.release(ctx, 5000.0)
        assert rate.last_global == 10.0 and rate.user_slots == {ctx.user_id: [10.0]}

    async def test_engine_two_channels(self, bot_db):
        eng, sent = engine(
            limits={**NO_GAPS, "per_channel_seconds": 15, "cooldown_queue_seconds": 30}
        )
        eng.settings.channels[OTHER_CHAN] = eng.settings.channels[CHAN]
        gate = asyncio.Event()

        async def hold(seconds):  # the queued reply waits here until released
            if seconds > 0:
                await asyncio.wait_for(gate.wait(), 5)
                eng.clock.t += seconds

        eng.sleep = hold
        await eng.process(chan("ping", sender="Ada"))
        eng.clock.t += 2
        queued = asyncio.ensure_future(eng.process(chan("ping", sender="Cy")))
        for _ in range(20):
            await asyncio.sleep(0)
        eng.clock.t += 1
        out = await eng.process(chan("ping", sender="Dee", channel=OTHER_CHAN))
        assert out.decision == policy.REPLIED and out.wait == 0
        gate.set()
        assert (await queued).decision == policy.REPLIED
        assert len(sent) == 3


class _LookupAnswerLlm(FailingLlm):
    def __init__(self, on_ask=None):
        super().__init__()
        self.on_ask = on_ask

    async def ask(self, q, **kw):
        if self.on_ask:
            self.on_ask()
        return await super().ask(q, **kw)


class TestQuotaOnALookupAnswer:
    async def _calls(self, eng):
        return await store.llm_calls_on(eng.day(eng.settings), store.GLOBAL)

    async def test_a_sent_lookup_answer_stays_counted(self, bot_db):
        eng, sent = engine(limits={**NO_GAPS, "llm_global_daily": 1})
        eng.lookups = StubLookups("NYJ 14 @ MIA 20, 4:50 - 4th")
        eng.llm = _LookupAnswerLlm()
        out = await eng.process(chan("ask dolphins score"))
        assert out.decision == policy.REPLIED and out.llm["fallback"] == "lookup"
        assert sent[-1][1] == "@[Ada] bot: NYJ 14 @ MIA 20, 4:50 - 4th"
        assert await self._calls(eng) == 1
        out = await eng.process(chan("ask dolphins score", sender="Cy"))
        assert out.decision == policy.RATE_LIMITED and "LLM daily cap" in out.reason

    async def test_an_unsent_lookup_answer_is_given_back(self, bot_db):
        eng, sent = engine(limits={**NO_GAPS, "llm_global_daily": 1})
        eng.lookups = StubLookups("NYJ 14 @ MIA 20, 4:50 - 4th")
        state = {"ro": False}
        eng.read_only = lambda: state["ro"]
        eng.llm = _LookupAnswerLlm(on_ask=lambda: state.update(ro=True))
        out = await eng.process(chan("ask dolphins score"))
        assert out.decision != policy.REPLIED and sent == []
        assert await self._calls(eng) == 0

    async def test_busy_is_given_back(self, bot_db):
        eng, sent = engine(limits={**NO_GAPS, "llm_global_daily": 1})
        eng.lookups = StubLookups("")
        eng.llm = _LookupAnswerLlm()
        await eng.process(chan("ask dolphins score"))
        assert "busy" in sent[-1][1] and await self._calls(eng) == 0


class TestOneDeadline:
    async def test_a_slow_key_file_read_is_inside_the_deadline(self, monkeypatch):
        async def slow_key(path):
            await asyncio.sleep(5)
            return "k"

        monkeypatch.setattr(llm_mod, "read_key_async", slow_key)
        loop = asyncio.get_running_loop()
        start = time.monotonic()
        result = await LlmClient(transport=httpx.MockTransport(lambda r: None)).ask(
            "q",
            base_url="https://llm.example",
            model="m",
            key_file="/x",
            deadline=loop.time() + 0.1,
        )
        assert result.ok is False and result.error == "timeout"
        assert time.monotonic() - start < 1.5

    async def test_the_engine_ask_uses_one_deadline(self, bot_db):
        eng, sent = engine()
        eng.ask_budget = 0.2
        eng.lookups, _, _ = lookups(delay=10)

        class Recorder:
            async def ask(self, q, **kw):
                self.kw = kw
                return LlmResult(ok=False, error="timeout")

        eng.llm = rec = Recorder()
        start = asyncio.get_running_loop().time()
        await eng.process(chan("ask how long is the acme ridge trail"))
        assert rec.kw["deadline"] <= start + 0.2 + 0.05
        assert "budget" not in rec.kw


class TestOnePacket:
    LABEL = "界" * 20  # 60 bytes
    RADIO = "R" * 31
    SENDER = "S" * 31

    def _eng(self):
        eng, sent = engine(label=self.LABEL)
        eng.radio_name = lambda: self.RADIO
        eng.llm = FailingLlm()
        eng.lookups = StubLookups("")
        return eng, sent

    async def test_busy_fits_one_packet(self, bot_db):
        eng, sent = self._eng()
        await eng.process(chan("ask anything", sender=self.SENDER))
        assert len(sent) == 1, sent
        text = sent[0][1]
        assert "busy" in text and not text.startswith("(")
        assert prefix_bytes(self.RADIO, is_channel=True) + blen(text) <= MAX_PAYLOAD_BYTES

    async def test_usage_fits_one_packet(self, bot_db):
        eng, sent = self._eng()
        await eng.process(chan("ask", sender=self.SENDER))
        assert len(sent) == 1, sent
        assert "ask <question>" in sent[0][1]
        assert prefix_bytes(self.RADIO, is_channel=True) + blen(sent[0][1]) <= MAX_PAYLOAD_BYTES

    async def test_the_long_form_when_it_fits(self, bot_db):
        eng, sent = engine(label="acme-bot")
        eng.llm, eng.lookups = FailingLlm(), StubLookups("")
        await eng.process(chan("ask anything"))
        await eng.process(chan("ask"))
        assert [t for _, t in sent] == [
            "@[Ada] bot: busy, ask again in a minute",
            "@[Ada] bot: ask <question>, e.g. ask what is meshcore",
        ]


class TestThinking:
    @pytest.mark.parametrize(
        "content,answer",
        [
            ("Working. <think>hidden</think>42", "42"),
            ("<think>a</think>first<think>b</think> last", "last"),
            ("stray reasoning</think> It is 72F.", "It is 72F."),
            ("plain answer", "plain answer"),
            ("<think>cut off", ""),
            ("<think>a</think> half <think>cut off", ""),
            ("Sure. <thinking>more", ""),
        ],
    )
    def test_only_text_after_the_final_close(self, content, answer):
        assert final_answer(content) == answer

    def test_an_unfinished_think_block_is_a_failure(self):
        data = {
            "choices": [{"message": {"content": "<think>still going"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 9},
        }
        result = _parse(data)
        assert result.ok is False and result.error == "unfinished thinking"
        assert result.tokens_out == 9


class TestWikipediaFallback:
    async def test_an_empty_search_tries_wikipedia(self):
        lk, api, _ = lookups(
            {
                ("lite.duckduckgo.com", "/lite/"): "<html><body><p>No results.</p></body></html>",
                ("en.wikipedia.org", "/w/api.php"): WIKI_SEARCH,
                ("en.wikipedia.org", "/api/rest_v1/page/summary/Acme_Ridge"): WIKI_SUMMARY,
            }
        )
        look = lk.session()
        await look.presearch("acme ridge")
        assert any(h == "en.wikipedia.org" for h in api.hosts())
        assert "Acme Ridge is a fictional ridge" in look.sources()

    async def test_a_useful_search_does_not(self):
        lk, api, _ = lookups()
        look = lk.session()
        await look.presearch("how long is the acme ridge trail")
        assert set(api.hosts()) == {"lite.duckduckgo.com"}


class _RecordingBackend:
    """Stands in for the socket layer: records where a connection would go."""

    def __init__(self) -> None:
        self.connects: list[tuple[str, int]] = []

    async def connect_tcp(self, host, port, **kw):
        self.connects.append((host, port))
        raise httpcore.ConnectError("recorded, not connected")

    async def sleep(self, seconds):
        await asyncio.sleep(seconds)


class TestPinnedConnections:
    async def _get(self, dns):
        inner = _RecordingBackend()
        transport = pinned_page_transport(dns, inner)
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises((httpx.ConnectError, BlockedError)):
                await client.get("https://pages.acme.example/x")
        return inner.connects

    async def test_only_the_checked_literal_address_is_dialed(self):
        connects = await self._get(public_dns({"pages.acme.example": ["93.184.216.34"]}))
        assert connects == [("93.184.216.34", 443)]
        for host, _ in connects:
            ipaddress.ip_address(host)  # a literal, never a name
            assert public_address(host)

    @pytest.mark.parametrize(
        "answer", [["10.0.0.5"], ["93.184.216.34", "fd7a:115c:a1e0::9"], ["127.0.0.1"]]
    )
    async def test_nothing_is_dialed_for_a_private_answer(self, answer):
        assert await self._get(public_dns({"pages.acme.example": answer})) == []


class TestSwitchedOffWhilePagesAreRead:
    """A page's host is looked up twice, for the check and for the connection."""

    @pytest.mark.parametrize("nth", [1, 2])
    async def test_no_lookup_or_connection_after_the_switch(self, nth):
        inner = _RecordingBackend()
        asked, off = [], []

        async def dns(host, port):
            asked.append(host)
            if len(asked) == nth:
                off.append(True)
            return ["93.184.216.34"]

        look = Lookups(resolve=dns).session(stop=lambda: bool(off))
        with patch.object(
            lookup, "pinned_page_transport", lambda r: pinned_page_transport(r, inner)
        ):
            with pytest.raises(BlockedError, match="switched off"):
                await look.lk.get_page("https://pages.acme.example/x")
        assert len(asked) == nth and inner.connects == []

    async def test_a_page_is_read_while_the_bot_is_on(self):
        inner = _RecordingBackend()
        look = Lookups(resolve=public_dns()).session(stop=lambda: False)
        with patch.object(
            lookup, "pinned_page_transport", lambda r: pinned_page_transport(r, inner)
        ):
            with pytest.raises(httpx.ConnectError):
                await look.lk.get_page("https://pages.acme.example/x")
        assert inner.connects == [("93.184.216.34", 443)]


class TestFollowUps:
    @pytest.mark.parametrize(
        "q", ["and tomorrow?", "who won?", "what about Miami", "Skyler", "how old is he"]
    )
    def test_short_follow_ups(self, q):
        assert is_follow_up(q)

    @pytest.mark.parametrize(
        "q",
        [
            "why are the dolphins so bad",
            "who was buckaroo banzai in the movie",
            "how long is the acme ridge trail",
            "what time is it",
        ],
    )
    def test_questions_that_stand_on_their_own(self, q):
        assert not is_follow_up(q)

    async def test_a_new_question_gets_no_history(self, bot_db):
        eng, sent = engine()
        eng.llm = llm = TalkativeLlm("A 1984 film hero.")
        await eng.process(chan("ask who was buckaroo banzai"))
        await eng.process(chan("ask why are the dolphins so bad"))
        assert "history" not in llm.calls[1][1]
        await eng.process(chan("ask and tomorrow?"))
        assert llm.calls[2][1]["history"] == [("why are the dolphins so bad", "A 1984 film hero.")]

    def test_the_prompt_says_a_new_question_stands_alone(self):
        assert "a question that stands on its own ignores the previous one" in system_prompt()


def _with_records(event, away_rec, home_rec):
    comp = event["competitions"][0]
    for c in comp["competitors"]:
        rec = home_rec if c["homeAway"] == "home" else away_rec
        c["records"] = [{"name": "overall", "type": "total", "summary": rec}]
    return event


class TestScoresTrusted:
    def test_records_ride_along(self):
        board = json.loads(json.dumps(ESPN_NFL))
        _with_records(board["events"][1], "3-11", "1-13")
        assert parse_scoreboard(board, "MIA", "nfl") == [
            "NYJ 14 @ MIA 20, 4:50 - 4th (records NYJ 3-11, MIA 1-13)"
        ]

    async def test_sources_and_prompt_trust_the_scores_tool(self):
        lk, _, _ = lookups()
        look = lk.session()
        await look.presearch("dolphins score")
        assert "trust it over web pages" in look.sources()
        assert "current-season facts only" in look.sources()
        assert "current-season facts only" in system_prompt()

    async def test_no_trust_line_without_games(self):
        lk, _, _ = lookups()
        look = lk.session()
        await look.presearch("how long is the acme ridge trail")
        assert "trust it over web pages" not in look.sources()


class TestClockQuestions:
    @pytest.mark.parametrize(
        "q",
        [
            "what time is it",
            "What's the date?",
            "what day is it",
            "whats the date today",
            "what is the time",
            "time?",
            "what year is it",
        ],
    )
    def test_pure_clock_questions(self, q):
        assert is_clock_question(q)

    @pytest.mark.parametrize(
        "q",
        ["what time is the dolphins game", "what day is the parade", "time in Tokyo"],
    )
    def test_not_pure_clock_questions(self, q):
        assert not is_clock_question(q)

    async def test_the_time_is_answered_here_without_the_model(self, bot_db):
        # 1.1.2: the clock is a direct answer, no lookup and no LLM call
        eng, sent = engine()
        eng.lookups, api, web = lookups()
        eng.llm = llm = TalkativeLlm("It is 12:00.")
        await eng.process(chan("ask what time is it"))
        assert api.requests == [] and web.requests == [] and llm.calls == []
        now = policy.local_now(eng.settings, eng.wall())
        assert sent[-1][1].startswith("@[Ada] bot: ") and f"{now:%b} {now.day}" in sent[-1][1]
