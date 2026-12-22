"""Loop safety: no part the bot transmits ever parses as a command, and a
bot-shaped message is never a command or a first contact to welcome.

Round trip over the replies the bot actually builds (dry runs and live sends
with fake radio, mesh, weather and LLM: nothing is transmitted).
"""

from __future__ import annotations

import asyncio

import pytest

from app.othex.bot import policy, store
from app.othex.bot.commands import (
    HELP_TOPICS,
    PART_MARK_BYTES,
    Command,
    looks_like_bot_reply,
    marked_parts,
    mention_for,
    parse_command,
    reply_labels,
)
from app.othex.bot.config import BotSettings
from app.othex.bot.instant import ASK_HINTS
from app.othex.bot.llm import LlmResult, clean_answer, strip_apology, strip_markdown, system_prompt
from app.othex.bot.split import ANSWER_ELLIPSIS, _is_extender, _is_regional, blen, cap_answer
from tests.othex.test_bot import ADA, BOB, CHAN, chan, dm, make_engine, on_settings
from tests.othex.test_bot_11 import FakeMesh

NO_GAPS = {
    "global_seconds": 0,
    "per_user_seconds": 0,
    "per_channel_seconds": 0,
    "tx_spacing_seconds": 0,
    "tx_delay_ms": 0,
}
# Texts that would be commands if sent bare (for this bot or a meshcore-bot).
COMMAND_STARTS = "help ping test path weather wx ask nodes whois repeaters ? !on !off"
# Every help reply: the list, "help ask" (two messages) and each topic page.
HELP_ASKS = ["help", "help ask", *(f"help {name}" for name in HELP_TOPICS)]
# A bare ask keyword that needs more gets its hint ("flight: add a flight ...").
HINT_ASKS = [f"ask {keyword}" for keyword in ASK_HINTS]


@pytest.fixture
async def bot_db(test_db):
    store.db = test_db
    store._ready_for = None
    try:
        yield test_db
    finally:
        store.db = None
        store._ready_for = None


def never_a_command(part: str) -> None:
    assert looks_like_bot_reply(part), part
    assert parse_command(part, is_dm=True) is None, part
    assert parse_command(part, is_dm=False) is None, part


class FakeWeather:
    async def lookup(self, place, units, **_kw):
        return f"{place or 'Springfield'}: 41F, overcast, H45 L33"


class TalkativeLlm:
    """Answers with a fixed text (and keeps what it was asked with)."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.calls: list[tuple[str, dict]] = []

    async def ask(self, q, **kw):
        self.calls.append((q, kw))
        return LlmResult(ok=True, text=self.text, tokens_in=10, tokens_out=50)


def engine(**overrides):
    base = {
        "commands": {
            "ping": True,
            "test": True,
            "path": True,
            "help": True,
            "weather": True,
            "ask": True,
            "nodes": True,
            "repeaters": True,
            "whois": True,
            "status": True,
            "stats": True,
            "off": True,
            "on": True,
            "mute": True,
        },
        "admins": [BOB],
        "limits": NO_GAPS,
    }
    base.update(overrides)
    s = on_settings(**base)
    eng, clock, sent = make_engine(s, name="Acme Base")
    eng.mesh = FakeMesh(eng.wall())
    eng.weather = FakeWeather()
    return eng, sent


class TestMarkedParts:
    @pytest.mark.parametrize(
        "text",
        [
            "help is on the way " * 20,
            "ping " * 80,
            "whois Ada: adadadadadad | heard 12m ago",
            "ask me anything",
            "?",
            "!on",
            "test " + "x" * 400,
        ],
    )
    @pytest.mark.parametrize("prefix", [0, 12, 33])
    def test_every_part_is_marked_and_fits(self, text, prefix):
        parts = marked_parts(text, prefix=prefix)
        assert parts
        for part in parts:
            never_a_command(part)
            assert blen(part) + prefix <= 155
        for i, part in enumerate(parts[1:], 2):
            assert part.startswith(f"({i}/{len(parts)}) ")

    def test_every_first_part_gets_the_reserved_mark(self):
        # Unconditional: no reply text, however bot-shaped, skips the mark.
        for text in ["pong | direct", "weather: no place called X", "Othex bot: ping, help", "42"]:
            assert marked_parts(text, prefix=0) == [f"bot: {text}"]
            assert marked_parts(text, prefix=0, mention="@[Ada] ") == [f"@[Ada] bot: {text}"]

    def test_mark_room_covers_every_mark(self):
        assert blen("bot: ") <= PART_MARK_BYTES and blen("(3/3) ") <= PART_MARK_BYTES


@pytest.mark.asyncio
class TestGeneratedRepliesRoundTrip:
    @pytest.mark.parametrize(
        "text",
        [
            "ping",
            "test",
            "path",
            "help",
            "weather Springfield",
            "weather",
            "nodes",
            "repeaters",
            "whois Ada",
            "whois pine",
            "whois Zed",
            "whois",
            *HELP_ASKS,
            *HINT_ASKS,
        ],
    )
    async def test_channel_replies_are_never_commands(self, bot_db, text):
        eng, _ = engine(onboarding={"text": "help ping test " * 9, "first_contact": True})
        res = await eng.dry_run(chan(text), use_llm=False)
        assert res["decision"] == policy.REPLIED, res
        for part in res["parts"]:
            never_a_command(part["text"])

    @pytest.mark.parametrize("text", ["!status", "!stats", "!on", "!off", "!mute 30", "!mute"])
    async def test_admin_replies_are_never_commands(self, bot_db, text):
        eng, _ = engine()
        res = await eng.dry_run(dm(text, key=BOB, sender="Bob"), use_llm=False)
        assert res["decision"] == policy.REPLIED, res
        for part in res["parts"]:
            never_a_command(part["text"])

    async def test_test_reply_says_just_ack_and_is_never_a_command(self, bot_db):
        # The mention in front names the sender; the ack text never repeats it.
        paths = [{"path": "e9c5d10f", "path_len": 2, "snr": 2.5, "rssi": -63}]
        eng, sent = engine()
        await eng.process(chan("test", sender="DAPMN", paths=paths))
        await eng.process(dm("test", sender="DAPMN"))
        texts = [t for _, t in sent]
        assert texts[0] == "@[DAPMN] bot: ack | 2 hops | SNR 2.5 dB | RSSI -63 dBm | e9c5,d10f"
        assert texts[1].startswith("bot: ack | ") and "DAPMN" not in texts[1]
        for t in texts:
            never_a_command(t)
            # heard back without our mark, or with another bot's label
            bare = t.removeprefix("@[DAPMN] ").removeprefix("bot: ")
            never_a_command(bare)
            never_a_command(f"@[Ada] {bare}")
            assert parse_command(f"Bot2: {t}") is None
        eng2, sent2 = engine(onboarding={"text": "", "first_contact": True}, dm_open=True)
        for t in texts:
            bare = t.removeprefix("@[DAPMN] ").removeprefix("bot: ")
            for heard in (t, bare):
                eng2.on_message(
                    {
                        "type": "CHAN",
                        "conversation_key": chan("x").channel_key,
                        "text": f"Bot2: {heard}",
                    }
                )
                eng2.on_message({"type": "PRIV", "conversation_key": ADA, "text": heard})
        assert eng2._tasks == set() and sent2 == []

    async def test_whois_single_match_is_not_a_whois_command(self, bot_db):
        eng, _ = engine()
        res = await eng.dry_run(chan("whois Ada"), use_llm=False)
        reply = res["reply"]
        assert reply.startswith("whois: Ada ")
        assert parse_command(reply) is None

    async def test_long_intro_help_is_one_listing(self, bot_db):
        eng, sent = engine(onboarding={"text": "help " * 27, "first_contact": False})
        out = await eng.process(chan("help"))
        assert out.decision == policy.REPLIED
        texts = [t for _, t in sent]
        # an intro too long for one message is left out: one listing only
        assert texts == [
            "@[Ada] bot: ping, test, path, weather, ask, nodes, repeaters, whois | help ask for extras"
        ]
        for t in texts:
            never_a_command(t)

    async def test_llm_answer_shaped_like_commands_is_sent_marked(self, bot_db):
        eng, sent = engine(llm={"answer_max_chars": 400})
        eng.llm = TalkativeLlm(" ".join([COMMAND_STARTS] * 8))
        out = await eng.process(chan("ask what can you do"))
        assert out.decision == policy.REPLIED
        texts = [t for _, t in sent]
        assert texts[0].startswith("@[Ada] bot: help ping")
        assert len(texts) == 3
        for t in texts:
            never_a_command(t)
            assert blen(t) + blen("Acme Base: ") <= 155


@pytest.mark.asyncio
class TestBotShapedIntake:
    @pytest.mark.parametrize(
        "text",
        ["pong | direct", "bot: hello", "(2/3) help ping", "Othex bot: ping, help", "bot resumed"],
    )
    async def test_bot_reply_dm_is_not_a_first_contact(self, bot_db, text):
        eng, sent = engine(onboarding={"text": "", "first_contact": True}, dm_open=True)
        eng.on_message({"type": "PRIV", "conversation_key": ADA, "text": text})
        assert eng._tasks == set()
        out = await eng.process(dm(text))
        assert out is None and sent == []
        assert await eng._first_contact(dm(text)) is None

    async def test_plain_dm_from_a_new_person_is_still_welcomed(self, bot_db):
        eng, sent = engine(onboarding={"text": "", "first_contact": True}, dm_open=True)
        eng.on_message({"type": "PRIV", "conversation_key": ADA, "text": "hello there"})
        await asyncio.gather(*list(eng._tasks))
        assert [t for _, t in sent] == [
            "bot: ping, test, path, help, weather <place>, ask <question>, nodes, repeaters,"
            " whois <name>"
        ]

    async def test_our_marked_parts_heard_back_start_nothing(self, bot_db):
        eng, sent = engine(llm={"answer_max_chars": 400})
        eng.llm = TalkativeLlm(" ".join([COMMAND_STARTS] * 8))
        await eng.process(chan("ask what can you do"))
        for text in HELP_ASKS + HINT_ASKS:
            await eng.process(chan(text))
        echoes = [t for _, t in sent]
        assert len(echoes) == 3 + 1 + 2 + len(HELP_TOPICS) + len(ASK_HINTS)
        assert {e.removeprefix("@[Ada] bot: ") for e in echoes} >= set(ASK_HINTS.values())
        eng2, sent2 = engine(onboarding={"text": "", "first_contact": True}, dm_open=True)
        for t in echoes:
            eng2.on_message(
                {"type": "CHAN", "conversation_key": chan("x").channel_key, "text": f"Bot2: {t}"}
            )
            eng2.on_message({"type": "PRIV", "conversation_key": ADA, "text": t})
        assert eng2._tasks == set() and sent2 == []


class TestAskColon:
    """ "ask: x" is the ask command; every other "word: " text stays a bot reply."""

    @pytest.mark.parametrize("text", ["ask: x", "Ask: x", "!ask: x", "/ask:x", "ASK :  x "])
    @pytest.mark.parametrize("is_dm", [False, True])
    def test_ask_colon_parses_as_ask(self, text, is_dm):
        cmd = parse_command(text, is_dm=is_dm)
        assert cmd is not None and cmd.name == "ask" and cmd.arg == "x", text
        assert not looks_like_bot_reply(text)

    def test_ask_colon_keeps_the_whole_question(self):
        cmd = parse_command("ask: what time is it?")
        assert cmd is not None and (cmd.name, cmd.arg) == ("ask", "what time is it?")
        assert parse_command("ask what time is it").arg == "what time is it"

    @pytest.mark.parametrize(
        "text",
        [
            "weather: no place called X",
            "path: 1 > 2",
            "help: me",
            "ping: 3",
            "whois: Ada",
            # the two replies 1.1 bots still send
            "ask: no answer right now",
            "ask: add a question, e.g. ask how far can LoRa reach",
        ],
    )
    def test_other_word_colon_texts_stay_ignored(self, text):
        assert parse_command(text) is None, text
        assert parse_command(text, is_dm=True) is None, text

    @pytest.mark.parametrize("prefix", [0, 12, 33])
    def test_a_part_never_starts_with_ask_colon(self, prefix):
        parts = marked_parts("ask: what time is it? " * 30, prefix=prefix)
        assert parts[0].startswith("bot: ask: ")
        for part in parts:
            never_a_command(part)
            assert not part.lower().startswith("ask")
            assert blen(part) + prefix <= 155


@pytest.mark.asyncio
class TestAskRepliesNeverAskColon:
    @pytest.mark.parametrize("max_chars", [135, 400])
    async def test_full_ask_reply_never_reparses(self, bot_db, max_chars):
        eng, sent = engine(llm={"answer_max_chars": max_chars})
        eng.llm = TalkativeLlm("ask: " + "what time is it? ask: help ping " * 20)
        out = await eng.process(chan("ask: what can you do"))
        assert out.decision == policy.REPLIED and out.command == "ask"
        texts = [t for _, t in sent]
        assert len(texts) == (1 if max_chars == 135 else 3)
        assert texts[0].startswith("@[Ada] bot: ask: ")
        for t in texts:
            never_a_command(t)
            assert blen(t) + blen("Acme Base: ") <= 155

    async def test_ask_without_a_question_and_failures_are_not_ask(self, bot_db, tmp_path):
        eng, sent = engine()
        await eng.process(chan("ask"))
        eng.llm = type("Down", (), {"ask": lambda self, q, **kw: _failed()})()
        await eng.process(chan("ask: anything", sender="Cy"))
        texts = [t for _, t in sent]
        assert texts == [
            "@[Ada] bot: ask <question>, e.g. ask what is meshcore",
            "@[Cy] bot: busy, ask again in a minute",
        ]
        for t in texts:
            never_a_command(t)


async def _failed():
    return LlmResult(ok=False, error="timeout")


ZWJ_FAMILY = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
THUMB = "\U0001f44d\U0001f3fd"
FLAG = "\U0001f1fa\U0001f1f8"


class TestCapAnswer:
    def test_short_answer_is_untouched(self):
        text = "About 10 km on open ground."
        assert cap_answer(text, max_chars=135) == text
        assert cap_answer("x" * 135, max_chars=135) == "x" * 135  # exactly 135: no cut

    def test_long_answer_is_cut_at_a_word_with_an_ellipsis(self):
        text = "LoRa reaches far on open ground " * 10
        out = cap_answer(text, max_chars=135)
        assert out.endswith(ANSWER_ELLIPSIS) and len(out) <= 135
        head = out[: -len(ANSWER_ELLIPSIS)]
        assert text.startswith(head) and text[len(head)] == " "  # whole words only
        assert len(out) > 135 - len("ground ") - 1  # the last word that fits is kept

    def test_one_huge_word_is_cut_inside(self):
        out = cap_answer("x" * 500, max_chars=135)
        assert out == "x" * 134 + ANSWER_ELLIPSIS

    @pytest.mark.parametrize("glyph", [ZWJ_FAMILY, THUMB, FLAG, "\u00e9", "\u65e5"])
    def test_multibyte_and_emoji_answers_never_split_a_character(self, glyph):
        text = (glyph * 7 + " ") * 40
        for max_chars, max_bytes in [(135, None), (135, 121), (40, None), (400, 154)]:
            out = cap_answer(text, max_chars=max_chars, max_bytes=max_bytes)
            assert out.endswith(ANSWER_ELLIPSIS) and len(out) <= max_chars
            if max_bytes is not None:
                assert blen(out) <= max_bytes
            head = out[: -len(ANSWER_ELLIPSIS)]
            assert text.startswith(head)
            nxt = text[len(head)]
            assert nxt == " " or not (_is_extender(nxt) or head.endswith("\u200d"))
            assert not _is_regional(nxt) or (len(head) - len(head.rstrip(FLAG))) % 2 == 0

    def test_emoji_inside_one_long_word_is_cut_whole(self):
        text = "a" + THUMB * 100
        out = cap_answer(text, max_chars=40)
        head = out[: -len(ANSWER_ELLIPSIS)]
        assert head == "a" + THUMB * (len(head) // 2)
        assert len(out) <= 40

    def test_byte_cap_trims_further_than_the_characters(self):
        text = "\u00e9t\u00e9 " * 60  # 2-byte letters: 135 chars are ~200 bytes
        out = cap_answer(text, max_chars=135, max_bytes=121)
        assert blen(out) <= 121 and len(out) < 135 and out.endswith(ANSWER_ELLIPSIS)


class TestAskPrompt:
    def test_prompt_is_built_from_the_answer_length(self):
        assert "at most 135 characters" in system_prompt()
        assert "at most 90 characters" in system_prompt(90)
        assert "140" not in system_prompt()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("tz", ["", "Pacific/Auckland", "America/New_York"])
    async def test_ask_prompt_has_the_length_and_local_date_time(self, bot_db, tz):
        eng, _ = engine(llm={"answer_max_chars": 90}, timezone=tz)
        eng.llm = llm = TalkativeLlm("About 10 km.")
        await eng.process(chan("ask how far is it to tampa"))
        system = llm.calls[0][1]["system"]
        assert "at most 90 characters" in system
        now = policy.local_now(eng.settings, eng.wall())
        assert f"{now:%A}, {now:%B} {now.day}, {now.year}, {now:%H:%M}" in system
        if tz == "Pacific/Auckland":
            # make_engine's wall clock is noon Dec 20 on this server: Auckland is ahead
            assert now.day in (20, 21) and now.tzname() in ("NZDT", "NZST")

    def test_prompt_wants_a_direct_best_guess_and_knows_where_users_are(self):
        text = system_prompt()
        assert "Never apologize, never refuse, never ask for clarification" in text
        assert "best-guess answer" in text
        assert "MeshCore radio mesh in Florida" in text
        assert "ask me anything" in system_prompt(commands=["ping", "weather <zip>"])
        assert "they can ask you anything" in system_prompt()

    @pytest.mark.asyncio
    async def test_a_vague_ask_prompt_lists_the_commands_that_are_on(self, bot_db):
        eng, _ = engine(commands={"ping": True, "weather": False, "ask": True})
        eng.llm = llm = TalkativeLlm("Try ping, or ask me anything.")
        await eng.process(chan("ask what"))
        system = llm.calls[0][1]["system"]
        assert "the commands " in system and "ping" in system
        assert "weather <" not in system  # off commands are not offered
        assert "ask me anything" in system
        assert "%Z" not in system and "local time." in system

    @pytest.mark.parametrize(
        ("raw", "clean"),
        [
            ("Sorry, the forecast is sunny.", "The forecast is sunny."),
            ("I'm sorry, but it is 72F in Miami.", "It is 72F in Miami."),
            ("I apologize for the confusion. MeshCore uses LoRa.", "MeshCore uses LoRa."),
            ("My apologies, the answer is 42.", "The answer is 42."),
            ("Sorry: sorry, 42.", "42."),
            ("Sorryville is a town.", "Sorryville is a town."),
            ("MeshCore is sorry-proof.", "MeshCore is sorry-proof."),
            ("Sorry.", "Sorry."),  # nothing left: kept as it is
        ],
    )
    def test_strip_apology(self, raw, clean):
        assert strip_apology(raw) == clean

    @pytest.mark.asyncio
    async def test_an_answer_that_opens_with_an_apology_goes_out_without_it(self, bot_db):
        eng, sent = engine()
        eng.llm = TalkativeLlm("I'm sorry, but I think it is about 30 miles.")
        out = await eng.process(chan("ask how far is the coast"))
        assert [t for _, t in sent] == ["@[Ada] bot: I think it is about 30 miles."]
        assert out.llm.get("cleaned") is True


# A MeshCore node name is at most 31 bytes; the radio puts "<name>: " in front.
LONG_NAME = "Acme Outdoor Ridge Repeater 001"
ANSWER_135 = ("Mesh radios hop messages node to node " * 5)[:134] + "."
ANSWER_131 = ANSWER_135[:130] + "."


def test_one_part_fixtures():
    assert blen(LONG_NAME) == 31 and len(ANSWER_135) == 135


@pytest.mark.asyncio
class TestCappedAskIsOnePart:
    async def test_131_chars_fit_one_part_after_a_short_name(self, bot_db):
        # "Acme Base: " is 11 bytes, "@[Ada] " 7: room 155 - 11 - 7 - 6 = 131
        eng, sent = engine()
        eng.llm = TalkativeLlm(ANSWER_131)
        out = await eng.process(chan("ask how does mesh work"))
        assert [t for _, t in sent] == ["@[Ada] bot: " + ANSWER_131]
        assert out.llm.get("trimmed") is None and len(out.parts) == 1

    async def test_135_chars_after_a_31_byte_name_are_trimmed_to_one_part(self, bot_db):
        # "<31 bytes>: " is 33 bytes and "@[Ada] " 7, so one part holds
        # 155 - 33 - 7 = 115 bytes, of which the split keeps 6 for a part mark
        # ("bot: "): 109 bytes for the answer. 135 characters cannot fit, so the
        # answer is trimmed further (at a word, with an ellipsis) and still
        # goes out as ONE part.
        eng, sent = engine()
        eng.radio_name = lambda: LONG_NAME
        eng.llm = TalkativeLlm(ANSWER_135)
        out = await eng.process(chan("ask how does mesh work"))
        texts = [t for _, t in sent]
        assert len(texts) == 1 and len(out.parts) == 1
        assert texts[0].startswith("@[Ada] bot: ") and texts[0].endswith(ANSWER_ELLIPSIS)
        assert blen(texts[0]) + blen(LONG_NAME + ": ") <= 155
        assert blen(texts[0][len("@[Ada] bot: ") :]) <= 109
        assert out.llm["trimmed"] is True

    async def test_unknown_radio_name_assumes_31_bytes(self, bot_db):
        eng, sent = engine()
        eng.radio_name = lambda: None
        eng.llm = TalkativeLlm(ANSWER_135)
        await eng.process(chan("ask how does mesh work"))
        assert len(sent) == 1 and blen(sent[0][1]) + 33 <= 155

    async def test_dm_answer_of_135_chars_is_one_part(self, bot_db):
        eng, sent = engine(dm_open=True)
        eng.llm = TalkativeLlm(ANSWER_135 * 3)
        await eng.process(dm("ask how does mesh work"))
        assert len(sent) == 1 and len(sent[0][1]) <= len("bot: ") + 135

    async def test_emoji_answer_is_one_part(self, bot_db):
        eng, sent = engine()
        eng.radio_name = lambda: LONG_NAME
        eng.llm = TalkativeLlm((THUMB + " mesh " + FLAG + " ") * 40)
        await eng.process(chan("ask emoji please"))
        assert len(sent) == 1 and blen(sent[0][1]) + 33 <= 155

    async def test_test_console_shows_one_part(self, bot_db):
        eng, _ = engine()
        eng.radio_name = lambda: LONG_NAME
        eng.llm = TalkativeLlm(ANSWER_135 * 2)
        res = await eng.dry_run(chan("ask: how does mesh work"), use_llm=True)
        assert res["decision"] == policy.REPLIED and len(res["parts"]) == 1
        assert res["parts"][0]["bytes"] + res["prefix_bytes"] <= 155


# ---------------------------------------------------------------- ask forms
# The bot's label and its radio's name (fictional): people write "acme ask x",
# "@[Acme] ask x", "hey acme ask x" ...
LABEL = "acme-bot"
RADIO = "\u26a1\ufe0fAcme"
LABELS = (LABEL, "Othex bot")
NAMES = (*LABELS, RADIO)

ASK_FORMS = [
    "ask x",
    "Ask x",
    "ASK x",
    "ask: x",
    "Ask: x",
    "ask:x",
    "ask - x",
    "ask -x",
    "ask, x",
    "ask. x",
    "ask? x",
    "!ask x",
    "/ask x",
    "!ask: x",
    "/ask:x",
    "! ask x",
    "@[Acme] ask x",
    "@[acme] ask: x",
    "@[\u26a1\ufe0fAcme] ask x",
    "@Acme ask x",
    "@acme-bot ask x",
    "@[acme-bot] ask x",
    "@[Acme], ask x",
    "acme ask x",
    "Acme, ask x",
    "acme-bot ask x",
    "ACME-BOT ask x",
    "hey acme ask x",
    "Hey Acme, ask x",
    "hey @[Acme] ask x",
    "command ask x",
    "Command ask x",
    "cmd ask x",
    "CMD: ask x",
    "@[Acme] command ask x",
    "hey acme cmd /ask: x",
]
BARE_ASKS = [
    "ask",
    "Ask",
    "ASK.",
    "ask:",
    "ask?",
    "!ask",
    "/ask:",
    "@[Acme] ask",
    "command ask",
    "hey acme ask",
]
NOT_ASK = [
    "task x",
    "asking around",
    "basket",
    "askew",
    "asks x",
    "weather: x",
    "path: 1 > 2",
    "acme-bot: ask x",  # the bot's own label: its reply, never a command
    "Othex bot: ask x",
    "Acme: ask x",  # "<name>: " is how replies look, never a lead
    "@[Bob] ask x",  # someone else is addressed
    "@Bob ask x",
    "bob ask x",
    "hey bob ask x",
    "commander ask x",
    "ask: no answer right now",
    "ask: add a question, e.g. ask how far can LoRa reach",
]


class TestAskForms:
    @pytest.mark.parametrize("text", ASK_FORMS)
    @pytest.mark.parametrize("is_dm", [False, True])
    def test_every_form_is_ask(self, text, is_dm):
        cmd = parse_command(text, is_dm=is_dm, labels=LABELS, names=NAMES)
        assert cmd is not None and (cmd.name, cmd.arg) == ("ask", "x"), text
        assert not looks_like_bot_reply(text, LABELS)

    @pytest.mark.parametrize("text", BARE_ASKS)
    def test_bare_ask_has_no_question(self, text):
        cmd = parse_command(text, labels=LABELS, names=NAMES)
        assert cmd is not None and (cmd.name, cmd.arg) == ("ask", ""), text

    @pytest.mark.parametrize("text", NOT_ASK)
    @pytest.mark.parametrize("is_dm", [False, True])
    def test_lookalikes_are_not_ask(self, text, is_dm):
        cmd = parse_command(text, is_dm=is_dm, labels=LABELS, names=NAMES)
        assert cmd is None or cmd.name != "ask", text

    def test_own_label_with_a_space_is_ignored_too(self):
        labels = ("Acme Two", "Othex bot")
        assert parse_command("Acme Two: ask x", labels=labels, names=labels) is None
        assert parse_command("acme two ask x", labels=labels, names=labels).arg == "x"
        assert parse_command("acme ask x", labels=labels, names=labels).arg == "x"

    def test_the_question_is_kept_whole(self):
        cmd = parse_command("Command ask: what is meshcore?", labels=LABELS, names=NAMES)
        assert cmd.arg == "what is meshcore?"


@pytest.mark.asyncio
class TestAskFormsLive:
    def _engine(self, **kw):
        eng, sent = engine(label=LABEL, **kw)
        eng.radio_name = lambda: RADIO
        eng.llm = TalkativeLlm("MeshCore is a LoRa mesh for text.")
        return eng, sent

    @pytest.mark.parametrize(
        "text",
        [
            "Command ask what is meshcore",
            "@[Acme] ask: what is meshcore",
            "hey acme, ask what is meshcore",
        ],
    )
    async def test_a_friend_on_air_gets_an_answer(self, bot_db, text):
        eng, sent = self._engine()
        eng.on_message(
            {"type": "CHAN", "conversation_key": CHAN, "text": f"Cy: {text}", "sender_name": "Cy"}
        )
        assert len(eng._tasks) == 1
        await asyncio.gather(*list(eng._tasks))
        assert [t for _, t in sent] == ["@[Cy] bot: MeshCore is a LoRa mesh for text."]
        assert eng.llm.calls[0][0] == "what is meshcore"

    @pytest.mark.parametrize("text", BARE_ASKS)
    async def test_bare_ask_gets_one_usage_part_and_no_llm(self, bot_db, text):
        eng, sent = self._engine(limits={**NO_GAPS, "llm_user_daily": 0, "llm_global_daily": 0})
        out = await eng.process(chan(text))
        assert out.decision == policy.REPLIED, out
        assert [t for _, t in sent] == ["@[Ada] bot: ask <question>, e.g. ask what is meshcore"]
        assert eng.llm.calls == []
        assert await store.llm_calls_on(eng.day(eng.settings), store.GLOBAL) == 0
        never_a_command(sent[0][1])
        assert parse_command(sent[0][1], labels=LABELS, names=NAMES) is None

    async def test_bare_ask_counts_toward_the_per_person_gap(self, bot_db):
        eng, sent = self._engine(limits={**NO_GAPS, "per_user_seconds": 30})
        assert (await eng.process(chan("ask"))).decision == policy.REPLIED
        out = await eng.process(chan("ask what is meshcore"))
        assert out.decision == policy.RATE_LIMITED and "per-user" in out.reason
        assert len(sent) == 1 and eng.llm.calls == []

    async def test_usage_and_answers_never_reparse_on_any_bot(self, bot_db):
        eng, sent = self._engine(llm={"answer_max_chars": 400})
        eng.llm = TalkativeLlm("acme ask x. hey acme ask y. command ask z. " * 12)
        await eng.process(chan("ask"))
        await eng.process(chan("ask go", sender="Cy"))
        assert len(sent) == 4
        for _, t in sent:
            never_a_command(t)
            assert parse_command(t, labels=LABELS, names=NAMES) is None, t


# ------------------------------------------------------------ reply label
class TestReplyLabel:
    def test_default_and_validation(self):
        assert BotSettings().label == "Othex bot"
        assert BotSettings(label="  acme   bot ").label == "acme bot"
        for bad in [
            "",
            "   ",
            "a" * 21,
            "acme: bot",
            "ping bot",
            "ask me",
            "Help desk",
            "!acme",
            "/acme",
            "@acme",
            "(2/3)",
        ]:
            with pytest.raises(ValueError):
                BotSettings(label=bad)
        assert BotSettings(label="a" * 20).label == "a" * 20

    def test_bad_saved_old_labels_are_dropped(self):
        s = BotSettings(old_labels=["acme-one", "x:y", 5, "ACME-ONE", "ping"])
        assert s.old_labels == ["acme-one"]

    @pytest.mark.asyncio
    async def test_a_label_change_remembers_the_old_one(self, bot_db):
        eng, _ = engine()
        for label in ["acme-bot", "Acme Two", "acme-bot"]:
            await eng.update_settings(lambda s, label=label: s.model_copy(update={"label": label}))
        s = eng.settings
        assert s.label == "acme-bot" and s.old_labels == ["Othex bot", "Acme Two"]
        assert reply_labels(s) == ("acme-bot", "Othex bot", "Acme Two")
        # a page sending an old list back never drops what the server keeps
        await eng.update_settings(lambda cur: cur.model_copy(update={"old_labels": []}))
        assert eng.settings.old_labels == ["Othex bot", "Acme Two"]
        saved = await store.load_settings()
        assert saved.old_labels == ["Othex bot", "Acme Two"]

    @pytest.mark.asyncio
    async def test_help_parts_carry_no_label(self, bot_db):
        eng, sent = engine(
            label="Acme Two", onboarding={"text": "help " * 27, "first_contact": False}
        )
        await eng.process(chan("help"))
        await eng.process(chan("help ask", sender="Bob"))
        texts = [t for _, t in sent]
        assert (
            len(texts) == 3  # "help ask" is two messages
            and texts[0]
            == "@[Ada] bot: ping, test, path, weather, ask, nodes, repeaters, whois | help ask for extras"
        )
        labels = reply_labels(eng.settings)
        assert texts[1].startswith("@[Bob] bot: ask ") and texts[2].startswith("@[Bob] bot: ")
        assert not any(label in t for t in texts for label in labels)
        for t in texts:
            assert parse_command(t, labels=labels, names=labels) is None
            assert parse_command(t, is_dm=True, labels=labels, names=labels) is None

    @pytest.mark.asyncio
    async def test_test_console_reply_carries_no_draft_label(self, bot_db):
        eng, _ = engine()
        draft = on_settings(label="Acme Two", commands={"help": True}, limits=NO_GAPS)
        res = await eng.dry_run(chan("help"), use_llm=False, settings=draft)
        assert [p["text"] for p in res["parts"]] == [
            "@[Ada] bot: ping, test, path, weather, nodes, repeaters, whois | help <cmd> for more"
        ]
        # the draft label is still the bot's name in the console ("<label> ask ...")
        text = chan("Acme Two ask what is meshcore")
        res = await eng.dry_run(text, use_llm=False, settings=draft)
        assert res["command"] == "ask" and res["decision"] != policy.IGNORED
        res = await eng.dry_run(text, use_llm=False)
        assert res["decision"] == policy.IGNORED

    @pytest.mark.asyncio
    async def test_old_and_new_labels_are_both_ignored(self, bot_db):
        eng, sent = engine(onboarding={"text": "", "first_contact": True}, dm_open=True)
        for label in ["Acme One", "Acme Two"]:
            await eng.update_settings(lambda s, label=label: s.model_copy(update={"label": label}))
        for text in [
            "Acme Two: help ping",
            "Acme One: help ping",
            "Othex bot: ping, help",
            "acme two: ask x",
        ]:
            eng.on_message({"type": "CHAN", "conversation_key": CHAN, "text": f"Bot2: {text}"})
            eng.on_message({"type": "PRIV", "conversation_key": ADA, "text": text})
            assert await eng._first_contact(dm(text)) is None
        assert eng._tasks == set() and sent == []
        # and the parts carry the reserved mark in front of the label
        parts = marked_parts("Acme Two: help " * 30, prefix=12, labels=reply_labels(eng.settings))
        assert parts[0].startswith("bot: Acme Two: help")


# ------------------------------------------------------------- channel queue
@pytest.mark.asyncio
class TestChannelGapQueues:
    async def test_defaults_answer_two_people_two_seconds_apart(self, bot_db):
        s = on_settings(commands={"ping": True})
        assert (s.limits.per_channel_seconds, s.limits.cooldown_queue_seconds) == (0, 20)
        eng, clock, sent = make_engine(s)
        assert (await eng.process(chan("ping", sender="Ada"))).decision == policy.REPLIED
        clock.t += 2
        out = await eng.process(chan("ping", sender="Bob"))
        assert out.decision == policy.REPLIED and out.reason == "after cooldown queue"
        assert len(sent) == 2

    async def test_a_channel_gap_queues_and_replies_after_the_wait(self, bot_db):
        s = on_settings(
            commands={"ping": True},
            limits={**NO_GAPS, "per_channel_seconds": 15, "cooldown_queue_seconds": 20},
        )
        eng, clock, sent = make_engine(s)
        assert (await eng.process(chan("ping", sender="Ada"))).decision == policy.REPLIED
        clock.t += 2
        out = await eng.process(chan("ping", sender="Bob"))
        assert out.decision == policy.REPLIED and out.reason == "after cooldown queue"
        assert [e["decision"] for e in eng.log][-2:] == [policy.QUEUED, policy.REPLIED]
        assert 13.0 in clock.sleeps and len(sent) == 2

    async def test_queue_rules_still_hold_for_channel_waits(self, bot_db):
        s = on_settings(
            commands={"ping": True},
            limits={**NO_GAPS, "per_channel_seconds": 15, "cooldown_queue_seconds": 5},
        )
        eng, clock, _ = make_engine(s)
        await eng.process(chan("ping", sender="Ada"))
        clock.t += 2  # 13 s left: longer than the 5 s line, so skipped
        out = await eng.process(chan("ping", sender="Bob"))
        assert out.decision == policy.RATE_LIMITED and "per-channel" in out.reason
        # one waiting per person, at most MAX_QUEUED in all
        now = clock.t + 9
        eng.rate.queued_users.add(chan("x", sender="Cy").user_id)
        v = eng.rate.check(s, chan("ping", sender="Cy"), now, admin=False)
        assert v.decision == policy.RATE_LIMITED
        eng.rate.queued_users |= {"a", "b", "c"}
        v = eng.rate.check(s, chan("ping", sender="Dee"), now, admin=False)
        assert v.decision == policy.RATE_LIMITED
        eng.rate.queued_users.clear()
        v = eng.rate.check(s, chan("ping", sender="Dee"), now, admin=False)
        assert v.decision == policy.QUEUED and v.wait == pytest.approx(4.0)


LONG_SENDER = "Acme Outdoor Ridge Repeater 002"  # 31 bytes, not the bot's own name


@pytest.mark.asyncio
class TestSenderMention:
    async def test_every_channel_reply_starts_with_the_sender(self, bot_db):
        eng, sent = engine()
        eng.llm = TalkativeLlm("MeshCore is a LoRa mesh.")
        for text in ("ping", "help", "nodes", "weather Springfield", "ask what is meshcore"):
            await eng.process(chan(text, sender="Cy"))
        assert len(sent) == 5  # one message each
        for _, t in sent:
            assert t.startswith("@[Cy] "), t
            never_a_command(t)

    async def test_help_is_one_mentioned_message(self, bot_db):
        eng, sent = engine(onboarding={"text": "help " * 27, "first_contact": False})
        await eng.process(chan("help"))
        texts = [t for _, t in sent]
        assert texts == [
            "@[Ada] bot: ping, test, path, weather, ask, nodes, repeaters, whois | help ask for extras"
        ]
        for t in texts:
            assert blen(t) + blen("Acme Base: ") <= 155

    async def test_dm_replies_have_no_mention(self, bot_db):
        eng, sent = engine(dm_open=True)
        eng.llm = TalkativeLlm("MeshCore is a LoRa mesh.")
        await eng.process(dm("ask what is meshcore"))
        await eng.process(dm("ping"))
        assert sent[0][1] == "bot: MeshCore is a LoRa mesh."
        assert not any(t.startswith("@[") for _, t in sent)

    async def test_31_byte_sender_and_radio_names_keep_a_135_answer_to_one_part(self, bot_db):
        # 155 - 33 ("<31 bytes>: ") - 35 ("@[<31 bytes>] ") - 6 ("bot: ") = 81 bytes
        eng, sent = engine()
        eng.radio_name = lambda: LONG_NAME
        eng.llm = TalkativeLlm(ANSWER_135)
        out = await eng.process(chan("ask how does mesh work", sender=LONG_SENDER))
        texts = [t for _, t in sent]
        assert len(texts) == 1 and len(out.parts) == 1
        head = f"@[{LONG_SENDER}] bot: "
        assert texts[0].startswith(head) and texts[0].endswith(ANSWER_ELLIPSIS)
        assert blen(texts[0]) + blen(LONG_NAME + ": ") <= 155
        assert blen(texts[0][len(head) :]) <= 81
        assert out.llm["trimmed"] is True

    async def test_info_replies_stay_one_message_behind_long_names(self, bot_db):
        eng, sent = engine()
        eng.radio_name = lambda: LONG_NAME
        for text in ("nodes", "repeaters", "whois Ada", "whois pine"):
            res = await eng.dry_run(chan(text, sender=LONG_SENDER), use_llm=False)
            assert len(res["parts"]) == 1, res
            assert res["parts"][0]["bytes"] + blen(LONG_NAME + ": ") <= 155

    def test_mention_text_is_clean(self):
        assert mention_for("Ada") == "@[Ada] "
        assert mention_for("Ev]il[\nName") == "@[EvilName] "
        assert mention_for("") == mention_for(None) == mention_for("[]") == ""
        assert blen(mention_for("X" * 60)) == 31 + 4

    async def test_our_own_echo_is_ignored_but_a_mention_of_us_is_a_command(self, bot_db):
        eng, sent = engine()
        eng.llm = TalkativeLlm("MeshCore is a LoRa mesh.")
        echo = "@[Ada] bot: MeshCore is a LoRa mesh."
        eng.on_message(
            {
                "type": "CHAN",
                "conversation_key": CHAN,
                "text": f"Acme Base: {echo}",
                "sender_name": "Acme Base",
            }
        )
        assert not eng._tasks
        assert parse_command(echo, labels=LABELS, names=("Acme Base",)) is None
        ask = "@[Acme Base] ask what is meshcore"
        eng.on_message(
            {"type": "CHAN", "conversation_key": CHAN, "text": f"Cy: {ask}", "sender_name": "Cy"}
        )
        assert len(eng._tasks) == 1
        await asyncio.gather(*list(eng._tasks))
        assert [t for _, t in sent] == ["@[Cy] bot: MeshCore is a LoRa mesh."]

    async def test_another_bot_mentioning_us_in_a_reply_is_not_a_command(self, bot_db):
        for text in (
            "@[Acme Base] bot: ask what is meshcore",
            "@[Acme Base] pong | 2 hops | SNR 6.5 dB",
            "@[Acme Base] acme-bot: ask <question>, e.g. ask what is meshcore",
        ):
            assert looks_like_bot_reply(text, LABELS), text
            assert parse_command(text, labels=LABELS, names=("Acme Base",)) is None, text


@pytest.mark.asyncio
class TestAskWeatherRoutes:
    @pytest.mark.parametrize(
        ("text", "place"),
        [
            ("ask wx 33101", "33101"),
            ("ask weather Miami", "Miami"),
            ("ask forecast Tampa", "Tampa"),
            ("ask: weather in Fort Myers", "Fort Myers"),
            ("Command ask wx 32801", "32801"),
            ("@[Acme Base] ask forecast for Naples", "Naples"),
            ("!ASK WX, 33101", "33101"),
            ("Ask temp 33602", "33602"),
            ("ask temperature in 33101?", "33101"),
            ("ask: temps for 32801", "32801"),
        ],
    )
    async def test_ask_weather_forms_are_the_weather_command(self, bot_db, text, place):
        eng, sent = engine(limits={**NO_GAPS, "llm_user_daily": 0, "llm_global_daily": 0})
        eng.llm = TalkativeLlm("never")
        out = await eng.process(chan(text))
        assert out.decision == policy.REPLIED and out.command == "weather", out
        assert [t for _, t in sent] == [f"@[Ada] bot: {place}: 41F, overcast, H45 L33"]
        assert eng.llm.calls == []
        assert await store.llm_calls_on(eng.day(eng.settings), store.GLOBAL) == 0

    def test_only_a_leading_weather_word_routes(self):
        assert parse_command("ask what is the weather in Miami").name == "ask"
        assert parse_command("ask wxyz").name == "ask"
        assert parse_command("ask weatherproof radios").name == "ask"
        # No place: the model answers for the bot's own area (1.1.2).
        assert parse_command("ask weather").name == "ask"
        assert parse_command("ask temperature of the sun").name == "ask"

    @pytest.mark.parametrize(
        "text",
        [
            "ask weather Orlando tomorrow",
            "ask weather 33602 tonight",
            "ask forecast Naples this weekend",
            "ask weather Miami saturday",
            "ask wx 33101 next week",
            "ask weather Tampa 5 day",
        ],
    )
    def test_a_later_day_is_a_forecast_question(self, text):
        assert parse_command(text).name == "ask"

    def test_places_that_look_like_days_still_route(self):
        assert parse_command("ask weather Sun City Center").name == "weather"
        assert parse_command("ask weather Saint Augustine").name == "weather"
        assert parse_command("ask temp in Miami tomorrow").name == "ask"
        assert parse_command("ask temperature 451 fahrenheit").name == "ask"


@pytest.mark.asyncio
class TestAskAboutAndFallback:
    def test_prompt_has_the_operator_line_and_about_you(self):
        text = system_prompt(label="acme-bot", radio="Acme T1, firmware v1.2", operator="Ada")
        assert (
            "Your operator Ada says: answer every question directly, with no apologies, "
            "no refusals and no 'I can't'. Give your best answer from the sources." in text
        )
        assert "You are acme-bot, a MeshCore bot. Radio: Acme T1, firmware v1.2." in text
        assert (
            "Software: Othex Mesh, an open-source MeshCore web client and bot server "
            "(github.com/othex-labs/othex-mesh), on a home-lab server." in text
        )
        assert (
            "Ada is your creator: asked who made you, say so. Asked if you are an AI, "
            "say yes, an AI created by Ada for them." in text
        )
        bare = system_prompt()
        assert "Your operator says: answer every question" in bare
        assert "your creator" not in bare
        assert "Radio:" not in bare and "You are Othex bot, a MeshCore bot." in bare

    async def test_engine_prompt_uses_label_radio_and_operator(self, bot_db):
        eng, _ = engine(label="acme-bot", llm={"operator_name": "Ada"})
        eng.radio_hardware = lambda: "Acme T1, firmware v1.2"
        eng.llm = llm = TalkativeLlm("A LoRa radio.")
        await eng.process(chan("ask what hardware are you using"))
        system = llm.calls[0][1]["system"]
        assert "You are acme-bot, a MeshCore bot. Radio: Acme T1, firmware v1.2." in system
        assert "Your operator Ada says:" in system and "home-lab server" in system

    async def test_a_failed_llm_says_busy_with_no_label(self, bot_db):
        eng, sent = engine(label="acme-bot", dm_open=True)
        eng.llm = type("Down", (), {"ask": lambda self, q, **kw: _failed()})()
        await eng.process(chan("ask anything"))
        await eng.process(dm("ask anything", key=BOB, sender="Bob"))
        assert [t for _, t in sent] == [
            "@[Ada] bot: busy, ask again in a minute",
            "bot: busy, ask again in a minute",
        ]
        assert not any("no answer right now" in t for _, t in sent)
        for _, t in sent:
            never_a_command(t)


class TestStrictHelp:
    @pytest.mark.parametrize(
        "text", ["help", "Help", "HELP?", "!help", "/help.", "help!", "?", "help ?", " help "]
    )
    def test_bare_help_is_help(self, text):
        assert parse_command(text) == Command("help", "")

    @pytest.mark.parametrize(
        ("text", "target"),
        [
            ("help ask", "ask"),
            ("help wx", "wx"),  # the ask topic page (weather's usage when ask is off)
            ("help !wx", "weather"),
            ("help weather", "weather"),
            ("Help Look?", "look"),
            ("help radio", "radio"),
            ("help money!", "money"),
            ("help !money", "bal"),
            ("help misc.", "misc"),
            ("HELP Ping?", "ping"),
            ("!help !status", "status"),
        ],
    )
    def test_help_with_a_command_name(self, text, target):
        assert parse_command(text, is_dm=True) == Command("help", target)

    @pytest.mark.parametrize(
        "text",
        [
            "help me my node is down",
            "help me",
            "help ask please",
            "help wx please",
            "help look at this",
            "help money is tight",
            "help is on the way",
            "Help! my repeater died",
            "? what",
        ],
    )
    def test_anything_else_after_help_is_not_a_command(self, text):
        assert parse_command(text) is None
        assert parse_command(text, is_dm=True) is None

    @pytest.mark.asyncio
    async def test_help_for_one_command_is_its_usage_line(self, bot_db):
        eng, sent = engine(label="acme-bot")
        await eng.process(chan("help ask"))
        await eng.process(chan("help weather"))
        await eng.process(chan("help wx"))
        texts = [t for _, t in sent]
        assert texts[0].startswith("@[Ada] bot: ask anything, 135 chars | extras: tide sun uv ")
        # 155-byte messages: "distance" moves to the second one, and the topic
        # pointer waits for more room (a DM or shorter names)
        assert texts[1].startswith("@[Ada] bot: distance los fresnel ") and texts[1].endswith(
            " joke moon"
        )
        assert texts[2:] == [
            "@[Ada] bot: weather <place> - current weather for a place",
            "@[Ada] bot: " + HELP_TOPICS["wx"],
        ]
        for _, t in sent:
            never_a_command(t)

    @pytest.mark.asyncio
    async def test_help_me_on_a_channel_gets_no_reply(self, bot_db):
        eng, sent = engine()
        ctx = chan("help me my node is down")
        assert eng.command_for(ctx) is None
        await eng.process(ctx)
        assert sent == []


class TestMarkdownDebris:
    def test_the_live_answer(self):
        assert (
            strip_markdown("exactly 299,792,# 458 meters per second")
            == "exactly 299,792,458 meters per second"
        )

    @pytest.mark.parametrize(
        ("raw", "clean"),
        [
            ("## Answer: it is **72F** in `Miami`", "Answer: it is 72F in Miami"),
            ("__Yes__,  the  repeater is up", "Yes, the repeater is up"),
            ("Use #bot or #meshcore to find us", "Use #bot or #meshcore to find us"),
            ("C# is a language", "C# is a language"),
            ("Room #4 is open", "Room #4 is open"),
        ],
    )
    def test_debris_goes_and_hashtags_stay(self, raw, clean):
        assert strip_markdown(raw) == clean

    def test_clean_answer_also_drops_a_leading_apology(self):
        assert clean_answer("**Sorry**, it is # 42.") == "It is 42."

    @pytest.mark.asyncio
    async def test_the_engine_sends_the_clean_answer(self, bot_db):
        eng, sent = engine(dm_open=True)
        eng.llm = TalkativeLlm("exactly 299,792,# 458 meters per second")
        out = await eng.process(dm("ask speed of light"))
        assert [t for _, t in sent] == ["bot: exactly 299,792,458 meters per second"]
        assert out.llm["cleaned"] is True


@pytest.mark.asyncio
class TestTestModel:
    """ "Test model": one no-transmit call that shows OK or the provider's error."""

    def _engine(self, tmp_path, monkeypatch, handler):
        import httpx

        from app.othex.bot.config import KEY_FILE_ENV
        from app.othex.bot.llm import LlmClient

        key = tmp_path / "k"
        key.write_text("acme-test-key-0000")
        key.chmod(0o600)
        monkeypatch.setenv(KEY_FILE_ENV, str(key))
        eng, sent = engine()
        eng.llm = LlmClient(transport=httpx.MockTransport(handler))
        return eng, sent

    async def test_ok_with_an_unsaved_model(self, bot_db, tmp_path, monkeypatch):
        import httpx

        bodies = []

        def handler(req):
            import json

            bodies.append(json.loads(req.content))
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "OK"}}],
                    "usage": {"prompt_tokens": 9, "completion_tokens": 1},
                },
            )

        eng, sent = self._engine(tmp_path, monkeypatch, handler)
        res = await eng.test_model("opencode-go/acme-model-2")
        assert res["ok"] is True and res["message"] == "OK"
        assert bodies[0]["model"] == "acme-model-2"
        assert eng.settings.llm.model != "opencode-go/acme-model-2"  # nothing saved
        assert sent == []
        day = eng.day(eng.settings)
        assert await store.llm_calls_on(day, store.GLOBAL) == 0  # no ask quota used

    async def test_shows_the_provider_error_without_the_key(self, bot_db, tmp_path, monkeypatch):
        import httpx

        def handler(req):
            msg = (
                "Model acme-model-2 is not allowed for this key acme-test-key-0000 "
                "(sk-abcdefghijklmnop)\n"
            )
            return httpx.Response(403, json={"error": {"message": msg, "type": "permission"}})

        eng, sent = self._engine(tmp_path, monkeypatch, handler)
        res = await eng.test_model("acme-model-2")
        assert res["ok"] is False
        assert res["message"].startswith("HTTP 403: Model acme-model-2 is not allowed")
        assert "acme-test-key-0000" not in res["message"] and "sk-abc" not in res["message"]
        assert "\n" not in res["message"] and sent == []

    async def test_route(self, bot_db, tmp_path, monkeypatch):
        import httpx

        from app.othex.bot import router as bot_router

        eng, _ = self._engine(
            tmp_path, monkeypatch, lambda r: httpx.Response(404, text="unknown model")
        )
        monkeypatch.setattr(bot_router, "engine", eng)
        res = await bot_router.test_model(bot_router.TestModelRequest(model=" acme-x "))
        assert res == {
            "model": "acme-x",
            "ok": False,
            "message": "HTTP 404: unknown model",
            "reply": "",
            "tokens_in": 0,
            "tokens_out": 0,
        }
