"""Othex 1.1: last-message previews for the chat list."""

from __future__ import annotations

import time

import pytest

from app.othex import chatlist, msgdelete, radio_store
from app.repository import ChannelRepository, MessageRepository

CHAN = "AB" * 16
PEER = "cd" * 32
MY_KEY = "ee" * 32


@pytest.fixture
async def cdb(test_db, monkeypatch):
    monkeypatch.setattr(chatlist, "db", test_db)
    monkeypatch.setattr(msgdelete, "db", test_db)
    monkeypatch.setattr(radio_store, "db", test_db)
    msgdelete._reset_for_tests()
    await radio_store.ensure_schema()
    await msgdelete.ensure_schema()
    monkeypatch.setattr(msgdelete, "_broadcast", lambda e, d: None)

    async def ids():
        return {MY_KEY}, {"MyNode"}

    monkeypatch.setattr(msgdelete, "own_identities", ids)
    yield test_db
    msgdelete._reset_for_tests()


async def _msg(msg_type, key, text, ts, outgoing=False, sender_name=None):
    return await MessageRepository.create(
        msg_type=msg_type,
        text=text,
        conversation_key=key,
        sender_timestamp=ts,
        received_at=ts,
        outgoing=outgoing,
        sender_name=sender_name,
    )


async def test_newest_message_per_conversation(cdb):
    now = int(time.time())
    await ChannelRepository.upsert(key=CHAN, name="#ridge")
    await _msg("CHAN", CHAN, "Rowan Vale: first", now - 50, sender_name="Rowan Vale")
    await _msg("CHAN", CHAN, "Ivy Moss: second", now - 10, sender_name="Ivy Moss")
    await _msg("PRIV", PEER, "x" * 400, now - 5, outgoing=True)
    previews = await chatlist.latest_previews()
    chan = previews[f"channel-{CHAN}"]
    assert chan["text"] == "Ivy Moss: second"
    assert chan["sender_name"] == "Ivy Moss"
    assert chan["received_at"] == now - 10
    dm = previews[f"contact-{PEER}"]
    assert dm["outgoing"] is True
    assert len(dm["text"]) == chatlist.PREVIEW_CHARS


async def test_an_older_message_inserted_later_is_not_the_preview(cdb):
    now = int(time.time())
    await ChannelRepository.upsert(key=CHAN, name="#ridge")
    today = await _msg("CHAN", CHAN, "Ivy Moss: today", now - 10, sender_name="Ivy Moss")
    # history decrypted afterwards: a higher id with yesterday's time
    late = await _msg("CHAN", CHAN, "Rowan Vale: yesterday", now - 86_400)
    assert late > today
    chan = (await chatlist.latest_previews())[f"channel-{CHAN}"]
    assert chan["text"] == "Ivy Moss: today"
    assert chan["id"] == today


async def test_same_time_messages_pick_the_higher_id(cdb):
    now = int(time.time())
    await ChannelRepository.upsert(key=CHAN, name="#ridge")
    await _msg("CHAN", CHAN, "Ivy Moss: one", now - 10)
    second = await _msg("CHAN", CHAN, "Ivy Moss: two", now - 10)
    chan = (await chatlist.latest_previews())[f"channel-{CHAN}"]
    assert chan["id"] == second


async def test_deleted_and_blocked_messages_are_skipped(cdb):
    now = int(time.time())
    await ChannelRepository.upsert(key=CHAN, name="#ridge")
    await _msg("CHAN", CHAN, "Rowan Vale: keep", now - 30, sender_name="Rowan Vale")
    mine = await _msg("CHAN", CHAN, "MyNode: oops", now - 20, outgoing=True)
    await _msg("CHAN", CHAN, "Spammer: buy", now - 10, sender_name="Spammer")
    await msgdelete.delete_message(mine)
    previews = await chatlist.latest_previews(blocked_names=["Spammer"])
    assert previews[f"channel-{CHAN}"]["text"] == "Rowan Vale: keep"


async def test_channel_activity_counts_each_hour_of_the_week(cdb):
    now = 1_800_000_000 + 1800  # half past an hour
    hour = now // 3600 * 3600
    await ChannelRepository.upsert(key=CHAN, name="#ridge")
    await _msg("CHAN", CHAN, "a", now - 60)
    await _msg("CHAN", CHAN, "b", now - 120)
    await _msg("CHAN", CHAN, "c", hour - 3600 + 5)
    await _msg("CHAN", CHAN, "old", now - 8 * 86400)
    await _msg("CHAN", "CD" * 16, "elsewhere", now - 60)
    gone = await _msg("CHAN", CHAN, "MyNode: deleted", now - 30, outgoing=True)
    await msgdelete.delete_message(gone)

    act = await chatlist.channel_activity(CHAN.lower(), now=now)
    assert len(act["hourly"]) == chatlist.ACTIVITY_HOURS
    assert act["first_hour"] == hour - (chatlist.ACTIVITY_HOURS - 1) * 3600
    assert act["hourly"][-1] == 2
    assert act["hourly"][-2] == 1
    assert sum(act["hourly"]) == 3
