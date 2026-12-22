"""The user's own other radios: they can use the bot, and one can be the default sender."""

from __future__ import annotations

import asyncio
import inspect
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.othex import radio_store, radios
from app.othex.bot import policy, store
from app.othex.bot.engine import OWN_SEND_WAIT, _own_radios
from app.othex.bot.llm import LlmResult
from app.repository import ChannelRepository, ContactRepository, MessageRepository
from tests.othex.test_bot import ADA, CHAN, NO_GAPS, bot_db, make_engine, on_settings  # noqa: F401
from tests.othex.test_radios import add_ready, api_client, fake, link, profile, until  # noqa: F401

TRAVEL = "cd" * 32


def with_radio(eng, name="Base", pubkey=TRAVEL):
    async def own():
        return [{"id": 7, "pubkey": pubkey, "name": name}]

    async def paths(_message_id):
        return [{"path": "", "path_len": 0, "snr": 9.0, "rssi": -40}]

    eng.own_radios, eng.heard_paths = own, paths


def dm_data(text="ping", key=TRAVEL) -> dict:
    return {"type": "PRIV", "conversation_key": key, "text": text, "sender_name": "Base"}


def chan_data(text="ping", sender="Base", ts=1000, **more) -> dict:
    return {
        "id": 5,
        "type": "CHAN",
        "conversation_key": CHAN,
        "channel_name": "#test",
        "sender_name": sender,
        "text": f"{sender}: {text}",
        "sender_timestamp": ts,
        **more,
    }


async def settle(eng):
    while eng._tasks:
        await asyncio.gather(*list(eng._tasks))


class TestDirectMessages:
    async def test_own_radio_is_answered_with_dms_off(self, bot_db):  # noqa: F811
        eng, _, sent = make_engine(on_settings(dm_enabled=False, dm_allow=[]))
        with_radio(eng)
        assert (await eng.handle(dm_data())).decision == policy.REPLIED
        assert len(sent) == 1 and sent[0][0].own_radio == 7

    async def test_everyone_else_stays_off(self, bot_db):  # noqa: F811
        eng, _, sent = make_engine(on_settings(dm_enabled=False, dm_allow=[]))
        with_radio(eng)
        # the same name with another key is someone else
        out = await eng.handle(dm_data(key=ADA))
        assert out.decision != policy.REPLIED and "direct messages are off" in out.reason
        assert sent == []

    async def test_bans_the_switch_and_admin_commands_still_count(self, bot_db):  # noqa: F811
        eng, _, sent = make_engine(on_settings(ban_keys=[TRAVEL], limits=NO_GAPS))
        with_radio(eng)
        assert (await eng.handle(dm_data())).decision != policy.REPLIED
        eng.settings = on_settings(enabled=False)
        assert (await eng.handle(dm_data())).decision != policy.REPLIED
        eng.settings = on_settings(limits=NO_GAPS)
        assert (await eng.handle(dm_data("!off"))) is None or eng.settings.enabled
        assert sent == []

    async def test_plain_text_gets_no_welcome(self, bot_db):  # noqa: F811
        s = on_settings(dm_open=True, onboarding={"first_contact": True})
        eng, _, sent = make_engine(s)
        with_radio(eng)
        assert await eng.handle(dm_data("just a note")) is None
        assert sent == []

    async def test_received_by_the_extra_radio_is_still_ignored(self, bot_db):  # noqa: F811
        eng, _, sent = make_engine(on_settings())
        with_radio(eng)
        out = await eng.handle(dm_data(), secondary=7)
        assert out.decision == policy.IGNORED and sent == []


class TestChannels:
    async def test_same_name_as_the_bot_is_answered(self, bot_db):  # noqa: F811
        eng, _, sent = make_engine(on_settings(limits=NO_GAPS))
        with_radio(eng, name="Base")
        assert (await eng.handle(chan_data())).decision == policy.REPLIED
        # without a radio of that name the bot still ignores its own name
        with_radio(eng, name="Other")
        out = await eng.handle(chan_data(ts=1001))
        assert out.decision == policy.IGNORED and "own radio name" in out.reason
        assert len(sent) == 1

    async def test_the_channel_switch_still_counts(self, bot_db):  # noqa: F811
        eng, _, sent = make_engine(on_settings(channels={}))
        with_radio(eng)
        assert (await eng.handle(chan_data())).decision != policy.REPLIED
        assert sent == []

    async def test_a_send_from_the_app_is_answered_once(self, bot_db):  # noqa: F811
        eng, clock, sent = make_engine(on_settings(limits=NO_GAPS))
        with_radio(eng)
        start = clock()
        eng.on_own_send(chan_data(outgoing=True), 7)
        await settle(eng)
        assert len(sent) == 1 and clock() - start >= OWN_SEND_WAIT
        ctx, _ = sent[0]
        assert ctx.own_radio == 7 and ctx.paths[0]["path_len"] == 0
        # the copy heard back is the same message
        eng.on_message(chan_data())
        await settle(eng)
        assert len(sent) == 1
        eng.on_own_send(chan_data(ts=2000, outgoing=True), 7)
        await settle(eng)
        assert len(sent) == 2

    @pytest.mark.parametrize("wait", ["for the radio", "for the database"])
    @pytest.mark.parametrize("own", [True, False])
    @pytest.mark.parametrize(
        "off, replies",
        [
            ({"channels": {}}, 0),
            ({"commands": {"ping": False}}, 0),
            ({"enabled": False}, 0),
            ({"tag": "[other]"}, 1),
        ],
    )
    async def test_switched_off_and_on_while_it_waits(self, bot_db, own, wait, off, replies):  # noqa: F811
        on = on_settings(limits=NO_GAPS)
        eng, clock, sent = make_engine(on)
        with_radio(eng)
        saves: list[asyncio.Task] = []

        async def off_and_on():
            await eng.set_settings(on_settings(**{"limits": NO_GAPS, **off}))
            await eng.set_settings(on)

        async def save():
            if not saves:  # by somebody else: the main switch stops the waiting task itself
                saves.append(asyncio.create_task(off_and_on()))
                await asyncio.shield(saves[0])

        async def waited(seconds):
            await clock.sleep(seconds)
            await save()

        radios, paths = eng.own_radios, eng.heard_paths

        async def own_radios():
            await save()
            return await radios()

        async def heard_paths(message_id):
            await save()
            return await paths(message_id)

        if own and wait == "for the radio":
            eng.sleep = waited
        else:
            eng.own_radios, eng.heard_paths = own_radios, heard_paths
        if own:
            eng.on_own_send(chan_data(outgoing=True), 7)
        else:
            eng.on_message(chan_data())
        while eng._tasks:
            await asyncio.gather(*list(eng._tasks), return_exceptions=True)
        await saves[0]
        assert len(sent) == replies
        assert eng._waiting == {} and eng._saved_since == {}
        eng.on_message(chan_data(ts=2000))  # what comes in after it is on again is answered
        await settle(eng)
        assert len(sent) == replies + 1

    @pytest.mark.parametrize("own", [True, False])
    @pytest.mark.parametrize("off", ["channels", "commands", "enabled"])
    @pytest.mark.parametrize("text", ["ping", "ask is it on?"])
    async def test_off_when_it_came_in_stays_unanswered(
        self,
        bot_db,  # noqa: F811
        own,
        off,
        text,
    ):
        """Switched on while it waits is on for the next message, and nothing was used up."""
        on = on_settings(commands={"ask": True})
        was = {"channels": {}, "commands": {text.split()[0]: False}, "enabled": False}[off]
        eng, clock, sent = make_engine(on_settings(**{"commands": {"ask": True}, off: was}))
        with_radio(eng)
        eng.llm = SimpleNamespace(ask=AsyncMock(return_value=LlmResult(ok=True, text="Yes.")))

        async def switched_on_meanwhile(_seconds):
            eng.sleep = clock.sleep
            await eng.set_settings(on)

        if own:
            eng.sleep = switched_on_meanwhile
            eng.on_own_send(chan_data(text, outgoing=True), 7)
        else:
            async with eng._decide_lock:  # one before it is being answered
                eng.on_message(chan_data(text, sender="Ada"))
                await eng.set_settings(on)
        await settle(eng)
        assert eng.settings == on and sent == []
        eng.llm.ask.assert_not_awaited()
        assert await store.llm_calls_on(eng.day(on), store.GLOBAL) == 0
        # no time has passed: a limit used by the first one would hold this one back
        eng.on_message(chan_data(text, sender="Ada", ts=2000))
        await settle(eng)
        assert len(sent) == 1

    async def test_the_settings_before_they_were_loaded_count_too(self, bot_db):  # noqa: F811
        eng, clock, sent = make_engine(on_settings(enabled=False))
        with_radio(eng)
        await eng.set_settings(on_settings(enabled=False))
        eng.settings = None  # right after a restart

        async def waited(_seconds):
            eng.sleep = clock.sleep
            await eng.set_settings(on_settings())

        eng.sleep = waited
        eng.on_own_send(chan_data(outgoing=True), 7)
        await settle(eng)
        assert sent == [] and eng.settings.enabled

    async def test_two_radios_with_the_same_words_in_the_same_second(self, bot_db):  # noqa: F811
        eng, _, sent = make_engine(on_settings(limits=NO_GAPS))
        with_radio(eng)
        eng.on_own_send(chan_data(outgoing=True, sender="Base"), 7)
        eng.on_own_send(chan_data(outgoing=True, sender="Boat"), 8)
        await settle(eng)
        assert sorted(ctx.own_radio for ctx, _ in sent) == [7, 8]

    async def test_only_commands_and_never_replies(self, bot_db):  # noqa: F811
        eng, _, sent = make_engine(on_settings(limits=NO_GAPS))
        with_radio(eng)
        eng.on_own_send(chan_data("good evening", outgoing=True), 7)
        eng.on_own_send(chan_data("[bot] ping", outgoing=True), 7)
        eng.on_message(chan_data(outgoing=True))  # from the bot's own radio
        assert eng._tasks == set()
        assert sent == []

    async def test_never_raises_into_the_send(self, bot_db):  # noqa: F811
        eng, _, sent = make_engine(on_settings())

        async def broken():
            raise RuntimeError("no database")

        eng.own_radios = broken
        eng.heard_paths = lambda _id: broken()
        eng.on_own_send({}, 7)
        eng.on_own_send(chan_data(outgoing=True), 7)
        await settle(eng)
        assert sent == []


class TestStore:
    async def test_own_radios_are_the_extra_ones(self, profile, test_db):  # noqa: F811
        assert await _own_radios() == []
        rid = await add_ready(profile, "Travel", await profile.new_link(4))
        rows = await _own_radios()
        assert [r["id"] for r in rows] == [rid]
        assert len(rows[0]["pubkey"]) == 64 and rows[0]["name"]

    async def test_default_radio(self, profile, test_db):  # noqa: F811
        rid = await add_ready(profile, "Travel", await profile.new_link(4))
        async with api_client() as c:
            assert (await c.get("/api/othex/radios")).json()["default_radio_id"] is None
            r = await c.patch("/api/othex/radios/default", json={"radio_id": rid})
            assert r.status_code == 200
            assert (await c.get("/api/othex/radios")).json()["default_radio_id"] == rid
            r = await c.patch("/api/othex/radios/default", json={"radio_id": 999})
            assert r.status_code == 404
            assert (await c.get("/api/othex/radios")).json()["default_radio_id"] == rid
            await c.delete(f"/api/othex/radios/{rid}")  # removed: back to auto
            assert (await c.get("/api/othex/radios")).json()["default_radio_id"] is None
        rid = await add_ready(profile, "Travel", await profile.new_link(5))
        assert await radio_store.set_default_radio(rid)
        assert await radio_store.set_default_radio(None)
        assert await radio_store.get_default_radio() is None

    async def test_a_default_radio_that_is_switched_off(self, profile, test_db):  # noqa: F811
        """It is still a radio of the profile, and the answer says what is wrong with it."""
        await ContactRepository.upsert({"public_key": ADA, "name": "Ada", "type": 1})
        off = {"label": "Travel", "transport": "tcp", "address": "192.0.2.7", "port": 5000}
        rid = (await profile.add(**off, enabled=False))["id"]
        await radio_store.set_default_radio(rid)
        body = {"destination": ADA, "text": "hi", "follow_default": True}

        async def answer(client):
            res = await client.post("/api/othex/radios/send/direct", json=body)
            return res.status_code, res.json()["detail"]

        async with api_client() as c:
            assert await answer(c) == (423, "Travel is switched off")
            await profile.update(rid, label="Truck")
            assert await answer(c) == (423, "Truck is switched off")
            await profile.stop()
            await profile.start()
            assert await answer(c) == (423, "Truck is switched off")
            assert (await c.delete(f"/api/othex/radios/{rid}")).status_code == 200
            with pytest.raises(HTTPException) as gone:
                profile.pick_for_channel(rid)
            assert gone.value.status_code == 404

    async def test_a_page_that_follows_the_default_sends_with_the_one_saved_now(
        self,
        profile,  # noqa: F811
        test_db,
        monkeypatch,
    ):
        """The page may still show the default from before another device changed it."""
        from app.othex import radios_api

        asked = []

        async def for_dm(_key, picked=None):
            asked.append(picked)
            raise HTTPException(status_code=409, detail="stop here")

        def for_channel(picked=None, _key=None):
            asked.append(picked)
            raise HTTPException(status_code=409, detail="stop here")

        rid = (await radio_store.add_radio("Travel", "tcp", "192.0.2.7", 5000, False))["id"]
        await ContactRepository.upsert({"public_key": ADA, "name": "Ada", "type": 1})
        key = fake.hashtag_key("#bot").hex().upper()
        await ChannelRepository.upsert(key=key, name="#bot")
        monkeypatch.setattr(radios_api.manager, "pick_for_dm", for_dm)
        monkeypatch.setattr(radios_api.manager, "pick_for_channel", for_channel)
        async with api_client() as c:

            async def send(**more):
                asked.clear()
                for path, to in (
                    ("direct", {"destination": ADA}),
                    ("channel", {"channel_key": key}),
                ):
                    r = await c.post(
                        f"/api/othex/radios/send/{path}", json={"text": "hi", **to, **more}
                    )
                    assert r.status_code == 409, r.text
                return asked

            assert await send(follow_default=True) == [None, None]  # none is set
            await c.patch("/api/othex/radios/default", json={"radio_id": rid})
            assert await send(follow_default=True) == [rid, rid]
            assert await send(radio_id=None) == [None, None]  # Auto was picked there
            assert await send(radio_id=77, follow_default=True) == [77, 77]

    async def test_channel_send_through_an_extra_radio_reaches_the_bot(
        self,
        profile,  # noqa: F811
        test_db,
        monkeypatch,
    ):
        from app.othex.bot.engine import engine

        seen = []
        monkeypatch.setattr(
            engine, "on_own_send", lambda data, rid, saved: seen.append((data, rid))
        )
        fl = await profile.new_link(6, read_only=False)
        rid = await add_ready(profile, "Travel", fl)
        key = fake.hashtag_key("#bot").hex().upper()
        await ChannelRepository.upsert(key=key, name="#bot")
        async with api_client() as c:
            r = await c.post(
                "/api/othex/radios/send/channel",
                json={"channel_key": key, "text": "ping", "radio_id": rid},
            )
        assert r.status_code == 200, r.text
        (data, radio_id) = seen[0]
        assert radio_id == rid and data["type"] == "CHAN" and data["outgoing"]
        assert data["sender_name"] and data["text"] == f"{data['sender_name']}: ping"

        def broken(_data, _rid, _saved):
            raise RuntimeError("no bot")

        monkeypatch.setattr(engine, "on_own_send", broken)
        async with api_client() as c:  # it is on air: the bot's trouble is no failed send
            r = await c.post(
                "/api/othex/radios/send/channel",
                json={"channel_key": key, "text": "ping", "radio_id": rid},
            )
        assert r.status_code == 200, r.text

    @pytest.mark.parametrize("when", ["during the send", "before the bot is told"])
    async def test_switched_off_and_on_during_the_send_counts(
        self,
        profile,  # noqa: F811
        bot_db,  # noqa: F811
        monkeypatch,
        when,
    ):
        import app.othex.bot.engine as bot_engine
        from app.othex import radios_api

        key = fake.hashtag_key("#bot").hex().upper()
        on = on_settings(channels={key: {"enabled": True}}, limits=NO_GAPS)
        eng, _, sent = make_engine(on)
        with_radio(eng)
        monkeypatch.setattr(bot_engine, "engine", eng)
        flips = []

        async def flip():
            flips.append(when)
            await eng.set_settings(on_settings(limits=NO_GAPS, channels={}))
            await eng.set_settings(on)

        record, get = radios_api._record_sent, MessageRepository.get_by_id

        async def record_sent(*args):
            if when == "during the send" and not flips:
                await flip()
            await record(*args)

        async def get_by_id(message_id):
            if when == "before the bot is told" and not flips:
                await flip()
            return await get(message_id)

        fl = await profile.new_link(6, read_only=False)
        rid = await add_ready(profile, "Travel", fl)
        await ChannelRepository.upsert(key=key, name="#bot")
        monkeypatch.setattr(radios_api, "_record_sent", record_sent)
        monkeypatch.setattr(MessageRepository, "get_by_id", get_by_id)
        async with api_client() as c:
            for answers in (0, 1):  # the second one came in while it was on
                r = await c.post(
                    "/api/othex/radios/send/channel",
                    json={"channel_key": key, "text": "ping", "radio_id": rid},
                )
                assert r.status_code == 200, r.text
                await settle(eng)
                assert len(sent) == answers
        assert flips == [when] and eng._saved_since == {}

    async def test_resend_as_new_reaches_the_bot_too(
        self,
        profile,  # noqa: F811
        test_db,
        monkeypatch,
    ):
        from app.othex.bot.engine import engine

        seen = []
        monkeypatch.setattr(
            engine, "on_own_send", lambda data, rid, saved: seen.append((data, rid))
        )
        fl = await profile.new_link(6, read_only=False)
        rid = await add_ready(profile, "Travel", fl)
        key = fake.hashtag_key("#bot").hex().upper()
        await ChannelRepository.upsert(key=key, name="#bot")
        async with api_client() as c:
            r = await c.post(
                "/api/othex/radios/send/channel",
                json={"channel_key": key, "text": "ping", "radio_id": rid},
            )
            first = r.json()["id"]
            url = f"/api/othex/radios/send/resend/{first}"
            r = await c.post(url)  # the same message again: nothing new for the bot
            assert r.status_code == 200 and len(seen) == 1, r.text
            r = await c.post(url, params={"new_timestamp": True})
        assert r.status_code == 200, r.text
        assert [rid_ for _, rid_ in seen] == [rid, rid]
        assert seen[1][0]["id"] == r.json()["message_id"] != first

        def broken(_data, _rid, _saved):
            raise RuntimeError("no bot")

        monkeypatch.setattr(engine, "on_own_send", broken)
        async with api_client() as c:  # it is on air: the bot's trouble is no failed send
            r = await c.post(url, params={"new_timestamp": True})
        assert r.status_code == 200, r.text

    async def test_resend_from_a_radio_without_a_link(
        self,
        profile,  # noqa: F811
        test_db,
        monkeypatch,
    ):
        """Switched off or just being changed is not removed: the answer says which it is."""
        fl = await profile.new_link(6, read_only=False)
        rid = await add_ready(profile, "Travel", fl)
        key = fake.hashtag_key("#bot").hex().upper()
        await ChannelRepository.upsert(key=key, name="#bot")
        async with api_client() as c:
            r = await c.post(
                "/api/othex/radios/send/channel",
                json={"channel_key": key, "text": "ping", "radio_id": rid},
            )
            url = f"/api/othex/radios/send/resend/{r.json()['id']}"

            async def answer():
                res = await c.post(url, params={"new_timestamp": True})
                return res.status_code, res.json()["detail"]

            stop, during, listed = profile.links[rid].stop, [], []

            async def auto():
                for pick in (profile.pick_for_channel, lambda: profile.pick_for_dm(ADA)):
                    with pytest.raises(HTTPException) as no:
                        if inspect.isawaitable(got := pick()):
                            await got
                    yield no.value.status_code, no.value.detail

            async def slow_stop():
                during.append(await answer())
                row = await profile.status_of(rid)
                listed.append((row["starting"], row["online"], row["ready"]))
                during.extend([why async for why in auto()])
                await stop()

            monkeypatch.setattr(profile.links[rid], "stop", slow_stop)
            await profile.update(rid, enabled=True)
            assert during == [(423, "Travel is still starting")] * 3
            assert listed == [(True, False, False)]
            await profile.update(rid, enabled=False)
            assert await answer() == (423, "Travel is switched off")
            await profile.remove(rid)
            code, why = await answer()
            assert code == 409 and "no longer in the profile" in why

    @pytest.mark.parametrize("linked,why", [(True, "is still starting"), (False, "is offline")])
    async def test_the_main_radio_says_why_it_takes_nothing(
        self,
        profile,  # noqa: F811
        monkeypatch,
        linked,
        why,
    ):
        rt = SimpleNamespace(
            is_connected=linked, is_setup_in_progress=False, is_setup_complete=False
        )
        monkeypatch.setattr(profile, "_primary_runtime", lambda: rt)
        with pytest.raises(HTTPException) as no:
            profile.pick_for_channel(profile.primary_id)
        assert (no.value.status_code, no.value.detail) == (423, f"The main radio {why}")
        why = f"The main radio {why}" if linked else "No radio is online"
        for pick in (profile.pick_for_channel, lambda: profile.pick_for_dm(ADA)):  # Auto
            with pytest.raises(HTTPException) as no:
                if inspect.isawaitable(got := pick()):
                    await got
            assert (no.value.status_code, no.value.detail) == (423, why)

    async def test_the_name_of_a_radio_says_nothing_about_it(self, profile, monkeypatch):  # noqa: F811
        """Only one that really starts gives Auto its reason."""
        off = SimpleNamespace(online=False, ready=False, label="Boat still starting")
        soon = SimpleNamespace(online=True, ready=False, label="Travel")
        monkeypatch.setattr(profile, "links", {5: off})
        monkeypatch.setattr(profile, "no_link", {7: ("Hut still starting is switched off", False)})
        with pytest.raises(HTTPException) as no:
            profile.pick_for_channel()
        assert no.value.detail == "No radio is online"
        profile.links[6] = soon
        with pytest.raises(HTTPException) as no:
            profile.pick_for_channel()
        assert no.value.detail == "Travel is still starting"
        profile.links.clear()

    async def test_a_default_no_radio_can_have_is_refused(self, profile, test_db):  # noqa: F811
        async with api_client() as c:
            for bad in (0, -1, 2**63, 10**30):
                r = await c.patch("/api/othex/radios/default", json={"radio_id": bad})
                assert r.status_code == 422, bad


class TestNoLongerOwn:
    """A radio that left the profile loses its access at once, also for a waiting reply."""

    async def test_removed_while_the_reply_waits(self, bot_db):  # noqa: F811
        eng, _, sent = make_engine(on_settings(dm_enabled=False, dm_allow=[]))
        with_radio(eng)
        assert (await eng.handle(dm_data())).decision == policy.REPLIED
        ctx = sent[0][0]
        assert eng.gate_now(ctx) is None
        radio_store._key_now[7] = None  # what delete_radio leaves behind
        assert "direct messages are off" in eng.gate_now(ctx)[1]

    async def test_another_radio_took_its_place(self, bot_db):  # noqa: F811
        eng, _, sent = make_engine(on_settings(dm_enabled=False, dm_allow=[]))
        with_radio(eng)
        await eng.handle(dm_data())
        radio_store._key_now[7] = ADA
        assert eng.gate_now(sent[0][0]) is not None

    async def test_the_store_keeps_track(self, profile, test_db):  # noqa: F811
        rid = await add_ready(profile, "Travel", await profile.new_link(4))
        key = (await radio_store.get_radio(rid))["pubkey"]
        assert radio_store.still_own(rid, key.upper())
        assert not radio_store.still_own(rid, None)
        named = (await radio_store.get_radio(rid))["name"]
        await radio_store.set_identity(rid, key, None, 1)  # the same radio: its name stays
        assert named and (await radio_store.get_radio(rid))["name"] == named
        await radio_store.set_identity(rid, "AB" * 32, None, 1)
        assert (await radio_store.get_radio(rid))["name"] is None  # that was the other one's
        assert radio_store.still_own(rid, "ab" * 32) and not radio_store.still_own(rid, key)
        await radio_store.delete_radio(rid)
        await radio_store.set_identity(rid, key, None, 2)  # a late write from its link
        assert not radio_store.still_own(rid, key)

    async def test_moved_to_another_connection(self, profile, test_db):  # noqa: F811
        """Until the radio there has said who it is, the old one's key gives no rights."""
        fl = await profile.new_link(4)
        rid = await add_ready(profile, "Travel", fl)
        row = await radio_store.get_radio(rid)
        key = row["pubkey"]
        same = {k: row[k] for k in ("transport", "address", "port")}
        await profile.update(rid, label="Trip")
        assert radio_store.still_own(rid, key)
        await profile.update(rid, **same)  # the same connection: still the same radio
        assert radio_store.still_own(rid, key)
        await profile.update(rid, address="127.0.0.1", port=9)  # nobody answers there
        assert not radio_store.still_own(rid, key)
        assert (await radio_store.get_radio(rid))["pubkey"] is None
        assert all(r["id"] != rid for r in await _own_radios())
        await profile.update(rid, **same)
        await until(lambda: radio_store.still_own(rid, key))
        assert (await radio_store.get_radio(rid))["pubkey"] == key

    async def test_what_the_radio_before_could_reach_is_forgotten(self, profile, test_db):  # noqa: F811
        """Another radio on that connection has routes and messages of its own."""
        rid = await radio_store.add_radio("Travel", "tcp", "192.0.2.1", 5000, enabled=False)
        rid = rid["id"]
        old = int(time.time()) - 60

        async def reached():
            """A route and a DM of ``ADA``, as this radio had them a minute ago."""
            async with radio_store.db.tx() as conn:
                await conn.execute(
                    "INSERT OR REPLACE INTO othex_radio_contacts "
                    "(radio_id, public_key, out_path_len, path_updated_at) VALUES (?, ?, 1, ?)",
                    (rid, ADA, old),
                )

        mid = await MessageRepository.create(
            msg_type="PRIV", text="hi", conversation_key=ADA, sender_timestamp=1, received_at=old
        )
        await radio_store.record_heard(mid, rid, "received", heard_at=old)
        await reached()
        await radio_store.set_identity(rid, TRAVEL, "Base", old)  # the first name it gives
        assert await radio_store.contact_freshness(ADA, None) == {rid: old}
        await radio_store.update_radio(rid, label="Trip")
        await radio_store.set_identity(rid, TRAVEL, "Base", old)
        assert await radio_store.contact_freshness(ADA, None) == {rid: old}

        await radio_store.update_radio(rid, port=5001)
        assert await radio_store.contact_freshness(ADA, None) == {}
        assert await radio_store.radio_heard(mid, rid)  # the history stays
        await radio_store.set_identity(rid, TRAVEL, "Base", old)

        await reached()
        await radio_store.set_identity(rid, "ef" * 32, "Boat", old)  # another one answers there
        assert await radio_store.contact_freshness(ADA, None) == {}
        await radio_store.record_heard(mid, rid, "received", "aa", 1, heard_at=old + 3600)
        assert await radio_store.contact_freshness(ADA, None) == {rid: old + 3600}

    @pytest.mark.parametrize("change", ["another key", "another address"])
    async def test_a_replaced_main_radio_starts_without_the_old_routes(
        self,
        profile,  # noqa: F811
        test_db,
        change,
    ):
        """The core app's own learned route belongs to the radio that learned it."""
        first = await radio_store.ensure_primary("tcp", "192.0.2.1", 5000)
        await radio_store.set_identity(first, TRAVEL, "Base", 1)
        async with test_db.tx() as conn:  # in place for long, not just now
            await conn.execute("DELETE FROM othex_settings WHERE key LIKE 'radio_new_since:%'")
        learned = int(time.time()) - 60
        await ContactRepository.upsert({"public_key": ADA, "name": "Ada", "type": 1})

        async def route_at(when):
            async with test_db.tx() as conn:
                await conn.execute(
                    "UPDATE contacts SET direct_path = 'aa', direct_path_len = 1, "
                    "direct_path_hash_mode = 0, direct_path_updated_at = ? WHERE public_key = ?",
                    (when, ADA),
                )

        async def path():
            """What a message to ``ADA`` tells the radio now."""
            contact = await ContactRepository.get_by_key(ADA)
            data = (await profile.contact_for_radio(contact, first)).to_radio_dict()
            return data["out_path"], data["out_path_len"]

        await route_at(learned)
        await radio_store.ensure_primary("tcp", "192.0.2.1", 5000)  # a restart changes nothing
        await radio_store.set_identity(first, TRAVEL, "Base", 1)
        assert await radio_store.contact_freshness(ADA, first) == {first: learned}
        assert await path() == ("aa", 1)
        if change == "another key":
            await radio_store.set_identity(first, "ef" * 32, "Boat", 2)
        else:
            await radio_store.ensure_primary("tcp", "192.0.2.9", 5000)
        assert await radio_store.contact_freshness(ADA, first) == {}
        assert await path() == ("", -1)
        await route_at(learned + 3600)  # learned by the one there now
        assert await radio_store.contact_freshness(ADA, first) == {first: learned + 3600}
        assert await path() == ("aa", 1)
        async with test_db.tx() as conn:  # a route set by hand stays
            await conn.execute(
                "UPDATE contacts SET route_override_path = 'bb', route_override_len = 1, "
                "route_override_hash_mode = 0 WHERE public_key = ?",
                (ADA,),
            )
        await radio_store.set_identity(first, "ab" * 32, "Boat 2", 3)
        assert await path() == ("bb", 1)

    @pytest.mark.parametrize("sender", ["chat", "radio pick", "bot"])
    @pytest.mark.parametrize("then", ["another radio", "a new route"])
    async def test_a_message_that_waited_for_the_radio_takes_its_routes(
        self,
        bot_db,  # noqa: F811
        profile,  # noqa: F811
        monkeypatch,
        sender,
        then,
    ):
        """The contact is read before the wait; the route counts that is there after it."""
        from app.models import SendDirectMessageRequest
        from app.routers import messages

        first = await radio_store.ensure_primary("tcp", "192.0.2.1", 5000)
        profile.primary_id = first
        await radio_store.set_identity(first, TRAVEL, "Base", 1)
        await ContactRepository.upsert(
            {
                "public_key": ADA,
                "name": "Ada",
                "type": 1,
                "direct_path": "aa",
                "direct_path_len": 1,
                "direct_path_hash_mode": 0,
            }
        )
        ok = MagicMock(type="ok", payload={})
        mc = MagicMock(self_info={"public_key": TRAVEL, "name": "Base"})
        mc.commands.add_contact = AsyncMock(return_value=ok)
        mc.commands.send_msg = AsyncMock(return_value=ok)
        mc.get_contact_by_key_prefix = MagicMock(return_value=None)

        class Main:
            is_connected = is_setup_complete = True
            is_setup_in_progress = False
            meshcore = mc

            def require_connected(self):
                return mc

            @asynccontextmanager
            async def radio_operation(self, *_a, **_k):
                if then == "another radio":  # noted while this one waited
                    mc.self_info = {"public_key": "ef" * 32, "name": "Boat"}
                else:
                    async with bot_db.tx() as conn:
                        await conn.execute("UPDATE contacts SET direct_path = 'cc'")
                yield mc

        main = Main()
        monkeypatch.setattr(profile, "_primary_runtime", lambda: main)
        monkeypatch.setattr(messages, "radio_manager", main)
        if sender == "chat":
            await messages.send_direct_message(
                SendDirectMessageRequest(destination=ADA, text="hello")
            )
        elif sender == "radio pick":
            async with api_client() as c:
                body = {"destination": ADA, "text": "hello", "radio_id": first}
                r = await c.post("/api/othex/radios/send/direct", json=body)
                assert r.status_code == 200, r.text
        else:
            eng, _, _ = make_engine(on_settings())
            await eng._send_with(main, SimpleNamespace(is_dm=True, sender_key=ADA), "hello")
        sent = mc.commands.send_msg.await_args.kwargs["dst"]
        told = mc.commands.add_contact.await_args.args[0]
        route = ("", -1) if then == "another radio" else ("cc", 1)
        assert (sent["out_path"], sent["out_path_len"]) == route
        assert (told["out_path"], told["out_path_len"]) == route

    @pytest.mark.parametrize("started", [True, False])
    async def test_the_first_message_at_a_new_main_radio_counts(
        self,
        profile,  # noqa: F811
        test_db,
        started,
    ):
        """Setup notes which radio it is, before anyone looks at the list of radios."""

        async def message(at):
            return await MessageRepository.create(
                msg_type="PRIV",
                text=f"at {at}",
                conversation_key=ADA,
                sender_timestamp=at,
                received_at=at,
            )

        await ContactRepository.upsert({"public_key": ADA, "name": "Ada", "type": 1})
        first = await radio_store.ensure_primary(*radios.primary_connection())
        await radio_store.set_identity(first, TRAVEL, "Base", 1)
        async with test_db.tx() as conn:  # in place for long, not just now
            await conn.execute("DELETE FROM othex_settings WHERE key LIKE 'radio_new_since:%'")
        old = await message(100)
        await radio_store.record_heard(old, first, "received", "aa", 1, heard_at=100)
        profile.primary_id = first if started else None
        await profile.note_main_radio(MagicMock())  # told nothing yet: nothing changes
        assert await radio_store.contact_freshness(ADA, first) == {first: 100}

        new = SimpleNamespace(self_info={"public_key": "ef" * 32, "name": "Boat"})
        await profile.note_main_radio(new)
        assert profile.primary_id == first
        row = await radio_store.get_radio(first)
        assert (row["pubkey"], row["name"]) == ("ef" * 32, "Boat")
        assert await radio_store.contact_freshness(ADA, first) == {}
        now = int(time.time())  # it hears Ada right away
        mid = await message(now)
        await radio_store.record_heard(mid, first, "received", "bb", 1, heard_at=now)
        await profile._refresh_primary_identity()  # a later look at the list keeps it
        assert await radio_store.contact_freshness(ADA, first) == {first: now}

    async def test_a_new_main_radio_does_not_show_the_old_ones_battery(
        self,
        profile,  # noqa: F811
        monkeypatch,
    ):
        from app.services import radio_stats

        def main(key):
            return SimpleNamespace(self_info={"public_key": key, "name": "Boat"})

        await profile.note_main_radio(main(TRAVEL))
        monkeypatch.setattr(radio_stats, "_latest_stats", {"battery_mv": 4100})
        profile._primary_rx = 100
        await profile.note_main_radio(main(TRAVEL.upper()))  # just a reconnect
        assert radio_stats.get_latest_radio_stats() == {"battery_mv": 4100}
        assert profile._primary_rx == 100
        await profile.note_main_radio(main("ef" * 32))
        assert radio_stats.get_latest_radio_stats() == {}
        assert profile._primary_rx is None

    async def test_the_pick_knows_the_main_radio_that_is_there_now(
        self,
        profile,  # noqa: F811
        test_db,
        monkeypatch,
    ):
        """Nobody asked for the list of radios since another one took its place."""
        asked = []

        async def refresh():
            asked.append("identity")

        async def freshness(*_a):
            asked.append("routes")
            return {}

        monkeypatch.setattr(profile, "_refresh_primary_identity", refresh)
        monkeypatch.setattr(profile, "_online_ids", lambda: [1])
        monkeypatch.setattr(radio_store, "contact_freshness", freshness)
        assert await profile.pick_for_dm(ADA) == 1
        assert asked == ["identity", "routes"]

    async def test_a_move_and_the_lost_key_are_one_change(self, profile, test_db, monkeypatch):  # noqa: F811
        rid = (await radio_store.add_radio("Travel", "tcp", "192.0.2.1", 5000, enabled=False))["id"]
        await radio_store.set_identity(rid, TRAVEL, "Base", 1)

        async def broken(_conn, _rid):
            raise RuntimeError("disk full")

        monkeypatch.setattr(radio_store, "_forget_reach", broken)
        with pytest.raises(RuntimeError):
            await radio_store.update_radio(rid, port=5001)
        row = await radio_store.get_radio(rid)
        assert (row["port"], row["pubkey"]) == (5000, TRAVEL)
        assert radio_store.still_own(rid, TRAVEL)

    async def test_an_id_no_radio_can_have_is_refused(self, profile, test_db):  # noqa: F811
        async with api_client() as c:
            for bad in (0, 2**63, 10**30):
                url = f"/api/othex/radios/{bad}"
                assert (await c.patch(url, json={"label": "x"})).status_code == 422
                assert (await c.delete(url)).status_code == 422
                body = {"destination": "ab" * 32, "text": "hi", "radio_id": bad}
                r = await c.post("/api/othex/radios/send/direct", json=body)
                assert r.status_code == 422
            r = await c.patch("/api/othex/radios/999", json={"label": "x"})
            assert r.status_code == 404


async def test_bot_status_counts_own_radios(monkeypatch, bot_db):  # noqa: F811
    from app.othex.bot import router
    from app.othex.bot.engine import engine

    async def own():
        return [{"id": 7, "pubkey": TRAVEL, "name": "Base"}]

    monkeypatch.setattr(engine, "own_radios", own)
    assert (await router._status(on_settings()))["own_radios"] == 1


pytestmark = pytest.mark.asyncio
