"""Othex 1.1 bot command center: registry, admin and info commands, revisions,
the draft simulation, the saved activity log, first contact and follow-ups.

No network, no radio, no real LLM: every send and LLM call is a fake.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

import pytest
from fastapi import HTTPException

from app.othex.bot import builtin, policy, registry, store
from app.othex.bot import router as bot_router
from app.othex.bot.commands import parse_command
from app.othex.bot.config import COMMANDS, BotSettings
from app.othex.bot.engine import BotEngine
from app.othex.bot.meshinfo import Heard
from app.othex.bot.split import blen, prefix_bytes, split_reply
from tests.othex.test_bot import (
    ADA,
    BOB,
    CHAN,
    EVE,
    OTHER_CHAN,
    chan,
    dm,
    make_engine,
    on_settings,
)

NOON = datetime(2026, 12, 20, 12, 0).timestamp()
# A second ping inside the gap is skipped, not queued.
NO_QUEUE = {"cooldown_queue_seconds": 0}


@pytest.fixture
async def bot_db(test_db):
    store.db = test_db
    store._ready_for = None
    try:
        yield test_db
    finally:
        store.db = None
        store._ready_for = None


def admin_settings(**overrides) -> BotSettings:
    base = {"admins": [BOB], "dm_allow": [ADA]}
    base.update(overrides)
    return on_settings(**base)


async def saved(eng: BotEngine, settings: BotSettings) -> None:
    eng.settings = settings
    await store.save_settings(settings)


# --------------------------------------------------------------- registry
class TestRegistry:
    def test_all_commands_come_from_the_registry(self):
        assert registry.names() == COMMANDS
        for name in ("ping", "test", "path", "help", "weather", "ask"):
            assert name in COMMANDS  # 1.0 commands keep their names
        for name in ("nodes", "repeaters", "whois", "status", "stats", "off", "on", "mute"):
            assert name in COMMANDS

    def test_defaults_keep_ask_off_and_the_bot_off(self):
        s = BotSettings()
        assert s.enabled is False
        assert s.commands["ask"] is False
        assert s.commands["ping"] and s.commands["whois"] and s.commands["status"]
        assert s.paused is False and s.onboarding.first_contact is False

    def test_spec_fields(self):
        whois = registry.spec("whois")
        assert whois.usage == "whois <name>" and whois.who == "all"
        assert whois.budget <= 160 - prefix_bytes(None, is_channel=True)
        mute = registry.spec("mute")
        assert mute.who == "admin" and mute.dm_only and mute.needs_prefix
        assert mute.budget <= 160
        described = {c["name"]: c for c in registry.describe()}
        assert described["stats"]["who"] == "admin" and "handler" not in described["stats"]

    def test_registering_twice_or_a_bad_budget_is_refused(self):
        with pytest.raises(ValueError):
            registry.command("ping", help="again")(lambda call: None)
        with pytest.raises(ValueError):
            registry.command("tiny-budget", help="x", budget=4)

    def test_unknown_saved_commands_are_dropped(self):
        s = BotSettings.model_validate({"commands": {"ping": False, "rm-rf": True}})
        assert "rm-rf" not in s.commands and s.commands["ping"] is False

    def test_admin_commands_need_a_dm_and_a_prefix(self):
        assert parse_command("!status", is_dm=True).name == "status"
        assert parse_command("/mute 30", is_dm=True).arg == "30"
        assert parse_command("status", is_dm=True) is None
        assert parse_command("!status") is None  # channel
        assert parse_command("on my way", is_dm=True) is None
        assert parse_command("off to the hill") is None
        assert parse_command("wx Denver").name == "weather"
        assert parse_command("whois Hilltop").arg == "Hilltop"

    async def test_per_command_stats(self, bot_db):
        eng, _, sent = make_engine(on_settings(limits=NO_QUEUE))
        await eng.process(chan("ping"))
        await eng.process(chan("ping", sender="Bob"))  # global limit
        await eng.process(chan("weather"))  # rate-limited too
        stats = await store.command_stats(eng.day(eng.settings))
        assert stats["ping"] == {"heard": 2, "answered": 1, "skipped": 1, "failed": 0}
        assert stats["weather"]["heard"] == 1 and stats["weather"]["skipped"] == 1
        assert len(sent) == 1


# --------------------------------------------------------------- help + onboarding
class TestHelp:
    async def test_help_lists_admin_commands_only_to_admins(self, bot_db):
        eng, _, sent = make_engine(admin_settings(dm_allow=[ADA, BOB]))
        await eng.process(dm("help", key=ADA))
        assert sent[-1][1] == (
            "bot: ping, test, path, weather, nodes, repeaters, whois | help <cmd> for more"
        )
        eng.rate = policy.RateState()
        eng._reply_tx_global = None
        await eng.process(dm("help", key=BOB, sender="Bob"))
        assert sent[-1][1] == (
            "bot: ping, test, path, weather, nodes, repeaters, whois,"
            " !status, !stats, !off, !on, !mute | help <cmd> for more"
        )

    async def test_onboarding_text_comes_first(self, bot_db):
        s = on_settings(onboarding={"text": "Hi from Acme."})
        eng, _, sent = make_engine(s)
        await eng.process(chan("help"))
        assert len(sent) == 1
        assert sent[0][1] == (
            "@[Ada] bot: Hi from Acme. Try: ping, test, path, weather, nodes, repeaters, whois"
            " | help <cmd> for more"
        )

    def test_onboarding_text_is_short(self):
        with pytest.raises(ValueError):
            BotSettings.model_validate({"onboarding": {"text": "x" * 141}})


# --------------------------------------------------------------- admin commands
class TestAdminCommands:
    async def test_non_admins_are_refused_silently(self, bot_db):
        eng, _, sent = make_engine(admin_settings())
        for text in ("!status", "!stats", "!off", "!on", "!mute 5"):
            out = await eng.process(dm(text, key=ADA))
            assert out.decision == policy.DENIED and out.reason == "admin only"
        assert sent == []
        assert eng.settings.paused is False

    async def test_channel_admin_words_are_not_commands(self, bot_db):
        eng, _, sent = make_engine(admin_settings())
        assert await eng.process(chan("!off", key=BOB)) is None
        assert sent == [] and eng.settings.paused is False

    async def test_status_and_stats(self, bot_db):
        eng, clock, sent = make_engine(admin_settings(quiet={"enabled": True}))
        await eng.process(dm("!status", key=BOB, sender="Bob"))
        text = sent[-1][1]
        assert text.startswith("bot: bot on") and "quiet 22:00-07:00" in text and "1 ch" in text
        assert blen(text) <= registry.spec("status").budget
        clock.t += 100
        await eng.process(dm("!stats", key=BOB, sender="Bob"))
        assert sent[-1][1].startswith("bot: today: 2 heard, 1 answered")
        assert blen(sent[-1][1]) <= registry.spec("stats").budget
        # The count is every public command on, the games group by its switch.
        cmds = int(text.split(" cmds")[0].rsplit(" ", 1)[1])
        eng.settings = eng.settings.model_copy(
            update={"commands": {**eng.settings.commands, "games": True}}
        )
        clock.t += 100
        await eng.process(dm("!status", key=BOB, sender="Bob"))
        games = [
            n
            for n, c in registry.REGISTRY.items()
            if registry.switch(n) == "games" and c.who == "all"
        ]
        assert sent[-1][1].endswith(f"| {cmds + len(games)} cmds") and len(games) == 10

    async def test_off_pauses_and_on_resumes_without_touching_master(self, bot_db):
        eng, clock, sent = make_engine(admin_settings())
        await saved(eng, eng.settings)
        out = await eng.process(dm("!off", key=BOB, sender="Bob"))
        assert out.decision == policy.REPLIED and "paused" in sent[-1][1]
        assert eng.settings.paused is True and eng.settings.enabled is True
        assert (await store.load_settings()).paused is True  # saved
        clock.t += 100
        out = await eng.process(chan("ping"))
        assert out.decision == policy.DISABLED and out.rule == "paused"
        clock.t += 100
        await eng.process(dm("!on", key=BOB, sender="Bob"))
        assert sent[-1][1] == "bot: bot resumed" and eng.settings.paused is False
        clock.t += 100
        assert (await eng.process(chan("ping"))).decision == policy.REPLIED

    async def test_on_never_turns_the_master_switch_on(self, bot_db):
        eng, _, sent = make_engine(admin_settings(enabled=False, paused=True))
        out = await eng.process(dm("!on", key=BOB, sender="Bob"))
        assert out.decision == policy.DISABLED and out.rule == "master"
        assert sent == [] and eng.settings.enabled is False and eng.settings.paused is True

    async def test_mute_for_minutes(self, bot_db):
        eng, clock, sent = make_engine(admin_settings())
        wall = [NOON]
        eng.wall = lambda: wall[0]
        await eng.process(dm("!mute 30", key=BOB, sender="Bob"))
        assert sent[-1][1] == "bot: bot muted 30 min, till 12:30"
        assert eng.settings.paused_until == int(NOON) + 1800
        clock.t += 100
        assert (await eng.process(chan("ping"))).rule == "paused"
        wall[0] = NOON + 1801
        clock.t += 100
        assert (await eng.process(chan("ping"))).decision == policy.REPLIED

    async def test_mute_needs_sane_minutes(self, bot_db):
        eng, _, sent = make_engine(admin_settings())
        await eng.process(dm("!mute forever", key=BOB, sender="Bob"))
        assert sent[-1][1].startswith("bot: mute: add minutes 1-1440")
        assert eng.settings.paused is False

    async def test_admin_commands_obey_the_off_rules(self, bot_db):
        for kw, rule in (({"read_only": True}, "listen-only"), ({"env": "env"}, "server")):
            eng, _, sent = make_engine(admin_settings(), **kw)
            out = await eng.process(dm("!off", key=BOB, sender="Bob"))
            assert out.rule == rule and sent == [] and eng.settings.paused is False
        eng, _, sent = make_engine(admin_settings(dm_enabled=False))
        assert (await eng.process(dm("!off", key=BOB))).rule == "where"
        eng, _, sent = make_engine(admin_settings(commands={"off": False}))
        assert (await eng.process(dm("!off", key=BOB))).rule == "command"
        assert sent == []

    async def test_pause_set_while_a_reply_waits_blocks_it(self, bot_db):
        eng, _, sent = make_engine(admin_settings())
        eng.settings = eng.settings.model_copy(update={"paused": True})
        assert eng.gate_now(chan("ping"))[1].startswith("paused")
        assert eng.gate_now(dm("!on", key=BOB)) is None  # admins can still resume

    async def test_console_admin_command_changes_nothing(self, bot_db, monkeypatch):
        eng, _, sent = make_engine(admin_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        res = await bot_router.test_console(
            bot_router.TestRequest(text="!off", sender="Bob", sender_key=BOB)
        )
        assert res["decision"] == policy.REPLIED and "nothing changed" in res["note"]
        assert eng.settings.paused is False and sent == []


# --------------------------------------------------------------- info commands
class FakeMesh:
    def __init__(self, now: float) -> None:
        self.now = now

    async def counts_since(self, since):
        return {"total": 23, "repeaters": 5, "rooms": 1}

    async def recent_repeaters(self, limit=8):
        names = [
            "Hilltop Repeater North Ridge",
            "Water Tower 🗼",
            "Acme Outdoor Base Camp Relay",
            "Fire Station 9",
            "Old Mill Creek Bridge",
            "Library Roof",
            "Harbor Light",
            "Elm Ridge",
        ]
        return [
            Heard(n, f"{i:02x}" * 32, 2, int(self.now) - 60 * (i + 1), i % 3)
            for i, n in enumerate(names[:limit])
        ]

    async def find(self, name, limit=5):
        if name.lower() == "ada":
            return [Heard("Ada", ADA, 1, int(self.now) - 720, 2)]
        if name.lower() == "pine":
            return [Heard(f"Pine {i}", f"{i:02x}" * 32, 1, None, None) for i in range(5)]
        return []


class TestInfoCommands:
    def engine(self):
        eng, _, sent = make_engine(on_settings(), name="X" * 31)
        eng.mesh = FakeMesh(eng.wall())
        return eng, sent

    async def run(self, text):
        eng, _ = self.engine()
        res = await eng.dry_run(chan(text), use_llm=False)
        return res

    @pytest.mark.parametrize("text", ["nodes", "repeaters", "whois Ada", "whois pine", "whois"])
    async def test_every_answer_fits_one_message(self, bot_db, text):
        res = await self.run(text)
        assert len(res["parts"]) == 1, res
        part = res["parts"][0]
        assert part["bytes"] + res["prefix_bytes"] <= 160
        assert part["bytes"] <= registry.spec(text.split()[0]).budget

    async def test_answers(self, bot_db):
        assert (await self.run("nodes"))["reply"] == (
            "nodes: 23 heard in 24 h (5 repeaters, 1 room)"
        )
        assert (await self.run("whois ada"))["reply"] == (
            f"whois: Ada {ADA[:12]} | heard 12m ago | 2 hops"
        )
        assert (await self.run("whois Zed"))["reply"] == "whois: no node called Zed"
        reps = (await self.run("repeaters"))["reply"]
        assert reps.startswith("repeaters: Hilltop Repeater North Ridge 1m, Water Tower")
        assert "+" in reps  # the rest is counted, not cut mid-name

    async def test_info_from_the_contacts_table(self, bot_db):
        from app.repository import ContactRepository

        eng, _, _ = make_engine(on_settings())
        now = int(eng.wall())
        await ContactRepository.upsert(
            {"public_key": ADA, "name": "Ada", "type": 1, "last_seen": now - 300}
        )
        await ContactRepository.upsert(
            {"public_key": BOB, "name": "Hilltop", "type": 2, "last_seen": now - 60}
        )
        await ContactRepository.upsert(
            {"public_key": EVE, "name": "Gone", "type": 1, "last_seen": now - 3 * 86400}
        )
        assert (await eng.dry_run(chan("nodes"), use_llm=False))["reply"] == (
            "nodes: 2 heard in 24 h (1 repeater)"
        )
        assert (await eng.dry_run(chan("repeaters"), use_llm=False))["reply"] == (
            "repeaters: Hilltop 1m"
        )
        reply = (await eng.dry_run(chan("whois ADA"), use_llm=False))["reply"]
        assert reply.startswith(f"whois: Ada {ADA[:12]} | heard 5m ago")
        reply = (await eng.dry_run(chan("whois hill"), use_llm=False))["reply"]
        assert reply.startswith("whois: Hilltop ")

    async def test_info_commands_obey_the_gates(self, bot_db):
        eng, _ = self.engine()
        eng.settings = on_settings(quiet={"enabled": True, "start": "11:00", "end": "13:00"})
        res = await eng.dry_run(chan("nodes"), use_llm=False)
        assert res["decision"] == policy.QUIET and res["rule"] == "quiet"


# --------------------------------------------------------------- revisions
class TestRevisions:
    async def test_status_has_a_revision_that_changes(self, bot_db, monkeypatch):
        eng, _, _ = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        first = (await bot_router.get_settings())["status"]["revision"]
        res = await bot_router.patch_settings({"dm_open": True})
        assert res["status"]["revision"] != first

    async def test_stale_save_of_the_same_field_is_a_conflict(self, bot_db, monkeypatch):
        eng, _, _ = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        page = await bot_router.get_settings()
        rev = page["status"]["revision"]
        await bot_router.patch_settings({"limits": {"global_seconds": 20}})  # another tab
        with pytest.raises(HTTPException) as err:
            await bot_router.patch_settings(
                {
                    "limits": {"global_seconds": 5},
                    "_base_revision": rev,
                    "_base": {"limits": page["settings"]["limits"]},
                }
            )
        assert err.value.status_code == 409
        detail = err.value.detail
        assert detail["conflict"] is True
        assert detail["conflicts"] == [
            {"path": "limits.global_seconds", "base": 10.0, "mine": 5, "theirs": 20.0}
        ]
        assert eng.settings.limits.global_seconds == 20  # nothing overwritten
        assert detail["revision"] != rev

    async def test_stale_save_of_other_fields_is_merged(self, bot_db, monkeypatch):
        eng, _, _ = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        page = await bot_router.get_settings()
        rev = page["status"]["revision"]
        await bot_router.patch_settings({"limits": {"global_seconds": 20}, "dm_open": True})
        res = await bot_router.patch_settings(
            {
                "limits": {"per_user_seconds": 60},
                "quiet": {"enabled": True},
                "_base_revision": rev,
                "_base": {"limits": page["settings"]["limits"], "quiet": page["settings"]["quiet"]},
            }
        )
        s = res["settings"]
        assert s["limits"]["global_seconds"] == 20 and s["limits"]["per_user_seconds"] == 60
        assert s["quiet"]["enabled"] is True and s["dm_open"] is True

    async def test_channels_merge_per_channel(self, bot_db, monkeypatch):
        from tests.othex.test_bot import OTHER_CHAN

        eng, _, _ = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        page = await bot_router.get_settings()
        rev = page["status"]["revision"]
        base_channels = page["settings"]["channels"]
        theirs = {**base_channels, OTHER_CHAN: {"enabled": True, "limit_seconds": None}}
        await bot_router.patch_settings({"channels": theirs})
        mine = {CHAN: {"enabled": True, "limit_seconds": 60}}
        res = await bot_router.patch_settings(
            {"channels": mine, "_base_revision": rev, "_base": {"channels": base_channels}}
        )
        chans = res["settings"]["channels"]
        assert chans[CHAN]["limit_seconds"] == 60 and chans[OTHER_CHAN]["enabled"] is True

    async def test_switching_on_a_new_channel_saves(self, bot_db, monkeypatch):
        """The Rules switch for a channel never saved before (the page's form:
        the whole map with one switch changed, base = what is saved), even
        after a change made elsewhere."""
        from tests.othex.test_bot import OTHER_CHAN

        eng, _, _ = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        page = await bot_router.get_settings()
        rev = page["status"]["revision"]
        await bot_router.patch_settings({"dm_open": True})  # another tab
        saved = (await bot_router.get_settings())["settings"]["channels"]
        assert OTHER_CHAN not in saved
        on = {"enabled": True, "limit_seconds": None}
        for base_rev in (rev, (await bot_router.get_settings())["status"]["revision"]):
            res = await bot_router.patch_settings(
                {
                    "channels": {**saved, OTHER_CHAN: on},
                    "_base_revision": base_rev,
                    "_base": {"channels": saved},
                }
            )
            assert res["settings"]["channels"][OTHER_CHAN] == on
            assert res["settings"]["dm_open"] is True
            await bot_router.patch_settings({"channels": saved})

    async def test_a_channel_added_differently_on_both_sides_conflicts(self, bot_db, monkeypatch):
        from tests.othex.test_bot import OTHER_CHAN

        eng, _, _ = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        page = await bot_router.get_settings()
        saved = page["settings"]["channels"]
        theirs = {**saved, OTHER_CHAN: {"enabled": True, "limit_seconds": 30}}
        await bot_router.patch_settings({"channels": theirs})
        with pytest.raises(HTTPException) as err:
            await bot_router.patch_settings(
                {
                    "channels": {**saved, OTHER_CHAN: {"enabled": True, "limit_seconds": 90}},
                    "_base_revision": page["status"]["revision"],
                    "_base": {"channels": saved},
                }
            )
        assert err.value.status_code == 409

    async def test_same_revision_and_old_clients_save_as_before(self, bot_db, monkeypatch):
        eng, _, _ = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        rev = (await bot_router.get_settings())["status"]["revision"]
        res = await bot_router.patch_settings(
            {"dm_open": True, "_base_revision": rev, "_base": {"dm_open": False}}
        )
        assert res["settings"]["dm_open"] is True
        res = await bot_router.patch_settings({"dm_open": False})  # no revision
        assert res["settings"]["dm_open"] is False

    async def test_switch_off_still_wins(self, bot_db, monkeypatch):
        eng, _, _ = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        page = await bot_router.get_settings()
        await bot_router.patch_settings({"enabled": False})  # switched off elsewhere
        # An older page that still shows "on" saves a full snapshot: the
        # unchanged "enabled" keeps the newer off.
        res = await bot_router.patch_settings(
            {
                "enabled": True,
                "dm_open": True,
                "_base_revision": page["status"]["revision"],
                "_base": {"enabled": True, "dm_open": False},
            }
        )
        assert res["settings"]["enabled"] is False and res["settings"]["dm_open"] is True
        assert eng.settings.enabled is False


# --------------------------------------------------------------- draft simulation
class TestDraftSimulation:
    async def test_draft_is_evaluated_but_never_saved_or_sent(self, bot_db, monkeypatch):
        eng, _, sent = make_engine(BotSettings())  # saved: off
        await saved(eng, eng.settings)
        monkeypatch.setattr(bot_router, "engine", eng)

        async def explode(*a, **k):
            raise AssertionError("the simulation must never transmit")

        eng.send = explode
        monkeypatch.setattr("app.routers.messages.send_channel_message", explode)
        monkeypatch.setattr("app.routers.messages.send_direct_message", explode)
        draft = {"enabled": True, "dm_open": True}
        res = await bot_router.test_console(
            bot_router.TestRequest(text="ping", sender="Ada", sender_key=ADA, settings=draft)
        )
        assert res["decision"] == policy.REPLIED and res["config"] == "draft"
        assert res["would_transmit"] is False and res["rule"] == "allowed: open DMs"
        assert "global 10 s" in res["limit"]
        saved_res = await bot_router.test_console(
            bot_router.TestRequest(text="ping", sender="Ada", sender_key=ADA)
        )
        assert saved_res["decision"] == policy.DISABLED and saved_res["config"] == "saved"
        assert eng.settings.enabled is False and (await store.load_settings()).enabled is False
        assert eng.rate.last_global is None and sent == []
        assert all(e["kind"] == "test" for e in eng.log)

    async def test_draft_llm_only_when_asked_and_mocked(self, bot_db, monkeypatch, tmp_path):
        eng, _, _ = make_engine(BotSettings())
        monkeypatch.setattr(bot_router, "engine", eng)
        calls = []

        class FakeLlm:
            async def ask(self, q, **kw):
                from app.othex.bot.llm import LlmResult

                calls.append((q, kw))
                return LlmResult(ok=True, text="About 10 km.", tokens_in=3, tokens_out=4)

        eng.llm = FakeLlm()
        draft = {"enabled": True, "dm_open": True, "commands": {"ask": True}}
        req = {"text": "ask how far?", "sender": "Ada", "sender_key": ADA, "settings": draft}
        res = await bot_router.test_console(bot_router.TestRequest(**req))
        assert calls == [] and "not called" in res["reply"]
        res = await bot_router.test_console(bot_router.TestRequest(**req, use_llm=True))
        assert len(calls) == 1 and res["reply"] == "About 10 km."
        assert "history" not in calls[0][1]  # the console never uses follow-up memory

    async def test_bad_draft_is_a_400(self, bot_db, monkeypatch):
        eng, _, _ = make_engine(BotSettings())
        monkeypatch.setattr(bot_router, "engine", eng)
        with pytest.raises(HTTPException) as err:
            await bot_router.test_console(
                bot_router.TestRequest(text="ping", settings={"quiet": {"start": "25:00"}})
            )
        assert err.value.status_code == 400


# --------------------------------------------------------------- activity log
class TestActivityLog:
    async def test_entries_are_saved_and_survive_a_restart(self, bot_db):
        eng, clock, _ = make_engine(on_settings(limits=NO_QUEUE))
        await eng.process(chan("ping"))
        await eng.process(chan("ping", sender="Bob"))  # rate-limited
        await eng.dry_run(chan("path"), use_llm=False)
        await eng.flush_log()
        assert await store.log_count() == 3

        fresh, _, _ = make_engine(on_settings())
        rows = await fresh.log_query()
        assert [r["kind"] for r in rows] == ["answered", "skipped", "test"]
        assert rows[0]["rule"].startswith("allowed") and rows[0]["bytes"]
        assert rows[1]["rule"] == "rate"
        ids = [r["id"] for r in rows]
        assert ids == sorted(ids)
        only = await fresh.log_query(kinds=["skipped"])
        assert [r["kind"] for r in only] == ["skipped"]
        newer = await fresh.log_query(after=ids[0])
        assert [r["id"] for r in newer] == ids[1:]
        # A new entry after the restart gets a higher id.
        await fresh.process(chan("help", sender="Cy"))
        assert fresh.log[-1]["id"] > ids[-1]

    async def test_log_route_filters_by_kind(self, bot_db, monkeypatch):
        eng, _, _ = make_engine(on_settings(limits=NO_QUEUE))
        monkeypatch.setattr(bot_router, "engine", eng)
        await eng.process(chan("ping"))
        await eng.process(chan("ping", sender="Bob"))
        await eng.flush_log()
        res = await bot_router.get_log(after=0, before=None, limit=50, kind="answered,bogus")
        assert [e["kind"] for e in res["entries"]] == ["answered"]
        assert res["now"] and "failed" in res["kinds"]

    async def test_log_is_capped_and_pruned(self, bot_db, monkeypatch):
        monkeypatch.setattr(store, "LOG_KEEP_ROWS", 5)
        monkeypatch.setattr(store, "LOG_PRUNE_EVERY", 1)
        eng, clock, _ = make_engine(on_settings())
        for i in range(12):
            await eng.dry_run(chan("ping", sender=f"User {i}"), use_llm=False)
            await eng.flush_log()
        assert await store.log_count() == 5
        rows = await store.log_rows(limit=50)
        assert [r["sender"] for r in rows] == [f"User {i}" for i in range(7, 12)]

    async def test_old_days_are_pruned(self, bot_db, monkeypatch):
        eng, _, _ = make_engine(on_settings())
        eng.wall = lambda: NOON - 20 * 86400
        await eng.dry_run(chan("ping"), use_llm=False)
        eng.wall = lambda: NOON
        await eng.dry_run(chan("ping"), use_llm=False)
        await eng.flush_log()
        await store.prune_log(int(NOON))
        rows = await store.log_rows()
        assert len(rows) == 1 and rows[0]["at"] == int(NOON)


# --------------------------------------------------------------- first contact
class TestFirstContact:
    async def test_first_plain_dm_gets_the_welcome_once(self, bot_db):
        s = on_settings(onboarding={"text": "Welcome to the Acme mesh.", "first_contact": True})
        eng, clock, sent = make_engine(s)
        out = await eng.process(dm("hello there"))
        assert out.decision == policy.REPLIED and out.note == "first contact"
        assert sent[0][1] == (
            "bot: Welcome to the Acme mesh. Try: ping, test, path, help, weather <place>,"
            " nodes, repeaters, whois <name>"
        )
        clock.t += 1000
        assert await eng.process(dm("are you a bot?")) is None
        fresh, _, sent2 = make_engine(s)  # remembered across restarts
        assert await fresh.process(dm("hi again")) is None and sent2 == []

    async def test_off_by_default_and_gated(self, bot_db):
        eng, _, sent = make_engine(on_settings())
        assert await eng.process(dm("hello")) is None
        s = on_settings(onboarding={"first_contact": True})
        eng, _, sent = make_engine(s)
        assert await eng.process(dm("hello", key=EVE)) is None  # not on the allow-list
        assert sent == [] and len(eng.log) == 0
        eng, _, sent = make_engine(on_settings(enabled=False, onboarding={"first_contact": True}))
        assert await eng.process(dm("hello")) is None and sent == []
        eng, _, sent = make_engine(s)
        assert await eng.process(chan("hello")) is None and sent == []

    async def test_a_sender_who_used_commands_is_not_welcomed(self, bot_db):
        s = on_settings(onboarding={"first_contact": True})
        eng, clock, sent = make_engine(s)
        await eng.process(dm("ping"))
        clock.t += 1000
        assert await eng.process(dm("thanks")) is None
        assert len(sent) == 1

    async def test_welcome_obeys_the_send_gate(self, bot_db):
        s = on_settings(onboarding={"first_contact": True})
        eng, _, _ = make_engine(s)
        ctx = dm("hello")
        ctx.command = "help"
        assert eng.gate_now(ctx) is None
        eng.settings = s.model_copy(update={"commands": {**s.commands, "help": False}})
        assert eng.gate_now(ctx)[0] == policy.DISABLED


# --------------------------------------------------------------- follow-up memory
class TestFollowUp:
    async def test_previous_question_is_sent_within_ten_minutes(self, bot_db):
        from app.othex.bot.llm import LlmResult

        s = on_settings(
            commands={"ask": True},
            dm_allow=[ADA, BOB],
            limits={"per_user_seconds": 0, "global_seconds": 0},
        )
        eng, clock, sent = make_engine(s)
        wall = [NOON]
        eng.wall = lambda: wall[0]
        calls = []

        class FakeLlm:
            async def ask(self, q, **kw):
                calls.append(kw.get("history"))
                return LlmResult(ok=True, text=f"answer to {q}", tokens_in=1, tokens_out=1)

        eng.llm = FakeLlm()
        await eng.process(dm("ask rain on the ridge?"))
        wall[0] += 300
        clock.t += 10
        await eng.process(dm("ask and tomorrow?"))
        assert calls[0] is None
        assert calls[1] == [("rain on the ridge?", "answer to rain on the ridge?")]
        wall[0] += 601
        clock.t += 10
        await eng.process(dm("ask and next week?"))
        assert calls[2] is None
        # Someone else never gets Ada's memory.
        clock.t += 10
        await eng.process(dm("ask hi", key=BOB, sender="Bob"))
        assert calls[3] is None and len(calls) == 4

    def test_llm_client_puts_one_turn_before_the_question(self):
        from app.othex.bot.llm import _history_messages

        msgs = _history_messages([("q1", "a1"), ("q2", "a2")])
        assert msgs == [
            {"role": "user", "content": "q2"},
            {"role": "assistant", "content": "a2"},
        ]


# --------------------------------------------------------------- status extras
class TestStatus:
    async def test_quiet_summary_and_pause(self, bot_db, monkeypatch):
        s = on_settings(quiet={"enabled": True, "start": "22:00", "end": "07:00"})
        eng, _, _ = make_engine(s)
        monkeypatch.setattr(bot_router, "engine", eng)
        st = (await bot_router.get_settings())["status"]
        assert st["quiet"]["active"] is False and st["quiet"]["next_quiet"] is True
        assert st["quiet"]["next_change_at"] == int(datetime(2026, 12, 20, 22, 0).timestamp())
        assert st["paused"]["active"] is False and st["will_reply"] is True
        assert any(c["name"] == "whois" for c in st["commands"])
        eng.settings = s.model_copy(update={"paused": True})
        st = (await bot_router.get_settings())["status"]
        assert st["paused"]["active"] is True and st["will_reply"] is False

    def test_next_quiet_change_inside_the_window(self):
        s = on_settings(quiet={"enabled": True, "start": "11:00", "end": "13:30"})
        at, quiet_after = policy.next_quiet_change(s, NOON)
        assert quiet_after is False and at == datetime(2026, 12, 20, 13, 30).timestamp()
        assert policy.next_quiet_change(on_settings(), NOON) is None

    async def test_protected_channel_not_on_radio_is_skipped(self, bot_db, monkeypatch):
        eng, _, sent = make_engine(on_settings())
        eng.protected_block = lambda ctx: None if ctx.is_dm else "channel is not on the radio"
        out = await eng.process(chan("ping"))
        assert out.rule == "protected" and sent == []
        monkeypatch.setattr(bot_router, "engine", eng)
        st = (await bot_router.get_settings())["status"]
        assert st["channels_off_radio"] == [CHAN]


def test_fit_cuts_at_a_safe_point():
    text = "whois " + "🗼" * 60
    out = builtin.fit(text, 120)
    assert blen(out) <= 120 and out.endswith("...")
    assert split_reply(out, prefix=33) == [out]


# --------------------------------------------------------------- edge cases
async def _wait_for_waiter(lock: asyncio.Lock) -> None:
    for _ in range(400):
        if getattr(lock, "_waiters", None):
            return
        await asyncio.sleep(0.005)
    raise AssertionError("nothing waited for the lock")


class TestReviewFixes:
    async def test_followup_memory_is_per_conversation(self, bot_db):
        from app.othex.bot.llm import LlmResult

        s = on_settings(
            commands={"ask": True},
            channels={CHAN: {"enabled": True}, OTHER_CHAN: {"enabled": True}},
            limits={"per_user_seconds": 0, "global_seconds": 0},
        )
        eng, clock, _ = make_engine(s)
        eng.wall = lambda: NOON
        calls = []

        class FakeLlm:
            async def ask(self, q, **kw):
                calls.append(kw.get("history"))
                return LlmResult(ok=True, text=f"answer to {q}", tokens_in=1, tokens_out=1)

        eng.llm = FakeLlm()
        await eng.process(dm("ask where is the private camp?"))
        clock.t += 10
        await eng.process(chan("ask and the weather?", key=ADA))
        assert calls[1] is None  # the DM question never reaches a channel reply
        clock.t += 10
        await eng.process(dm("ask how far?"))
        assert calls[2] == [("where is the private camp?", "answer to where is the private camp?")]
        clock.t += 10
        await eng.process(chan("ask and rain?", key=ADA, channel=OTHER_CHAN))
        assert calls[3] is None  # another channel is another conversation

    async def test_activity_log_never_keeps_a_channel_key(self, bot_db, monkeypatch):
        eng, _, _ = make_engine(on_settings(limits=NO_QUEUE))
        monkeypatch.setattr(bot_router, "engine", eng)
        ctx = chan("ping")
        ctx.channel_name = None
        await eng.process(ctx)
        await eng.process(chan("ping", sender="Bob"))
        live = eng.log[-2]
        assert "channel_key" not in live and live["channel_id"] == store.channel_id(CHAN)
        assert live["where"] == f"Channel {store.channel_id(CHAN)}"
        assert eng.log[-1]["where"] == "#test"
        await eng.flush_log()
        async with store.db.tx() as conn:
            async with conn.execute("SELECT data FROM othex_bot_log") as cur:
                raw = " ".join(r[0] for r in await cur.fetchall())
        assert CHAN not in raw.upper() and CHAN[:8] not in raw.upper()
        res = await bot_router.get_log(after=0, before=None, limit=50, kind="")
        out = json.dumps(res).upper()
        assert CHAN not in out and CHAN[:8] not in out
        assert len(store.channel_id(CHAN)) == 8

    async def test_old_rows_with_a_channel_key_are_scrubbed(self, bot_db):
        await store.log_count()  # tables exist
        old = {
            "id": 7,
            "at": int(NOON),
            "kind": "answered",
            "where": CHAN[:8],
            "channel_key": CHAN,
            "sender": "Ada",
        }
        named = {**old, "id": 8, "where": "#hikers"}
        async with store.db.tx() as conn:
            for e in (old, named):
                async with conn.execute(
                    "INSERT INTO othex_bot_log (id, at, kind, data) VALUES (?, ?, ?, ?)",
                    (e["id"], e["at"], e["kind"], json.dumps(e)),
                ):
                    pass
        store._ready_for = None  # next start runs the migration
        rows = await store.log_rows(limit=50)
        assert [r["where"] for r in rows] == [f"Channel {store.channel_id(CHAN)}", "#hikers"]
        assert all("channel_key" not in r for r in rows)
        async with store.db.tx() as conn:
            async with conn.execute("SELECT data FROM othex_bot_log") as cur:
                raw = " ".join(r[0] for r in await cur.fetchall())
        assert CHAN[:8] not in raw.upper() and "channel_key" not in raw

    async def test_console_shows_a_channel_id_not_its_key(self, bot_db, monkeypatch):
        eng, _, _ = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        res = await bot_router.test_console(bot_router.TestRequest(text="ping", channel=CHAN))
        assert res["where"] == f"Channel {store.channel_id(CHAN)}"
        assert CHAN[:8] not in json.dumps(res).upper()

    async def test_keep_mine_retry_keeps_an_unrelated_channel_change(self, bot_db, monkeypatch):
        eng, _, _ = make_engine(on_settings())
        monkeypatch.setattr(bot_router, "engine", eng)
        page = await bot_router.get_settings()
        base = page["settings"]
        rules_base = {"channels": base["channels"], "onboarding": base["onboarding"]}
        # Tab B: new intro and the channel switched off.
        await bot_router.patch_settings(
            {
                "onboarding": {**base["onboarding"], "text": "Acme club bot."},
                "channels": {CHAN: {"enabled": False, "limit_seconds": None}},
            }
        )
        mine = {
            "onboarding": {**base["onboarding"], "text": "Acme hikers bot."},
            "channels": base["channels"],
        }
        with pytest.raises(HTTPException) as err:
            await bot_router.patch_settings(
                {**mine, "_base_revision": page["status"]["revision"], "_base": rules_base}
            )
        detail = err.value.detail
        assert [c["path"] for c in detail["conflicts"]] == ["onboarding.text"]
        # Keep mine: the retry carries the current revision, and the base moves
        # only for the conflicting field.
        retry_base = {
            "channels": base["channels"],
            "onboarding": {**base["onboarding"], "text": "Acme club bot."},
        }
        res = await bot_router.patch_settings(
            {**mine, "_base_revision": detail["revision"], "_base": retry_base}
        )
        assert res["settings"]["onboarding"]["text"] == "Acme hikers bot."
        assert res["settings"]["channels"][CHAN]["enabled"] is False  # not re-enabled

    async def test_revoked_admin_cannot_lift_a_pause(self, bot_db):
        s = admin_settings(paused=True)
        eng, _, sent = make_engine(s)
        await saved(eng, s)
        await eng._settings_lock.acquire()
        task = asyncio.create_task(eng.process(dm("!on", key=BOB, sender="Bob")))
        try:
            await _wait_for_waiter(eng._settings_lock)
            eng.settings = eng.settings.model_copy(update={"admins": []})
        finally:
            eng._settings_lock.release()
        out = await task
        assert eng.settings.paused is True and (await store.load_settings()).paused is True
        assert out.decision != policy.REPLIED and sent == []

    async def test_greeting_switched_off_stops_a_waiting_welcome(self, bot_db):
        s = on_settings(onboarding={"first_contact": True})
        eng, _, _ = make_engine(s)
        ctx = dm("hello")
        assert await eng._first_contact(ctx) is not None and ctx.greeting is True
        assert eng.gate_now(ctx) is None
        eng.settings = s.model_copy(
            update={"onboarding": s.onboarding.model_copy(update={"first_contact": False})}
        )
        assert eng.gate_now(ctx)[0] == policy.DISABLED
        plain_help = dm("help")
        plain_help.command = "help"
        assert eng.gate_now(plain_help) is None  # ordinary help still answers

    async def test_greeting_works_right_after_a_restart(self, bot_db):
        s = on_settings(onboarding={"first_contact": True})
        eng, _, sent = make_engine(s)
        await saved(eng, s)
        eng.settings = None  # just started: settings not loaded yet
        assert eng._first_contact_maybe() is True
        out = await eng.process(dm("hello"))
        assert out.decision == policy.REPLIED and out.note == "first contact" and len(sent) == 1

    async def test_two_dms_at_once_get_one_welcome(self, bot_db):
        s = on_settings(
            onboarding={"first_contact": True},
            limits={"per_user_seconds": 0, "global_seconds": 0},
        )
        eng, _, sent = make_engine(s)
        await asyncio.gather(eng.process(dm("hello")), eng.process(dm("anyone there?")))
        assert len(sent) == 1 and not eng._greeting

    async def test_custom_intro_cannot_start_a_bot_loop(self, bot_db):
        # The help text itself has no label any more ("ping me anytime Try: ..."
        # would parse as ping); what keeps two bots from answering each other is
        # the "bot: " mark every sent part starts with.
        listing = "Try: ping, test, path, weather, nodes, repeaters, whois | help <cmd> for more"
        for intro in ("Help is available here.", "ping me anytime", "test me"):
            s = on_settings(onboarding={"text": intro}, dm_allow=[ADA, BOB])
            assert builtin_help(s).startswith(intro + " Try: ")
            eng, _, sent = make_engine(s)
            await eng.process(chan("help"))
            await eng.process(dm("help", key=BOB, sender="Bob"))
            texts = [t for _, t in sent]
            assert texts == [f"@[Ada] bot: {intro} {listing}", f"bot: {intro} {listing}"]
            # a second bot with the same commands on hears them: no reply
            other, _, sent2 = make_engine(
                on_settings(onboarding={"text": intro, "first_contact": True}, dm_open=True)
            )
            for text in texts:
                assert parse_command(text, is_dm=False) is None, text
                assert parse_command(text, is_dm=True) is None, text
                assert other.command_for(chan(text)) is None, text
                assert await other.process(chan(text, sender="Base")) is None, text
                assert await other.process(dm(text, sender="Base")) is None, text
                other.on_message(
                    {"type": "CHAN", "conversation_key": CHAN, "text": f"Base: {text}"}
                )
                other.on_message({"type": "PRIV", "conversation_key": ADA, "text": text})
            assert other._tasks == set() and sent2 == []

    async def test_help_with_a_long_intro_stays_one_message(self):
        from app.othex.bot.commands import reply_help
        from app.othex.bot.split import blen

        s = on_settings(onboarding={"text": "Hi, I'm the lighthouse bot, running a small model."})
        full = reply_help(s)
        assert "lighthouse" in full
        short = reply_help(s, room=blen(full) - 1)
        assert short == "ping, test, path, help, weather <place>, nodes, repeaters, whois <name>"
        assert blen(short) < blen(full)
        tiny = reply_help(s, room=30)
        assert blen(tiny) <= 30 or tiny.count(",") == 0

    async def test_help_with_no_commands_on_stays_one_message(self):
        from app.othex.bot.commands import HELP_MORE, reply_help

        off = dict.fromkeys(COMMANDS, False)
        long_intro = "Hi from the Acme Outdoor mesh. " * 4
        only_help = on_settings(commands={**off, "help": True}, onboarding={"text": long_intro})
        games = ("!games", HELP_MORE)
        assert reply_help(only_help, room=100, more=games) == "!games"
        assert reply_help(only_help, room=100, more=(HELP_MORE,)) == "no commands on"
        short = on_settings(commands={**off, "help": True}, onboarding={"text": "Hi."})
        assert reply_help(short, room=100, more=games) == "Hi. | !games"
        bare = on_settings(commands={**off, "help": True})
        assert reply_help(bare, room=100, more=games) == "!games"
        assert reply_help(bare, room=100, more=(HELP_MORE,)) == "no commands on"

    async def test_a_long_path_stays_one_message(self):
        from app.othex.bot.commands import PathInfo, reply_path

        ids = [f"{i:02x}{i:02x}" for i in range(1, 13)]
        info = PathInfo(hops=12, hop_ids=ids, snr=None)
        assert reply_path(info) == "path: " + " > ".join(ids) + " (12 hops)"
        short = reply_path(info, room=60)
        assert blen(short) <= 60
        assert short.startswith("path: 0101 > ") and short.endswith(" > 0c0c (12 hops)")
        assert "..." in short

    async def test_draft_limits_never_raise_the_real_llm_cap(self, bot_db, monkeypatch):
        from app.othex.bot.llm import LlmResult

        s = on_settings(
            commands={"ask": True},
            limits={"per_user_seconds": 0, "global_seconds": 0, "llm_global_daily": 1},
        )
        eng, _, _ = make_engine(s)
        await saved(eng, s)
        monkeypatch.setattr(bot_router, "engine", eng)
        calls = []

        class FakeLlm:
            async def ask(self, q, **kw):
                calls.append(q)
                return LlmResult(ok=True, text="42", tokens_in=1, tokens_out=1)

        eng.llm = FakeLlm()
        req = {"text": "ask why?", "sender_key": ADA, "use_llm": True}
        await bot_router.test_console(bot_router.TestRequest(**req))
        assert len(calls) == 1
        draft = {"limits": {"llm_global_daily": 50}, "timezone": "Pacific/Kiritimati"}
        res = await bot_router.test_console(bot_router.TestRequest(**req, settings=draft))
        assert len(calls) == 1 and "daily cap" in res["reply"]

    def test_channel_name_fits_a_radio_slot(self):
        bot_router.GenerateChannel(name="é" * 15)  # 30 bytes
        with pytest.raises(ValueError):
            bot_router.GenerateChannel(name="é" * 16)  # 16 characters, 32 bytes


def builtin_help(s: BotSettings) -> str:
    from app.othex.bot.commands import reply_help

    return reply_help(s)
