"""Tests for the Othex bot (app/othex/bot). No network, no radio."""

from __future__ import annotations

import json
import sys
from datetime import datetime

import httpx
import pytest

from app.othex.bot import policy, store
from app.othex.bot.config import KEY_FILE_ENV, BotSettings, ChannelRule
from app.othex.bot.engine import BotEngine
from app.othex.bot.llm import LlmClient, key_file_status, read_key
from app.othex.bot.policy import Context
from app.othex.bot.split import blen, prefix_bytes, split_reply
from app.othex.bot.weather import UNAVAILABLE, WeatherClient

CHAN = "0123456789ABCDEF0123456789ABCDEF"
OTHER_CHAN = "FEDCBA9876543210FEDCBA9876543210"
ADA = "ad" * 32
BOB = "b0" * 32
EVE = "ee" * 32


# --------------------------------------------------------------- fixtures
@pytest.fixture
async def bot_db(test_db):
    store.db = test_db
    store._ready_for = None
    try:
        yield test_db
    finally:
        store.db = None
        store._ready_for = None


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(round(seconds, 3))
        self.t += seconds


def make_engine(settings: BotSettings, *, read_only=False, env=None, name="Base"):
    eng = BotEngine()
    clock = Clock()
    sent: list[tuple[Context, str]] = []

    async def fake_send(ctx, text):
        sent.append((ctx, text))

    eng.settings = settings
    eng.send = fake_send
    eng.read_only = lambda: read_only
    eng.bots_disabled = lambda: env
    eng.radio_name = lambda: name
    eng.radio_trouble = lambda: None
    eng.clock = clock
    eng.sleep = clock.sleep
    eng.wall = lambda: datetime(2026, 12, 20, 12, 0).timestamp()
    return eng, clock, sent


def on_settings(**overrides) -> BotSettings:
    base = {
        "enabled": True,
        "channels": {CHAN: {"enabled": True}},
        "dm_allow": [ADA],
    }
    base.update(overrides)
    return BotSettings.model_validate(base)


def chan(text, sender="Ada", key=None, channel=CHAN, paths=None) -> Context:
    return Context(
        text=text,
        is_dm=False,
        sender_name=sender,
        sender_key=key,
        channel_key=channel,
        channel_name="#test",
        paths=paths,
    )


def dm(text, key=ADA, sender="Ada") -> Context:
    return Context(
        text=text,
        is_dm=True,
        sender_name=sender,
        sender_key=key,
        channel_key=None,
        channel_name=None,
    )


# --------------------------------------------------------------- splitting
class TestSplit:
    def test_short_text_one_part(self):
        assert split_reply("pong | direct") == ["pong | direct"]

    def test_parts_fit_budget_with_name_prefix(self):
        pre = prefix_bytes("Othex Base", is_channel=True)
        assert pre == len("Othex Base: ")
        text = " ".join(["meshradio"] * 40)
        parts = split_reply(text, prefix=pre)
        assert 1 < len(parts) <= 3
        for p in parts:
            assert blen(p) + pre <= 155
            assert not p.startswith(" ") and not p.endswith(" ")

    def test_dm_has_no_prefix_and_unknown_name_is_worst_case(self):
        assert prefix_bytes("Base", is_channel=False) == 0
        assert prefix_bytes(None, is_channel=True) == 33

    def test_word_boundaries_kept(self):
        words = [f"w{i:03d}" for i in range(50)]
        parts = split_reply(" ".join(words), prefix=10)
        rejoined = " ".join(parts).split(" ")
        assert rejoined == words

    def test_emoji_never_broken(self):
        text = "weather 😀🌧️⛈️ " * 30
        parts = split_reply(text, prefix=6)
        for p in parts:
            assert blen(p) + 6 <= 155
            p.encode("utf-8").decode("utf-8")  # valid UTF-8
            assert "�" not in p

    def test_zwj_family_and_flags_not_split_inside_long_word(self):
        family = "👨‍👩‍👧‍👦"  # 25 bytes, one cluster
        flags = "🇺🇸🇨🇦"  # two flags, 16 bytes
        word = (family + flags) * 12  # one long "word" with no spaces
        parts = split_reply(word, prefix=0, max_parts=10)
        assert "".join(parts) == word
        for p in parts:
            assert blen(p) <= 155
            assert not p.startswith("‍") and not p.endswith("‍")
            # a flag is a pair of regional indicators: never orphaned at a cut
            leading = 0
            for ch in p:
                if 0x1F1E6 <= ord(ch) <= 0x1F1FF:
                    leading += 1
                else:
                    break
            assert leading % 2 == 0

    def test_combining_accents_stay_attached(self):
        word = "é" * 200  # e + combining acute, 3 bytes each
        parts = split_reply(word, max_parts=10)
        assert "".join(parts) == word
        for p in parts:
            assert not p.startswith("́")

    def test_cjk_three_byte(self):
        text = "日本語のテキスト" * 20
        parts = split_reply(text, prefix=12)
        for p in parts:
            assert blen(p) + 12 <= 155

    def test_more_than_three_parts_is_truncated_with_ellipsis(self):
        text = " ".join(["longword"] * 200)
        parts = split_reply(text, prefix=12)
        assert len(parts) == 3
        assert parts[-1].endswith("...")
        assert all(blen(p) + 12 <= 155 for p in parts)

    def test_mixed_multibyte_exact_budget(self):
        pre = prefix_bytes("Nöde✨", is_channel=True)  # multibyte node name
        assert pre == blen("Nöde✨") + 2
        text = "ü" * 300  # 2 bytes each, no spaces
        parts = split_reply(text, prefix=pre)
        assert len(parts) == 3
        for p in parts:
            assert blen(p) + pre <= 155

    def test_empty_and_whitespace(self):
        assert split_reply("") == []
        assert split_reply("  \n\t ") == []
        assert split_reply("a\n\nb") == ["a b"]


# --------------------------------------------------------------- rate limits
@pytest.mark.asyncio
class TestRateLimits:
    async def test_global_limit(self, bot_db):
        s = on_settings(limits={"cooldown_queue_seconds": 0, "per_channel_seconds": 0})
        eng, clock, sent = make_engine(s)
        assert (await eng.process(chan("ping", sender="Ada"))).decision == policy.REPLIED
        clock.t += 3
        out = await eng.process(chan("ping", sender="Bob"))
        assert out.decision == policy.RATE_LIMITED and "global" in out.reason
        clock.t += 10
        assert (await eng.process(chan("ping", sender="Bob"))).decision == policy.REPLIED
        assert len(sent) == 2

    async def test_per_user_limit(self, bot_db):
        s = on_settings(limits={"global_seconds": 0, "per_channel_seconds": 0})
        eng, clock, sent = make_engine(s)
        assert (await eng.process(chan("ping"))).decision == policy.REPLIED
        clock.t += 20
        out = await eng.process(chan("ping"))
        assert out.decision == policy.RATE_LIMITED and "per-user" in out.reason
        assert (await eng.process(chan("ping", sender="Bob"))).decision == policy.REPLIED
        clock.t += 15
        assert (await eng.process(chan("ping"))).decision == policy.REPLIED

    async def test_per_channel_limit_and_override(self, bot_db):
        s = on_settings(
            limits={
                "global_seconds": 0,
                "per_user_seconds": 0,
                "per_channel_seconds": 15,
                "cooldown_queue_seconds": 0,
            },
            channels={CHAN: {"enabled": True}, OTHER_CHAN: {"enabled": True, "limit_seconds": 60}},
        )
        eng, clock, _ = make_engine(s)
        assert (await eng.process(chan("ping"))).decision == policy.REPLIED
        clock.t += 5
        out = await eng.process(chan("ping", sender="Bob"))
        assert out.decision == policy.RATE_LIMITED and "per-channel" in out.reason
        # another channel has its own window
        assert (await eng.process(chan("ping", channel=OTHER_CHAN))).decision == policy.REPLIED
        clock.t += 30
        assert (await eng.process(chan("ping", sender="Cy"))).decision == policy.REPLIED
        out = await eng.process(chan("ping", sender="Cy", channel=OTHER_CHAN))
        assert out.decision == policy.RATE_LIMITED  # 60 s override still running

    async def test_tx_spacing_and_tx_delay(self, bot_db):
        s = on_settings(limits={"tx_spacing_seconds": 1.0, "tx_delay_ms": 250})
        eng, clock, sent = make_engine(s)
        long_reply = " ".join(["word"] * 50)  # 249 bytes -> 2 parts
        parts, _ = eng._split(chan("ping"), long_reply)
        assert len(parts) == 2
        n, blocked = await eng._send_parts(chan("ping"), parts)
        assert n == 2 and blocked is None
        # first part: only the tx delay; second: the 1 s spacing, then the delay
        assert clock.sleeps == [0.25, 1.0, 0.25]

    async def test_cooldown_queue(self, bot_db):
        s = on_settings(
            limits={"per_channel_seconds": 0, "cooldown_queue_seconds": 5, "tx_delay_ms": 0}
        )
        eng, clock, sent = make_engine(s)
        await eng.process(chan("ping", sender="Ada"))
        clock.t += 7  # 3 s left on the 10 s global gap -> queued, then sent
        out = await eng.process(chan("ping", sender="Bob"))
        assert out.decision == policy.REPLIED and out.reason == "after cooldown queue"
        assert len(sent) == 2
        assert clock.sleeps == [3.0]
        decisions = [e["decision"] for e in eng.log]
        assert decisions == [policy.REPLIED, policy.QUEUED, policy.REPLIED]
        # far from the end of the gap -> rate-limited, not queued
        clock.t += 1
        out = await eng.process(chan("ping", sender="Cy"))
        assert out.decision == policy.RATE_LIMITED

    async def test_llm_daily_caps(self, bot_db, tmp_path):
        s = on_settings(
            commands={"ask": True},
            limits={
                "global_seconds": 0,
                "per_user_seconds": 0,
                "per_channel_seconds": 0,
                "llm_user_daily": 2,
                "llm_global_daily": 3,
            },
        )
        eng, clock, sent = make_engine(s)

        class FakeLlm:
            calls = 0

            async def ask(self, q, **kw):
                FakeLlm.calls += 1
                from app.othex.bot.llm import LlmResult

                return LlmResult(ok=True, text="42", tokens_in=10, tokens_out=5)

        eng.llm = FakeLlm()
        assert (await eng.process(chan("ask life?"))).decision == policy.REPLIED
        assert (await eng.process(chan("ask again?"))).decision == policy.REPLIED
        out = await eng.process(chan("ask third?"))
        assert out.decision == policy.RATE_LIMITED and "user" in out.reason
        assert (await eng.process(chan("ask hi", sender="Bob"))).decision == policy.REPLIED
        out = await eng.process(chan("ask hi", sender="Cy"))
        assert out.decision == policy.RATE_LIMITED and "global" in out.reason
        assert FakeLlm.calls == 3
        totals = await store.daily_totals()
        assert totals[0]["llm_calls"] == 3 and totals[0]["tokens_in"] == 30


# --------------------------------------------------------------- quiet hours
class TestQuietHours:
    def test_wraps_midnight(self):
        s = BotSettings(quiet={"enabled": True, "start": "22:00", "end": "07:00"})
        assert policy.in_quiet_hours(s, datetime(2026, 12, 20, 23, 30))
        assert policy.in_quiet_hours(s, datetime(2026, 12, 20, 6, 59))
        assert not policy.in_quiet_hours(s, datetime(2026, 12, 20, 7, 0))
        assert not policy.in_quiet_hours(s, datetime(2026, 12, 20, 12, 0))

    def test_same_day_window_and_off(self):
        s = BotSettings(quiet={"enabled": True, "start": "09:00", "end": "17:00"})
        assert policy.in_quiet_hours(s, datetime(2026, 12, 20, 12, 0))
        assert not policy.in_quiet_hours(s, datetime(2026, 12, 20, 18, 0))
        off = BotSettings(quiet={"enabled": False, "start": "00:00", "end": "23:59"})
        assert not policy.in_quiet_hours(off, datetime(2026, 12, 20, 12, 0))

    def test_bad_time_rejected(self):
        with pytest.raises(ValueError):
            BotSettings(quiet={"start": "25:00"})

    @pytest.mark.asyncio
    async def test_quiet_blocks_reply_but_not_admin(self, bot_db):
        s = on_settings(quiet={"enabled": True, "start": "11:00", "end": "13:00"}, admins=[BOB])
        eng, _, sent = make_engine(s)  # wall clock is 12:00 local
        out = await eng.process(chan("ping"))
        assert out.decision == policy.QUIET and sent == []
        # channel sender keys are unverified: no admin exemption on a channel
        out = await eng.process(chan("ping", sender="Boss", key=BOB))
        assert out.decision == policy.QUIET and sent == []
        out = await eng.process(dm("ping", sender="Boss", key=BOB))
        assert out.decision == policy.REPLIED


# --------------------------------------------------------------- access
@pytest.mark.asyncio
class TestAccess:
    async def test_dm_allow_list(self, bot_db):
        eng, _, sent = make_engine(on_settings())
        assert (await eng.process(dm("ping", key=EVE, sender="Eve"))).decision == policy.DENIED
        assert (await eng.process(dm("ping", key=ADA))).decision == policy.REPLIED
        assert len(sent) == 1 and sent[0][0].sender_key == ADA

    async def test_dm_prefix_and_open(self, bot_db):
        eng, _, _ = make_engine(on_settings(dm_allow=[EVE[:12]]))
        assert (await eng.process(dm("ping", key=EVE))).decision == policy.REPLIED
        eng2, _, _ = make_engine(on_settings(dm_allow=[], dm_open=True))
        assert (await eng2.process(dm("ping", key=BOB))).decision == policy.REPLIED

    async def test_weak_name_allow_list(self, bot_db):
        s = on_settings(name_allow_enabled=True, name_allow=["Ada"], limits={"global_seconds": 0})
        eng, _, _ = make_engine(s)
        assert (await eng.process(chan("ping", sender="Mallory"))).decision == policy.DENIED
        assert (await eng.process(chan("ping", sender="ada"))).decision == policy.REPLIED

    async def test_ban_by_key_and_name_prefix(self, bot_db):
        s = on_settings(ban_keys=[EVE[:12]], ban_names=["spam"], dm_allow=[EVE, ADA])
        eng, _, sent = make_engine(s)
        assert (await eng.process(dm("ping", key=EVE, sender="Eve"))).decision == policy.BANNED
        out = await eng.process(chan("ping", sender="SpamBot 3000"))
        assert out.decision == policy.BANNED
        assert sent == []

    async def test_admin_overrides_ban_and_allow_list(self, bot_db):
        s = on_settings(ban_keys=[BOB[:12]], admins=[BOB], dm_allow=[])
        eng, _, _ = make_engine(s)
        assert (await eng.process(dm("ping", key=BOB, sender="Bob"))).decision == policy.REPLIED

    async def test_private_channel_passes_name_allow_list(self, bot_db):
        key = "11" * 16
        s = on_settings(
            name_allow_enabled=True,
            name_allow=["Ada"],
            private_channel={"name": "othex-bot", "key_hex": key},
            channels={key.upper(): {"enabled": True}},
        )
        eng, _, _ = make_engine(s)
        out = await eng.process(chan("ping", sender="Stranger", channel=key.upper()))
        assert out.decision == policy.REPLIED

    async def test_channel_not_enabled(self, bot_db):
        eng, _, sent = make_engine(on_settings())
        out = await eng.process(chan("ping", channel=OTHER_CHAN))
        assert out.decision == policy.DISABLED and "channel" in out.reason
        assert sent == []


# --------------------------------------------------------------- disabled / read-only
@pytest.mark.asyncio
class TestBlocked:
    async def test_ships_disabled(self, bot_db):
        assert BotSettings().enabled is False
        loaded = await store.load_settings()
        assert loaded.enabled is False
        eng, _, sent = make_engine(loaded)
        out = await eng.process(chan("ping"))
        assert out.decision == policy.DISABLED and sent == []

    async def test_read_only_blocks(self, bot_db):
        eng, _, sent = make_engine(on_settings(), read_only=True)
        out = await eng.process(chan("ping"))
        assert out.decision == policy.READ_ONLY and sent == []

    async def test_env_disable_bots_blocks(self, bot_db):
        eng, _, sent = make_engine(on_settings(), env="env")
        out = await eng.process(chan("ping"))
        assert out.decision == policy.DISABLED and "MESHCORE_DISABLE_BOTS" in out.reason
        assert sent == []

    async def test_command_switched_off(self, bot_db):
        eng, _, sent = make_engine(on_settings(commands={"ping": False}))
        out = await eng.process(chan("ping"))
        assert out.decision == policy.DISABLED and sent == []

    async def test_read_only_turned_on_mid_send_stops_parts(self, bot_db):
        eng, _, sent = make_engine(on_settings())
        flag = {"ro": False}
        eng.read_only = lambda: flag["ro"]

        async def send_then_flip(ctx, text):
            sent.append((ctx, text))
            flag["ro"] = True

        eng.send = send_then_flip
        n, blocked = await eng._send_parts(chan("ping"), ["one", "two", "three"])
        assert n == 1 and blocked[0] == policy.READ_ONLY

    async def test_not_a_command_and_outgoing_ignored(self, bot_db):
        eng, _, sent = make_engine(on_settings())
        assert await eng.process(chan("hello there")) is None
        eng.on_message({"type": "CHAN", "text": "Base: ping", "outgoing": True})
        assert eng._tasks == set() and sent == []


# --------------------------------------------------------------- test console
@pytest.mark.asyncio
class TestConsole:
    async def test_console_never_transmits(self, bot_db, monkeypatch):
        from app.othex.bot import router as bot_router

        eng, _, sent = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)

        async def explode(*a, **k):
            raise AssertionError("core send must never be called by the test console")

        monkeypatch.setattr("app.routers.messages.send_channel_message", explode)
        monkeypatch.setattr("app.routers.messages.send_direct_message", explode)
        for text in ("ping", "test", "path", "help", "weather", "ask"):
            res = await bot_router.test_console(
                bot_router.TestRequest(text=text, sender="Ada", channel="", hops=2, snr=6.5)
            )
            assert res["would_transmit"] is False
        res = await bot_router.test_console(
            bot_router.TestRequest(text="ping", sender="Ada", sender_key=ADA, hops=2, snr=6.5)
        )
        assert res["decision"] == policy.REPLIED
        assert res["parts"][0]["text"] == "bot: pong | 2 hops | SNR 6.5 dB"
        assert sent == []
        assert eng.rate.last_global is None  # dry run reserves nothing
        assert all(e["test"] for e in eng.log)

    async def test_console_knows_the_users_own_radios(self, bot_db, monkeypatch):
        """A DM from one of them is answered with DMs off, so the console says so too."""
        from app.othex.bot import router as bot_router

        eng, _, sent = make_engine(on_settings(dm_enabled=False, dm_allow=[]))

        async def own():
            return [{"id": 7, "pubkey": ADA, "name": "Travel"}]

        monkeypatch.setattr(bot_router, "engine", eng)
        monkeypatch.setattr(eng, "own_radios", own)
        for key, decision in ((ADA, policy.REPLIED), ("ef" * 32, policy.DISABLED)):
            res = await bot_router.test_console(
                bot_router.TestRequest(text="ping", sender="Ada", sender_key=key)
            )
            assert res["decision"] == decision, res
        assert sent == []

    async def test_console_shows_block_reason_and_reply(self, bot_db, monkeypatch):
        from app.othex.bot import router as bot_router

        eng, _, sent = make_engine(on_settings(), read_only=True)
        monkeypatch.setattr(bot_router, "engine", eng)
        res = await bot_router.test_console(
            bot_router.TestRequest(text="test", sender="Ada", hops=0)
        )
        assert res["decision"] == policy.READ_ONLY
        assert res["parts"][0]["text"].startswith("bot: ack | direct, 0 hops")
        assert sent == []

    async def test_console_ask_without_llm_does_not_call(self, bot_db, monkeypatch):
        from app.othex.bot import router as bot_router

        eng, _, _ = make_engine(on_settings(commands={"ask": True}))

        class NoLlm:
            async def ask(self, *a, **k):
                raise AssertionError("LLM must not be called without use_llm")

        eng.llm = NoLlm()
        monkeypatch.setattr(bot_router, "engine", eng)
        res = await bot_router.test_console(bot_router.TestRequest(text="ask why?"))
        assert "not called" in res["reply"]


# --------------------------------------------------------------- LLM client
def _llm_transport(handler):
    return httpx.MockTransport(handler)


@pytest.mark.asyncio
class TestLlmClient:
    async def test_reads_plain_key_file_and_sends_openai_request(self, tmp_path):
        key_file = tmp_path / "key"
        key_file.write_text("sk-test-123\n")
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["auth"] = request.headers.get("authorization")
            seen["session"] = request.headers.get("x-opencode-session")
            seen["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "Blue light scatters most."}}],
                    "usage": {"prompt_tokens": 23, "completion_tokens": 7},
                },
            )

        client = LlmClient(transport=_llm_transport(handler))
        res = await client.ask(
            "why is the sky blue",
            base_url="https://llm.example/v1",
            model="opencode-go/deepseek-v4.1-flash",
            key_file=str(key_file),
        )
        assert res.ok and res.text == "Blue light scatters most."
        assert (res.tokens_in, res.tokens_out) == (23, 7)
        assert seen["url"] == "https://llm.example/v1/chat/completions"
        assert seen["auth"] == "Bearer sk-test-123"
        assert seen["session"]
        assert seen["body"]["model"] == "deepseek-v4.1-flash"
        assert seen["body"]["max_tokens"] == 1000
        assert "thinking" not in seen["body"]  # thinking is on by default
        assert "at most 135 characters" in seen["body"]["messages"][0]["content"]

    async def test_reads_opencode_auth_json(self, tmp_path):
        f = tmp_path / "auth.json"
        f.write_text(json.dumps({"opencode-go": {"type": "api", "key": "k-go"}, "x": {}}))
        assert read_key(str(f)) == "k-go"
        assert await key_file_status(str(f)) == "found"
        assert await key_file_status(str(tmp_path / "nope")) == "missing"
        assert await key_file_status("") == "missing"

    async def test_missing_key_fails_soft_without_http(self, tmp_path):
        def handler(request):
            raise AssertionError("no request without a key")

        res = await LlmClient(transport=_llm_transport(handler)).ask(
            "q", base_url="https://x/v1", model="m", key_file=str(tmp_path / "missing")
        )
        assert not res.ok and res.error == "key file missing"

    async def test_http_error_and_timeout_fail_soft(self, tmp_path):
        f = tmp_path / "k"
        f.write_text("k")

        def boom(request):
            return httpx.Response(500, json={"error": "x"})

        res = await LlmClient(transport=_llm_transport(boom)).ask(
            "q", base_url="https://x/v1", model="m", key_file=str(f)
        )
        assert not res.ok and res.error == "HTTP 500"

        def slow(request):
            raise httpx.ReadTimeout("slow", request=request)

        res = await LlmClient(transport=_llm_transport(slow)).ask(
            "q", base_url="https://x/v1", model="m", key_file=str(f)
        )
        assert not res.ok and res.error == "timeout"

    async def test_retries_without_thinking_on_400(self, tmp_path):
        f = tmp_path / "k"
        f.write_text("k")
        bodies = []

        def handler(request):
            body = json.loads(request.content)
            bodies.append(body)
            if "thinking" in body:
                return httpx.Response(400, json={"error": "unknown field"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        res = await LlmClient(transport=_llm_transport(handler)).ask(
            "q", base_url="https://x/v1", model="m", key_file=str(f), disable_thinking=True
        )
        assert res.ok and len(bodies) == 2

    async def test_engine_ask_fails_soft_and_counts(self, bot_db, tmp_path, monkeypatch):
        monkeypatch.setenv(KEY_FILE_ENV, str(tmp_path / "missing"))
        s = on_settings(commands={"ask": True}, llm={"price_in_per_m": 1.0})
        eng, _, sent = make_engine(s)
        out = await eng.process(chan("ask what is meshcore"))
        assert out.decision == policy.REPLIED
        assert sent[0][1] == "@[Ada] bot: busy, ask again in a minute"
        assert out.llm["ok"] is False
        # no tokens were used, so the reserved call was given back
        day = eng.day(s)
        assert await store.llm_calls_on(day, store.GLOBAL) == 0
        assert await store.llm_calls_on(day, f"user:{chan('x').user_id}") == 0


# --------------------------------------------------------------- weather
@pytest.mark.asyncio
class TestWeather:
    async def test_lookup_formats_and_caches(self):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.host)
            assert "OthexMesh" in request.headers["user-agent"]
            if "geocoding" in request.url.host:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "name": "Springfield",
                                "admin1": "Ohio",
                                "latitude": 39.9,
                                "longitude": -83.8,
                            }
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "current": {
                        "temperature_2m": 41.4,
                        "relative_humidity_2m": 70,
                        "weather_code": 3,
                        "wind_speed_10m": 9.2,
                    },
                    "daily": {"temperature_2m_max": [45.1], "temperature_2m_min": [33.0]},
                },
            )

        wx = WeatherClient(transport=httpx.MockTransport(handler))
        text = await wx.lookup("Springfield")
        assert text == "Springfield, Ohio: 41F, overcast, H45 L33, wind 9 mph, hum 70%"
        assert await wx.lookup("springfield") == text
        assert len(calls) == 2  # second lookup came from the cache

    async def test_fail_soft(self):
        def handler(request):
            raise httpx.ConnectError("down", request=request)

        wx = WeatherClient(transport=httpx.MockTransport(handler))
        assert await wx.lookup("Anywhere") == UNAVAILABLE
        assert "add a place" in await wx.lookup("  ")


# --------------------------------------------------------------- commands + hook
@pytest.mark.asyncio
class TestCommandsAndHook:
    async def test_ping_test_path_replies(self, bot_db):
        eng, _, sent = make_engine(
            on_settings(
                limits={"global_seconds": 0, "per_user_seconds": 0, "per_channel_seconds": 0}
            )
        )
        paths = [{"path": "a1b2c3", "path_len": 3, "snr": 7.25}]
        await eng.process(chan("ping", paths=paths))
        await eng.process(chan("!test", paths=paths))
        await eng.process(chan("path", paths=paths))
        texts = [t for _, t in sent]
        assert texts == [
            "@[Ada] bot: pong | 3 hops | SNR 7.25 dB",
            "@[Ada] bot: ack | 3 hops | SNR 7.25 dB | a1,b2,c3",
            "@[Ada] bot: path: a1 > b2 > c3 (3 hops)",
        ]

    async def test_test_reply_has_hops_distance_signal_and_route(self):
        from app.othex.bot.commands import PathInfo, reply_test
        from app.othex.bot.split import blen

        ids = ["6954", "8464", "62a9", "2b5e", "e70c", "f6e0", "b252", "dd67"]
        info = PathInfo(8, ids, -4.75, -112)
        full = reply_test(info, "about 40 mi")
        assert full == (
            "ack | 8 hops, about 40 mi | SNR -4.75 dB | RSSI -112 dBm"
            " | 6954,8464,62a9,2b5e,e70c,f6e0,b252,dd67"
        )
        # Too long for one message: the route keeps its ends, then goes.
        short = reply_test(info, "about 40 mi", room=90)
        assert short.endswith("| 6954,8464,\u2026,b252,dd67")
        # No name in the text: 82 bytes keep the route ends (with the old
        # "ack @N4BUT" they took 88).
        assert blen(reply_test(info, "about 40 mi", room=82)) == 82
        assert reply_test(info, "about 40 mi", room=60) == (
            "ack | 8 hops, about 40 mi | SNR -4.75 dB | RSSI -112 dBm"
        )
        assert reply_test(info, "about 40 mi", room=50) == (
            "ack | 8 hops, about 40 mi | SNR -4.75 dB"
        )
        assert reply_test(info, "about 40 mi", room=30) == ("ack | 8 hops, about 40 mi")
        # A tiny room still gives one message, never a name.
        tiny = reply_test(info, "about 40 mi", room=20)
        assert len(tiny.encode()) <= 20
        assert tiny.startswith("ack | 8 hops")
        assert reply_test(PathInfo(0, [], None)) == "ack | direct, 0 hops"

    async def test_zero_hops_and_unknown_rssi(self):
        from app.othex.bot.commands import PathInfo, path_info, reply_ping, reply_test

        # The hop count is always there; RSSI 0 is unknown and left out.
        info = path_info([{"path": "", "path_len": 0, "snr": 12.5, "rssi": 0}])
        assert info.rssi == 0
        assert reply_test(info) == "ack | direct, 0 hops | SNR 12.5 dB"
        assert reply_ping(info) == "pong | direct, 0 hops | SNR 12.5 dB"
        assert reply_test(PathInfo(0, [], 12.5, -90)) == (
            "ack | direct, 0 hops | SNR 12.5 dB | RSSI -90 dBm"
        )
        assert reply_test(PathInfo(0, [], 12.5, None), room=40) == (
            "ack | direct, 0 hops | SNR 12.5 dB"
        )

    async def test_test_names_rough_distance_from_our_radio(self, bot_db):
        from app.othex.bot import builtin
        from app.othex.bot.meshinfo import Heard

        eng, _, _ = make_engine(on_settings())
        eng.radio_location = lambda: (28.0, -82.5)

        async def by_key(key):
            return None

        async def find(name, limit=5):
            return [Heard("Ada", "a" * 64, 1, None, None, 28.6, -82.5)]

        eng.mesh.by_key = by_key
        eng.mesh.find = find
        call = type("C", (), {})()
        call.engine = eng
        call.ctx = type("X", (), {"sender_key": None, "sender_name": "Ada"})()
        assert await builtin._sender_away(call) == "about 40 mi"
        eng.radio_location = lambda: None
        assert await builtin._sender_away(call) == ""

    async def test_two_byte_hops(self, bot_db):
        from app.othex.bot.commands import path_info, reply_path

        assert reply_path(path_info([{"path": "a1a2b1b2", "path_len": 2}])) == (
            "path: a1a2 > b1b2 (2 hops)"
        )

    async def test_hook_wraps_broadcast_and_keeps_core(self, monkeypatch):
        import app.othex.bot as bot_pkg
        from app.fanout.manager import FanoutManager
        from app.othex.bot import engine as engine_mod

        mgr = FanoutManager()
        core_calls = []

        async def core(data):
            core_calls.append(data)

        mgr.broadcast_message = core
        monkeypatch.setattr("app.fanout.manager.fanout_manager", mgr)
        monkeypatch.setattr(bot_pkg, "_hooked", False)
        seen = []
        monkeypatch.setattr(engine_mod.engine, "on_message", lambda d: seen.append(d))
        bot_pkg.hook_messages()
        await mgr.broadcast_message({"type": "CHAN", "text": "x"})
        assert seen and core_calls

    async def test_settings_round_trip(self, bot_db):
        s = on_settings(channels={CHAN: ChannelRule(enabled=True, limit_seconds=5)})
        await store.save_settings(s)
        loaded = await store.load_settings()
        assert loaded.enabled is True and loaded.channels[CHAN].limit_seconds == 5


# --------------------------------------------------------------- edge cases
# 19: the LLM key file comes from the server environment only
class TestKeyFileFromEnvOnly:
    def test_settings_have_no_key_file_and_old_blobs_drop_it(self, monkeypatch):
        from app.othex.bot.config import key_file_path

        old = BotSettings.model_validate({"llm": {"key_file": "/etc/shadow", "model": "m"}})
        assert "key_file" not in old.model_dump()["llm"]
        assert old.llm.model == "m"
        monkeypatch.delenv(KEY_FILE_ENV, raising=False)
        assert key_file_path() == ""
        monkeypatch.setenv(KEY_FILE_ENV, " /srv/key ")
        assert key_file_path() == "/srv/key"

    @pytest.mark.asyncio
    async def test_patch_rejects_a_key_file_path(self, bot_db, monkeypatch):
        from fastapi import HTTPException

        from app.othex.bot import router as bot_router

        eng, _, _ = make_engine(BotSettings())
        monkeypatch.setattr(bot_router, "engine", eng)
        with pytest.raises(HTTPException) as err:
            await bot_router.patch_settings({"llm": {"key_file": "/etc/passwd"}})
        assert err.value.status_code == 400 and KEY_FILE_ENV in err.value.detail
        res = await bot_router.patch_settings({"llm": {"key_file": "", "max_tokens": 99}})
        assert "key_file" not in res["settings"]["llm"]
        assert res["settings"]["llm"]["max_tokens"] == 99
        assert res["status"]["key_file"]["source"] in ("env", "none")

    def test_reader_refuses_non_regular_big_and_binary_files(self, tmp_path):
        import os

        assert read_key(str(tmp_path)) is None  # a directory
        if hasattr(os, "mkfifo"):  # no FIFOs on Windows
            fifo = tmp_path / "fifo"
            os.mkfifo(fifo)
            assert read_key(str(fifo)) is None  # returns at once, never blocks
        big = tmp_path / "big"
        big.write_text("k" * (16 * 1024 + 1))
        assert read_key(str(big)) is None
        binary = tmp_path / "bin"
        binary.write_bytes(b"\xff\xfe\x00key")
        assert read_key(str(binary)) is None
        ok = tmp_path / "ok"
        ok.write_text("sk-1\nsecond line ignored\n")
        ok.chmod(0o600)
        assert read_key(str(ok)) == "sk-1"

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows has no Unix file modes")
    def test_reader_warns_on_group_or_world_readable(self, tmp_path, caplog):
        f = tmp_path / "open"
        f.write_text("sk-2")
        f.chmod(0o644)
        with caplog.at_level("WARNING"):
            assert read_key(str(f)) == "sk-2"
        assert any("chmod 600" in r.getMessage() for r in caplog.records)
        assert all("sk-2" not in r.getMessage() for r in caplog.records)


# 20: admin rights only for authenticated (DM) sender keys
@pytest.mark.asyncio
class TestAdminOnlyByDm:
    async def test_channel_sender_with_admin_key_gets_no_exemptions(self, bot_db):
        s = on_settings(
            admins=[BOB],
            ban_names=["boss"],
            name_allow_enabled=True,
            name_allow=["Ada"],
        )
        eng, _, sent = make_engine(s)
        # the core app inferred BOB's key from a copied display name
        out = await eng.process(chan("ping", sender="Boss", key=BOB))
        assert out.decision == policy.BANNED
        out = await eng.process(chan("ping", sender="Mallory", key=BOB))
        assert out.decision == policy.DENIED
        assert sent == []
        assert not policy.is_admin(s, chan("ping", key=BOB))
        assert policy.is_admin(s, dm("ping", key=BOB))


# 21: decide + reserve is atomic; the test console obeys the global LLM cap
class SlowLlm:
    def __init__(self, ok=True, tokens=5):
        self.calls = 0
        self.ok = ok
        self.tokens = tokens

    async def ask(self, q, **kw):
        import asyncio

        from app.othex.bot.llm import LlmResult

        self.calls += 1
        for _ in range(3):
            await asyncio.sleep(0)
        if not self.ok:
            return LlmResult(ok=False, error="timeout")
        return LlmResult(ok=True, text="42", tokens_in=self.tokens, tokens_out=self.tokens)


NO_GAPS = {"global_seconds": 0, "per_user_seconds": 0, "per_channel_seconds": 0}


@pytest.mark.asyncio
class TestAtomicReservations:
    async def test_concurrent_messages_take_one_global_slot(self, bot_db):
        import asyncio

        s = on_settings(limits={"cooldown_queue_seconds": 0, "per_channel_seconds": 0})
        eng, _, sent = make_engine(s)
        outs = await asyncio.gather(
            *(eng.process(chan("ping", sender=f"User{i}")) for i in range(5))
        )
        decisions = sorted(o.decision for o in outs)
        assert decisions.count(policy.REPLIED) == 1
        assert decisions.count(policy.RATE_LIMITED) == 4
        assert len(sent) == 1

    async def test_concurrent_asks_never_pass_the_global_llm_cap(self, bot_db):
        import asyncio

        s = on_settings(
            commands={"ask": True}, limits={**NO_GAPS, "llm_global_daily": 2, "llm_user_daily": 5}
        )
        eng, _, _ = make_engine(s)
        eng.llm = SlowLlm()
        outs = await asyncio.gather(
            *(eng.process(chan("ask why?", sender=f"User{i}")) for i in range(6))
        )
        assert eng.llm.calls == 2
        assert sum(o.decision == policy.REPLIED for o in outs) == 2
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 2

    async def test_concurrent_asks_from_one_user_obey_the_user_cap(self, bot_db):
        import asyncio

        s = on_settings(
            commands={"ask": True}, limits={**NO_GAPS, "llm_global_daily": 50, "llm_user_daily": 1}
        )
        eng, _, _ = make_engine(s)
        eng.llm = SlowLlm()
        await asyncio.gather(*(eng.process(dm("ask why?")) for _ in range(4)))
        assert eng.llm.calls == 1

    async def test_failed_llm_call_is_given_back(self, bot_db):
        s = on_settings(commands={"ask": True}, limits={**NO_GAPS, "llm_global_daily": 1})
        eng, _, sent = make_engine(s)
        eng.llm = SlowLlm(ok=False)
        out = await eng.process(chan("ask why?"))
        assert (
            out.decision == policy.REPLIED
            and sent[0][1] == "@[Ada] bot: busy, ask again in a minute"
        )
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 0
        eng.llm = SlowLlm()
        assert (await eng.process(chan("ask again?", sender="Bob"))).decision == policy.REPLIED
        assert eng.llm.calls == 1

    async def test_console_does_not_call_llm_when_rate_limited(self, bot_db, monkeypatch):
        from app.othex.bot import router as bot_router

        s = on_settings(commands={"ask": True})
        eng, clock, _ = make_engine(s)
        eng.llm = SlowLlm()
        monkeypatch.setattr(bot_router, "engine", eng)
        await eng.process(chan("ping"))  # takes the global slot
        res = await bot_router.test_console(
            bot_router.TestRequest(text="ask why?", channel=CHAN, sender="Ada", use_llm=True)
        )
        assert res["decision"] == policy.RATE_LIMITED
        assert "not called" in res["reply"] and eng.llm.calls == 0

    async def test_console_obeys_and_counts_the_global_llm_cap(self, bot_db, monkeypatch):
        from app.othex.bot import router as bot_router

        s = on_settings(commands={"ask": True}, limits={**NO_GAPS, "llm_global_daily": 1})
        eng, _, _ = make_engine(s)
        eng.llm = SlowLlm()
        monkeypatch.setattr(bot_router, "engine", eng)
        req = bot_router.TestRequest(text="ask why?", sender_key=ADA, use_llm=True)
        res = await bot_router.test_console(req)
        assert res["reply"] == "42" and eng.llm.calls == 1
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 1
        res = await bot_router.test_console(req)
        assert eng.llm.calls == 1 and "daily cap" in res["reply"]
        # even with the bot switched off (decision "disabled") the cap holds
        eng.settings = s.model_copy(update={"enabled": False})
        res = await bot_router.test_console(req)
        assert eng.llm.calls == 1 and "daily cap" in res["reply"]


# 22: room posts and DMs to a secondary radio are not answered
@pytest.mark.asyncio
class TestRoomsAndSecondaries:
    async def test_room_post_is_detected_and_ignored(self, bot_db):
        from app.othex.bot.engine import context_from_message

        room = "3a" * 32
        data = {
            "type": "PRIV",
            "conversation_key": room,
            "text": "ping",
            "txt_type": 2,
            "signature": ADA[:8],
            "sender_key": ADA,
            "sender_name": "Ada",
        }
        ctx = await context_from_message(data)
        assert ctx.room_post
        eng, _, sent = make_engine(on_settings(dm_open=True))
        out = await eng.process(ctx)
        assert out.decision == policy.IGNORED and "room" in out.reason and sent == []
        # each mark alone is enough
        assert (await context_from_message({**data, "txt_type": 0})).room_post
        plain = {"type": "PRIV", "conversation_key": ADA, "text": "ping", "sender_key": ADA}
        assert not (await context_from_message(plain)).room_post

    async def test_room_contact_type_marks_room(self, bot_db):
        from app.othex.bot.engine import is_room_post

        class RoomContact:
            type = 3

        data = {"type": "PRIV", "conversation_key": ADA, "text": "ping"}
        assert is_room_post(data, RoomContact())
        assert not is_room_post(data, None)

    async def test_dm_received_by_a_secondary_is_ignored(self, bot_db):
        eng, _, sent = make_engine(on_settings())
        data = {"type": "PRIV", "conversation_key": ADA, "text": "ping", "sender_name": "Ada"}
        out = await eng.handle(data, secondary=7)
        assert out.decision == policy.IGNORED and "secondary" in out.reason
        assert sent == []
        out = await eng.handle(data)  # the primary received it
        assert out.decision == policy.REPLIED

    async def test_secondary_hook_marks_the_broadcast_task(self, monkeypatch):
        import asyncio

        import app.othex.bot as bot_pkg
        from app.othex import radios
        from app.othex.bot.engine import SECONDARY_RX

        seen = []

        class FakeLink:
            id = 4

            async def _store_dm(self, payload):
                # the core app's broadcast_event schedules the fanout as a task
                async def fanout():
                    seen.append(SECONDARY_RX.get())

                await asyncio.create_task(fanout())

        monkeypatch.setattr(radios, "SecondaryLink", FakeLink)
        monkeypatch.setattr(bot_pkg, "_secondary_hooked", False)
        bot_pkg.hook_secondary_dms()
        await FakeLink()._store_dm({})
        assert seen == [4] and SECONDARY_RX.get() is None
        assert getattr(FakeLink._store_dm, "__othex_bot__", False)

    async def test_real_secondary_link_has_the_hooked_method(self):
        from app.othex.radios import SecondaryLink

        assert callable(getattr(SecondaryLink, "_store_dm", None))

    async def test_on_message_carries_the_secondary_mark(self, bot_db):
        import asyncio

        from app.othex.bot.engine import SECONDARY_RX

        eng, _, sent = make_engine(on_settings())
        token = SECONDARY_RX.set(2)
        try:
            eng.on_message({"type": "PRIV", "conversation_key": ADA, "text": "ping"})
        finally:
            SECONDARY_RX.reset(token)
        await asyncio.gather(*eng._tasks)
        assert sent == [] and eng.log[-1]["decision"] == policy.IGNORED


# 2 + 23: full authorization right before every transmission; switch-off cancels
class FlipLlm:
    """Changes the settings while the LLM 'thinks', then answers."""

    def __init__(self, eng, **update):
        self.eng = eng
        self.update = update

    async def ask(self, q, **kw):
        from app.othex.bot.llm import LlmResult

        self.eng.settings = self.eng.settings.model_copy(update=self.update)
        return LlmResult(ok=True, text="42", tokens_in=1, tokens_out=1)


@pytest.mark.asyncio
class TestAuthorizationAtSend:
    @pytest.mark.parametrize(
        "update, decision",
        [
            ({"ban_names": ["ada"]}, policy.BANNED),
            ({"commands": {"ask": False}}, policy.DISABLED),
            ({"dm_allow": []}, policy.DENIED),
            ({"quiet": {"enabled": True, "start": "11:00", "end": "13:00"}}, policy.QUIET),
            ({"dm_enabled": False}, policy.DISABLED),
            ({"enabled": False}, policy.DISABLED),
        ],
    )
    async def test_pending_reply_rechecks_current_rules(self, bot_db, update, decision):
        s = on_settings(commands={"ask": True}, limits={"cooldown_queue_seconds": 0})
        eng, _, sent = make_engine(s)
        upd = dict(update)
        for key in ("commands", "quiet"):
            if key in upd:
                upd[key] = getattr(BotSettings.model_validate({key: upd[key]}), key)
        eng.llm = FlipLlm(eng, **upd)
        out = await eng.process(dm("ask why?"))
        assert out.decision == decision and sent == []
        # nothing went out, so the rate slot was given back
        assert eng.rate.last_global is None

    async def test_gated_radio_checks_after_the_lock(self):
        from contextlib import asynccontextmanager

        from app.othex.bot.engine import GatedRadio, SendBlocked

        events = []

        class Inner:
            path_hash_mode = 0

            @asynccontextmanager
            async def radio_operation(self, name, **kw):
                events.append(("lock", name, kw))
                yield "mc"

        state = {"blocked": None}
        radio = GatedRadio(Inner(), lambda: state["blocked"])
        async with radio.radio_operation("send", blocking=False) as mc:
            assert mc._inner == "mc"
        radio.path_hash_mode = 2
        assert radio._inner.path_hash_mode == 2 and radio.path_hash_mode == 2
        state["blocked"] = (policy.DISABLED, "off")
        with pytest.raises(SendBlocked):
            async with radio.radio_operation("echo_watchdog_resend"):
                raise AssertionError("must not run")
        assert [e[1] for e in events] == ["send", "echo_watchdog_resend"]

    async def test_core_send_passes_gate_and_tracked_retries(self, bot_db, monkeypatch):
        from types import SimpleNamespace

        from app.othex.bot.engine import GatedRadio, SendBlocked
        from app.services import message_send
        from app.services.radio_runtime import radio_runtime

        eng, _, _ = make_engine(on_settings())
        eng.send = eng._core_send
        seen = {}

        async def fake_dm(**kw):
            seen.update(kw)

        async def fake_contact(key):
            return SimpleNamespace(public_key=ADA, name="Ada")

        monkeypatch.setattr(message_send, "send_direct_message_to_contact", fake_dm)
        monkeypatch.setattr(radio_runtime, "require_connected", lambda: None)
        monkeypatch.setattr(
            "app.repository.ContactRepository.get_by_key_or_prefix", staticmethod(fake_contact)
        )
        n, blocked = await eng._send_parts(dm("ping"), ["pong"])
        assert n == 1 and blocked is None
        assert isinstance(seen["radio_manager"], GatedRadio)
        assert seen["retry_task_scheduler"] == eng._schedule_retry
        # the retry sleep refuses to continue once the bot is off
        await seen["retry_sleep_fn"](0)
        eng.settings = eng.settings.model_copy(update={"enabled": False})
        with pytest.raises(SendBlocked):
            await seen["retry_sleep_fn"](0)

    async def test_core_dm_retry_stops_when_switched_off(self, bot_db):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from app.othex.bot.engine import GatedRadio, SendBlocked
        from app.services.message_send import _retry_direct_message_until_acked

        eng, _, _ = make_engine(on_settings())
        ctx = dm("ping")
        locks = []

        class Inner:
            @asynccontextmanager
            async def radio_operation(self, name, **kw):
                locks.append(name)
                yield SimpleNamespace()

        class Repo:
            @staticmethod
            async def get_ack_and_paths(message_id):
                return 0, None

        eng.settings = eng.settings.model_copy(update={"enabled": False})
        with pytest.raises(SendBlocked):
            await _retry_direct_message_until_acked(
                othex_sender="aa",
                contact=SimpleNamespace(public_key=ADA),
                text="pong",
                message_id=1,
                sender_timestamp=1,
                radio_manager=GatedRadio(Inner(), lambda: eng.gate_now(ctx)),
                track_pending_ack_fn=lambda *a: False,
                broadcast_fn=lambda *a, **k: None,
                wait_timeout_ms=0,
                sleep_fn=eng._gated_sleep(ctx),
                message_repository=Repo,
            )
        assert locks == []  # never reached the radio

    async def test_echo_watchdog_resend_is_refused(self, bot_db, monkeypatch):
        import time
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from app.othex import onair
        from app.othex.bot.engine import GatedRadio
        from app.services import message_send

        eng, _, _ = make_engine(on_settings())
        ctx = chan("ping")
        msg = SimpleNamespace(
            id=1,
            acked=0,
            sender_timestamp=int(time.time()),
            conversation_key=CHAN,
            text="Base: pong",
        )

        async def get_by_id(message_id):
            return msg

        async def get_channel(key):
            return SimpleNamespace(
                name="#test", flood_scope_override=None, path_hash_mode_override=None
            )

        async def nothing_against_it(_msg, _route):
            return None

        resends = []

        async def fake_scoped_send(**kw):
            resends.append(kw)
            if len(resends) == stop_after:  # the bot may no longer answer this
                eng.settings = eng.settings.model_copy(update={"commands": {"ping": False}})

        stop_after = 2
        monkeypatch.setattr(message_send, "ECHO_WATCHDOG_GAP_SECONDS", 0)
        monkeypatch.setattr(message_send, "_echo_resend_refusal", nothing_against_it)

        monkeypatch.setattr(message_send, "ECHO_WATCHDOG_DELAY_SECONDS", 0)
        monkeypatch.setattr(message_send.MessageRepository, "get_by_id", staticmethod(get_by_id))
        monkeypatch.setattr(message_send.ChannelRepository, "get_by_key", staticmethod(get_channel))
        monkeypatch.setattr(
            message_send, "send_channel_message_with_effective_scope", fake_scoped_send
        )

        mc = SimpleNamespace(self_info={"name": "Base"})

        class Inner:
            path_hash_mode = 0

            @asynccontextmanager
            async def radio_operation(self, name, **kw):
                yield mc

        def its_radio():
            return GatedRadio(Inner(), lambda: eng.gate_now(ctx))

        radio = its_radio()
        eng.settings = eng.settings.model_copy(update={"commands": {"ping": False}})

        async def watch():
            await message_send._channel_echo_watchdog(
                message_id=1,
                radio_manager=radio,
                broadcast_fn=None,
                error_broadcast_fn=None,
                route=message_send._SendRoute(message_send.SCOPE_UNSET, onair.now(mc)),
            )

        await watch()
        assert resends == []
        eng.settings = on_settings()
        await watch()
        assert resends == []  # refused once, refused for good
        radio = its_radio()  # another reply
        await watch()
        assert len(resends) == 2  # not a third time: withdrawn between two tries

    @pytest.mark.parametrize(
        "off", [{"enabled": False}, {"commands": {"ping": False}}, {"channels": {}}]
    )
    async def test_off_and_on_again_drops_what_still_waits(self, bot_db, monkeypatch, off):
        from types import SimpleNamespace

        from app.repository import ChannelRepository
        from app.services import message_send
        from app.services.radio_runtime import radio_runtime

        eng, _, _ = make_engine(on_settings())
        radios = []

        async def sent(**kw):
            radios.append(kw["radio_manager"])

        async def get_channel(_key):
            return SimpleNamespace(name="#test")

        monkeypatch.setattr(radio_runtime, "require_connected", lambda: None)
        monkeypatch.setattr(ChannelRepository, "get_by_key", staticmethod(get_channel))
        monkeypatch.setattr(message_send, "send_channel_message_to_channel", sent)
        await eng.set_settings(on_settings())
        await eng._core_send(chan("ping"), "pong")
        await eng.set_settings(on_settings())  # a save that changes nothing for it
        assert radios[0].recheck() is None
        await eng.set_settings(on_settings(**off))
        await eng.set_settings(on_settings())
        assert radios[0].recheck() is not None  # its copies are gone, also with the bot on
        await eng._core_send(chan("ping"), "pong")
        assert radios[1].recheck() is None

    @pytest.mark.parametrize("queued", [False, True])
    @pytest.mark.parametrize(
        "text, off",
        [
            ("ping", {"channels": {}}),
            ("ping", {"commands": {"ping": False}}),
            ("hello", {"onboarding": {"first_contact": False}}),
            ("ping", {}),
        ],
    )
    async def test_off_and_on_again_during_the_wait_drops_the_reply(
        self, bot_db, queued, text, off
    ):
        """In the queue or in the delay before it is sent; any other save lets it go out."""
        limits = {
            "per_channel_seconds": 0,
            "cooldown_queue_seconds": 5,
            "tx_delay_ms": 0 if queued else 250,
        }
        on = {"limits": limits, "onboarding": {"first_contact": True}}
        eng, clock, sent = make_engine(on_settings(**on))
        await eng.set_settings(on_settings(**on))
        if queued:
            await eng.process(chan("ping", sender="Bob"))
            clock.t += 7
            sent.clear()
        waits = []

        async def saved_meanwhile(seconds):
            await clock.sleep(seconds)
            waits.append(seconds)
            await eng.set_settings(on_settings(**{**on, **off}))
            await eng.set_settings(on_settings(**on))

        eng.sleep = saved_meanwhile
        out = await eng.process(dm(text) if text == "hello" else chan(text))
        assert waits == [3.0 if queued else 0.25]
        assert (len(sent), out.decision) == ((0, policy.DISABLED) if off else (1, policy.REPLIED))
        assert eng._waiting == {}
        clock.t += 100
        eng.sleep = clock.sleep  # what comes in after it is on again is answered
        assert (await eng.process(chan("ping", sender="Cleo"))).decision == policy.REPLIED

    async def test_switching_off_cancels_pending_replies_and_retries(self, bot_db):
        import asyncio

        s = on_settings(commands={"ask": True})
        eng, _, sent = make_engine(s)
        started = asyncio.Event()

        class HangingLlm:
            async def ask(self, q, **kw):
                started.set()
                await asyncio.Event().wait()

        eng.llm = HangingLlm()
        eng.on_message({"type": "PRIV", "conversation_key": ADA, "text": "ask why?"})
        retry = eng._schedule_retry(asyncio.Event().wait())
        await asyncio.wait_for(started.wait(), 2)
        await eng.set_settings(s.model_copy(update={"enabled": False}))
        # the cancelled reply gives back its LLM call (a database write) first
        await asyncio.gather(*eng._tasks, *eng._retry_tasks, return_exceptions=True)
        assert eng._tasks == set() and eng._retry_tasks == set()
        assert retry.cancelled() and sent == []
        assert eng.log[-1]["decision"] == policy.DISABLED
        assert "switched off" in eng.log[-1]["reason"]
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 0


# --------------------------------------------------------------- more edge cases
# B1: bot replies are never commands; the bot's own name on a channel is ignored
class TestNoBotLoops:
    LOOP_TEXTS = [
        "weather: no place called Nowhere",
        "weather: not available right now",
        "weather: add a place, e.g. weather Springfield",
        "path: unknown",
        "path: direct (0 hops)",
        "path: a1 > b2 (2 hops)",
        "bot: no answer right now",
        "Othex bot: busy, ask again in a minute",
        "@[Ada] bot: Othex bot: busy, ask again in a minute",
        "@[Ada] bot: MeshCore is a LoRa mesh",
        "@[Ada] pong | 2 hops | SNR 6.5 dB",
        "usage: ask <question>, e.g. ask how far can LoRa reach",
        # what 1.1 bots still send: never the ask command
        "ask: no answer right now",
        "ask: add a question, e.g. ask how far can LoRa reach",
        "Othex bot: ping, test, path, help",
        "pong | 2 hops | SNR 6.5 dB",
        "ack @Ada | a1,b2 | SNR 6.5 dB",
        "ack | 6 hops | SNR 2.5 dB | RSSI -63 dBm | e9c5,d10f",
        "ack | direct, 0 hops",
        "@[Ada] ack | 3 hops | SNR 7.25 dB",
        "ack",
        "Springfield, Ohio: 41F, overcast, H45 L33",
        "Ping, Texas: 20C, clear",
        "weather:",
        "path:",
        "Othex bot: ask <question>, e.g. ask what is meshcore",
        # what 1.1.5+ sends: no label, the "bot: " mark only
        "@[Ada] bot: busy, ask again in a minute",
        "bot: ask <question>, e.g. ask what is meshcore",
        "bot: ping, test, path, weather, ask | help <cmd> for more",
        "bot: weather <place> - current weather for a place",
    ]

    @pytest.mark.parametrize("text", LOOP_TEXTS)
    def test_bot_reply_texts_are_not_commands(self, text):
        from app.othex.bot.commands import parse_command

        assert parse_command(text) is None

    def test_real_commands_still_parse(self):
        from app.othex.bot.commands import parse_command

        for text, name in [
            ("ping", "ping"),
            ("Ping!", "ping"),
            ("!test", "test"),
            ("/path", "path"),
            ("help?", "help"),
            ("?", "help"),
            ("wx Paris", "weather"),
            ("weather Springfield", "weather"),
            ("ask why is the sky blue", "ask"),
        ]:
            cmd = parse_command(text)
            assert cmd is not None and cmd.name == name, text

    @pytest.mark.asyncio
    async def test_two_bots_do_not_ping_pong(self, bot_db):
        eng, _, sent = make_engine(on_settings(limits=NO_GAPS))
        for text in self.LOOP_TEXTS:
            eng.on_message(
                {
                    "type": "CHAN",
                    "conversation_key": CHAN,
                    "sender_name": "OtherBot",
                    "text": f"OtherBot: {text}",
                }
            )
        assert eng._tasks == set() and sent == []

    @pytest.mark.asyncio
    async def test_own_radio_name_on_a_channel_is_ignored(self, bot_db):
        eng, _, sent = make_engine(on_settings(limits=NO_GAPS), name="Base")
        out = await eng.process(chan("ping", sender="Base"))
        assert out.decision == policy.IGNORED and "own radio name" in out.reason
        out = await eng.process(chan("ping", sender=" base "))
        assert out.decision == policy.IGNORED
        assert sent == []
        assert (await eng.process(chan("ping", sender="Ada"))).decision == policy.REPLIED


# The gate runs again right before the radio's send command
class FakeCommands:
    def __init__(self, on_prep=None):
        self.calls: list[str] = []
        self.on_prep = on_prep

    async def add_contact(self, data):
        self.calls.append("add_contact")
        if self.on_prep:
            self.on_prep()
        from types import SimpleNamespace

        return SimpleNamespace(type=None, payload={})

    async def send_msg(self, **kw):
        self.calls.append("send_msg")
        from types import SimpleNamespace

        return SimpleNamespace(type=None, payload={})

    async def send_chan_msg(self, **kw):
        self.calls.append("send_chan_msg")
        from types import SimpleNamespace

        return SimpleNamespace(type=None, payload={})


@pytest.mark.asyncio
class TestGateAtTransmit:
    async def test_send_command_rechecks_after_prep(self):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from app.othex.bot.engine import GatedRadio, SendBlocked

        state = {"blocked": None}
        cmds = FakeCommands(on_prep=lambda: state.update(blocked=(policy.DISABLED, "off")))
        mc = SimpleNamespace(commands=cmds, self_info={"name": "Base"})

        class Inner:
            @asynccontextmanager
            async def radio_operation(self, name, **kw):
                yield mc

        radio = GatedRadio(Inner(), lambda: state["blocked"])
        with pytest.raises(SendBlocked):
            async with radio.radio_operation("send_direct_message") as gated:
                assert gated.self_info == {"name": "Base"}
                await gated.commands.add_contact({})  # prep: not a transmission
                await gated.commands.send_msg(dst={}, msg="pong", timestamp=1)
        assert cmds.calls == ["add_contact"]

    async def test_core_dm_switched_off_during_prep_sends_nothing(self, bot_db):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from app.othex.bot.engine import GatedRadio, SendBlocked
        from app.services import message_send

        eng, _, _ = make_engine(on_settings())
        ctx = dm("ping")
        cmds = FakeCommands()
        mc = SimpleNamespace(
            commands=cmds, self_info={"public_key": "aa"}, get_contact_by_key_prefix=lambda p: None
        )

        class Inner:
            @asynccontextmanager
            async def radio_operation(self, name, **kw):
                yield mc

        class Repo:
            @staticmethod
            async def get_by_content(**kw):
                # the core app's awaited timestamp allocation: the bot is switched off now
                eng.settings = eng.settings.model_copy(update={"enabled": False})
                return None

        contact = SimpleNamespace(public_key=ADA, to_radio_dict=lambda: {"public_key": ADA})
        with pytest.raises(SendBlocked):
            await message_send.send_direct_message_to_contact(
                contact=contact,
                text="pong",
                radio_manager=GatedRadio(Inner(), lambda: eng.gate_now(ctx)),
                broadcast_fn=lambda *a, **k: None,
                track_pending_ack_fn=lambda *a: False,
                now_fn=lambda: 1_700_000_000,
                message_repository=Repo,
            )
        assert cmds.calls == ["add_contact"]  # never transmitted
        assert message_send._pending_outgoing_timestamp_reservations == {}

    @pytest.mark.parametrize(
        ("name", "sent"), [("Base", True), ("Ping [A]", False), ("A much longer radio name", False)]
    )
    async def test_the_radio_got_another_name_before_the_send(
        self, bot_db, monkeypatch, name, sent
    ):
        """The reply was split for the name before: nothing of it goes out cut off."""
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from app.othex.bot import engine
        from app.repository import ChannelRepository
        from app.services import message_send, radio_runtime

        await ChannelRepository.upsert(key=CHAN, name="#test")
        eng, _, _ = make_engine(on_settings())
        cmds = FakeCommands()
        mc = SimpleNamespace(commands=cmds, self_info={"name": "Base", "public_key": BOB})
        tried = []

        class Inner:
            path_hash_mode = 0
            path_hash_mode_supported = False
            firmware_ver_code = 0

            def require_connected(self):
                return mc

            @asynccontextmanager
            async def radio_operation(self, _name, **_kw):
                yield mc

        async def send(*, text, radio_manager, **_kw):
            eng.radio_name = lambda: name  # renamed after the split
            async with radio_manager.radio_operation("send") as m:
                tried.append(text)
                await m.commands.send_chan_msg(chan=0, msg=text, timestamp=1)

        monkeypatch.setattr(radio_runtime, "radio_runtime", Inner())
        monkeypatch.setattr(message_send, "send_channel_message_to_channel", send)
        text = "x" * (engine.MAX_PAYLOAD_BYTES - len("Base: "))
        if sent:
            await eng._core_send(chan("ping"), text)
        else:
            with pytest.raises(engine.SendBlocked):
                await eng._core_send(chan("ping"), text)
        assert len(cmds.calls) == (1 if sent else 0), tried

    async def test_core_channel_switched_off_before_send_keeps_db_clean(self, bot_db):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from app.othex.bot.engine import GatedRadio, SendBlocked
        from app.repository import MessageRepository
        from app.services import message_send

        eng, _, _ = make_engine(on_settings())
        ctx = chan("ping")
        cmds = FakeCommands()
        mc = SimpleNamespace(commands=cmds, self_info={"name": "Base", "public_key": BOB})

        class Inner:
            path_hash_mode = 0
            path_hash_mode_supported = False
            firmware_ver_code = 0

            @asynccontextmanager
            async def radio_operation(self, name, **kw):
                yield mc

            def plan_channel_send_slot(self, key, preferred_slot=0):
                # after the outgoing row was stored: the command is switched off
                eng.settings = eng.settings.model_copy(update={"commands": {"ping": False}})
                return 0, False, None

            def invalidate_cached_channel_slot(self, key):
                pass

        channel = SimpleNamespace(
            name="#test", flood_scope_override=None, path_hash_mode_override=None
        )
        with pytest.raises(SendBlocked):
            await message_send.send_channel_message_to_channel(
                channel=channel,
                channel_key_upper=CHAN,
                key_bytes=bytes.fromhex(CHAN),
                text="pong",
                radio_manager=GatedRadio(Inner(), lambda: eng.gate_now(ctx)),
                broadcast_fn=lambda *a, **k: None,
                error_broadcast_fn=lambda *a, **k: None,
                now_fn=lambda: 1_700_000_000,
                temp_radio_slot=0,
                message_repository=MessageRepository,
            )
        assert cmds.calls == []
        async with bot_db.readonly() as conn:
            async with conn.execute("SELECT COUNT(*) FROM messages") as cur:
                assert (await cur.fetchone())[0] == 0
        assert message_send._pending_outgoing_timestamp_reservations == {}


# Settings read-modify-save is one step
@pytest.mark.asyncio
class TestSettingsSerialized:
    async def test_concurrent_save_cannot_undo_a_switch_off(self, bot_db, monkeypatch):
        import asyncio

        from app.othex.bot import router as bot_router

        eng, _, _ = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        real_save = store.save_settings
        first_save_started = asyncio.Event()
        release_first = asyncio.Event()
        calls = {"n": 0}

        async def slow_save(settings):
            calls["n"] += 1
            if calls["n"] == 1:
                first_save_started.set()
                await release_first.wait()
            await real_save(settings)

        monkeypatch.setattr(store, "save_settings", slow_save)
        edit = asyncio.create_task(bot_router.patch_settings({"weather_units": "metric"}))
        await asyncio.wait_for(first_save_started.wait(), 2)
        off = asyncio.create_task(bot_router.patch_settings({"enabled": False}))
        for _ in range(5):
            await asyncio.sleep(0)
        release_first.set()
        await asyncio.gather(edit, off)
        assert eng.settings.enabled is False and eng.settings.weather_units == "metric"
        loaded = await store.load_settings()
        assert loaded.enabled is False and loaded.weather_units == "metric"

    async def test_private_channel_generation_cannot_undo_a_switch_off(self, bot_db, monkeypatch):
        import asyncio

        from app.othex.bot import router as bot_router
        from app.repository import ChannelRepository

        eng, _, _ = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        started = asyncio.Event()
        go = asyncio.Event()

        async def slow_upsert(**kw):
            started.set()
            await go.wait()

        monkeypatch.setattr(ChannelRepository, "upsert", staticmethod(slow_upsert))
        gen = asyncio.create_task(bot_router.generate_private_channel(None))
        await asyncio.wait_for(started.wait(), 2)
        off = asyncio.create_task(bot_router.patch_settings({"enabled": False}))
        for _ in range(5):
            await asyncio.sleep(0)
        go.set()
        await asyncio.gather(gen, off)
        assert eng.settings.enabled is False and eng.settings.private_channel.key_hex


# Admins are full keys (exact); allow and ban entries >= 12 hex
class TestKeyRules:
    def test_admin_must_be_full_key(self):
        with pytest.raises(ValueError):
            BotSettings(admins=[BOB[:8]])
        with pytest.raises(ValueError):
            BotSettings(admins=[BOB[:63]])
        assert BotSettings(admins=[BOB.upper()]).admins == [BOB]

    def test_allow_and_ban_need_twelve_hex(self):
        for field in ("dm_allow", "ban_keys"):
            with pytest.raises(ValueError):
                BotSettings(**{field: ["ee"]})
            with pytest.raises(ValueError):
                BotSettings(**{field: [EVE[:11]]})
            with pytest.raises(ValueError):
                BotSettings(**{field: [EVE + "e"]})
            assert getattr(BotSettings(**{field: [EVE[:12]]}), field) == [EVE[:12]]

    def test_admin_match_is_exact(self):
        s = BotSettings(admins=[BOB])
        assert policy.is_admin(s, dm("ping", key=BOB))
        assert not policy.is_admin(s, dm("ping", key=BOB[:12]))
        assert not policy.is_admin(s, dm("ping", key=BOB[:62] + "ff"))

    @pytest.mark.asyncio
    async def test_old_short_entries_are_dropped_on_load(self, bot_db, caplog):
        blob = on_settings().model_dump()
        blob.update(admins=["b0b0", BOB], dm_allow=["ee", ADA], ban_keys=["e", "zz" * 8, EVE])
        async with bot_db.tx() as conn:
            await store._ensure(conn)
            async with conn.execute(
                "INSERT INTO othex_bot_settings (id, data, updated_at) VALUES (1, ?, 0)",
                (json.dumps(blob),),
            ):
                pass
        with caplog.at_level("WARNING"):
            loaded = await store.load_settings()
        assert loaded.enabled is True  # the rest of the settings survive
        assert loaded.admins == [BOB] and loaded.dm_allow == [ADA] and loaded.ban_keys == [EVE]
        assert sum("dropped saved" in r.getMessage() for r in caplog.records) == 4

    @pytest.mark.asyncio
    async def test_patch_refuses_short_admin(self, bot_db, monkeypatch):
        from fastapi import HTTPException

        from app.othex.bot import router as bot_router

        eng, _, _ = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        with pytest.raises(HTTPException) as err:
            await bot_router.patch_settings({"admins": [BOB[:8]]})
        assert err.value.status_code == 400 and "64" in err.value.detail
        assert eng.settings.admins == []


# The reply gaps hold at transmit time too
@pytest.mark.asyncio
class TestReplyGapAtSend:
    async def test_slow_reply_waits_for_the_global_gap(self, bot_db):
        import asyncio

        s = on_settings(
            commands={"ask": True},
            limits={
                "global_seconds": 10,
                "per_user_seconds": 0,
                "per_channel_seconds": 0,
                "cooldown_queue_seconds": 0,
                "tx_delay_ms": 0,
                "tx_spacing_seconds": 0,
            },
        )
        eng, clock, _ = make_engine(s)
        times: list[tuple[str, float]] = []

        async def timed_send(ctx, text):
            times.append((ctx.sender_name, clock.t))

        eng.send = timed_send
        started, go = asyncio.Event(), asyncio.Event()

        class LateLlm:
            async def ask(self, q, **kw):
                from app.othex.bot.llm import LlmResult

                started.set()
                await go.wait()
                clock.t = 1012.0  # the LLM took 12 s
                return LlmResult(ok=True, text="42", tokens_in=1, tokens_out=1)

        eng.llm = LateLlm()
        slow = asyncio.create_task(eng.process(chan("ask why?", sender="Ada")))  # at t=1000
        await asyncio.wait_for(started.wait(), 2)
        clock.t = 1010.0  # 10 s later: the global gap admits Bob's ping
        assert (await eng.process(chan("ping", sender="Bob"))).decision == policy.REPLIED
        go.set()
        assert (await slow).decision == policy.REPLIED
        assert times[0] == ("Bob", 1010.0)
        assert times[1][0] == "Ada" and times[1][1] - times[0][1] >= 10

    async def test_per_user_gap_and_admin_exemption(self, bot_db):
        s = on_settings(
            admins=[BOB],
            dm_allow=[ADA, BOB],
            limits={**NO_GAPS, "per_user_seconds": 30, "tx_delay_ms": 0, "tx_spacing_seconds": 0},
        )
        eng, clock, _ = make_engine(s)
        eng._note_reply_tx(dm("ping"), clock.t)  # Ada's last reply just went out
        eng._note_reply_tx(dm("ping", key=BOB), clock.t)
        n, _ = await eng._send_parts(dm("ping"), ["pong"])
        assert n == 1 and clock.sleeps == [30.0]
        n, _ = await eng._send_parts(dm("ping", key=BOB, sender="Bob"), ["pong"])
        assert n == 1 and clock.sleeps == [30.0]  # admin: no per-user wait


# Both LLM counters in one transaction, cancel-safe reservation
@pytest.mark.asyncio
class TestLlmReservation:
    async def test_counters_change_together_or_not_at_all(self, bot_db):
        with pytest.raises(Exception):  # noqa: B017 - the second row cannot be bound
            await store.add_llm_calls("2026-12-20", [store.GLOBAL, object()], 1)
        assert await store.llm_calls_on("2026-12-20", store.GLOBAL) == 0
        await store.add_llm_calls("2026-12-20", [store.GLOBAL, "user:x"], 1)
        assert await store.llm_calls_on("2026-12-20", store.GLOBAL) == 1
        assert await store.llm_calls_on("2026-12-20", "user:x") == 1

    async def test_cancel_during_reservation_gives_everything_back(self, bot_db, monkeypatch):
        import asyncio

        s = on_settings(commands={"ask": True}, limits={"cooldown_queue_seconds": 5})
        eng, clock, sent = make_engine(s)
        eng.llm = SlowLlm()
        eng.rate.last_global = clock.t - 7  # 3 s left: this ask is queued
        prev_global = eng.rate.last_global
        real = store.add_llm_calls
        writing, finish, written = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def slow_write(day, subjects, n):
            if n == 1:
                writing.set()
                await finish.wait()
            await real(day, subjects, n)
            if n == 1:
                written.set()

        monkeypatch.setattr(store, "add_llm_calls", slow_write)
        task = asyncio.create_task(eng.process(chan("ask why?")))
        await asyncio.wait_for(writing.wait(), 2)
        assert eng.rate.queued_users  # the queue place is held during the write
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        finish.set()
        await asyncio.wait_for(written.wait(), 2)
        for _ in range(5):
            await asyncio.sleep(0)
        assert eng._bg_tasks  # the give-back starts once the write is known
        await asyncio.gather(*eng._bg_tasks)
        day = eng.day(s)
        assert await store.llm_calls_on(day, store.GLOBAL) == 0
        assert await store.llm_calls_on(day, f"user:{chan('x').user_id}") == 0
        assert eng.rate.queued_users == set()
        assert eng.rate.last_global == prev_global
        assert eng.llm.calls == 0 and sent == []


# A reply that fails or is cancelled before sending gives back its slot + LLM call
@pytest.mark.asyncio
class TestBuildReplyFailure:
    async def test_build_reply_error_releases_slot_and_llm(self, bot_db):
        s = on_settings(commands={"ask": True})
        eng, _, sent = make_engine(s)

        class BrokenLlm:
            async def ask(self, q, **kw):
                raise RuntimeError("boom")

        eng.llm = BrokenLlm()
        with pytest.raises(RuntimeError):
            await eng.process(chan("ask why?"))
        assert eng.rate.last_global is None and eng.rate.user_slots == {}
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 0
        assert eng.log[-1]["decision"] == policy.ERROR and sent == []

    async def test_cancel_while_building_releases_slot_and_llm(self, bot_db):
        import asyncio

        s = on_settings(commands={"ask": True})
        eng, _, sent = make_engine(s)
        started = asyncio.Event()

        class HangingLlm:
            async def ask(self, q, **kw):
                started.set()
                await asyncio.Event().wait()

        eng.llm = HangingLlm()
        task = asyncio.create_task(eng.process(dm("ask why?")))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert eng.rate.last_global is None
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 0
        assert await store.llm_calls_on(eng.day(s), f"user:{dm('x').user_id}") == 0
        assert sent == []

    async def test_console_llm_error_is_given_back(self, bot_db, monkeypatch):
        from app.othex.bot import router as bot_router

        s = on_settings(commands={"ask": True}, limits={**NO_GAPS, "llm_global_daily": 1})
        eng, _, _ = make_engine(s)

        class BrokenLlm:
            async def ask(self, q, **kw):
                raise RuntimeError("boom")

        eng.llm = BrokenLlm()
        monkeypatch.setattr(bot_router, "engine", eng)
        with pytest.raises(RuntimeError):
            await bot_router.test_console(
                bot_router.TestRequest(text="ask why?", sender_key=ADA, use_llm=True)
            )
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 0


# One deadline for request + retry; malformed answers fail softly
@pytest.mark.asyncio
class TestLlmDeadlineAndShape:
    async def test_retry_counts_toward_one_deadline(self, tmp_path):
        import asyncio
        import time

        f = tmp_path / "k"
        f.write_text("k")
        calls = []

        async def handler(request):
            calls.append(json.loads(request.content))
            await asyncio.sleep(0.25)
            if len(calls) == 1:
                return httpx.Response(400, json={"error": "thinking"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "late"}}]})

        start = time.monotonic()
        res = await LlmClient(transport=httpx.MockTransport(handler)).ask(
            "q",
            base_url="https://x/v1",
            model="m",
            key_file=str(f),
            timeout=0.4,
            disable_thinking=True,
        )
        assert not res.ok and res.error == "timeout"
        assert len(calls) == 2 and time.monotonic() - start < 0.6

    @pytest.mark.parametrize(
        "payload",
        [
            [1, 2, 3],
            {"choices": "nope"},
            {"choices": [{"message": "text"}]},
            {"choices": [{"message": {"content": ["x"]}}]},
            {"choices": [{"message": {"content": "hi"}}], "usage": "lots"},
            {"choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": "9"}},
            {"choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": -1}},
            {"choices": [{"message": {"content": "hi"}}], "usage": {"completion_tokens": 1e30}},
            {"choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": {}}},
        ],
    )
    async def test_malformed_answer_fails_softly(self, tmp_path, payload):
        f = tmp_path / "k"
        f.write_text("k")
        res = await LlmClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload))
        ).ask("q", base_url="https://x/v1", model="m", key_file=str(f))
        assert not res.ok and res.error == "bad response"
        assert (res.tokens_in, res.tokens_out) == (0, 0)

    async def test_engine_refunds_a_malformed_answer(self, bot_db, tmp_path, monkeypatch):
        f = tmp_path / "k"
        f.write_text("k")
        f.chmod(0o600)
        monkeypatch.setenv(KEY_FILE_ENV, str(f))
        s = on_settings(commands={"ask": True})
        eng, _, sent = make_engine(s)
        eng.llm = LlmClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json={"choices": [], "usage": {"prompt_tokens": "x"}})
            )
        )
        out = await eng.process(chan("ask why?"))
        assert (
            out.decision == policy.REPLIED
            and sent[0][1] == "@[Ada] bot: busy, ask again in a minute"
        )
        assert out.llm["error"] == "bad response"
        assert await store.llm_calls_on(eng.day(s), store.GLOBAL) == 0
