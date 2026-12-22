"""Othex: delete our own sent messages from the archive (soft delete, undo, purge)."""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from meshcore import EventType

import app.services.message_send as message_send_service
from app.othex import meshobs, msgdelete, onair, radio_store
from app.repository import (
    AppSettingsRepository,
    ChannelRepository,
    MessageRepository,
    RawPacketRepository,
)
from app.repository.settings import StatisticsRepository

CHAN = "AB" * 16
PEER = "cd" * 32
MY_KEY = "ee" * 32
OTHER_RADIO_KEY = "f1" * 32


@pytest.fixture
async def mdb(test_db, monkeypatch):
    """Test DB with the Othex tables, an empty deleted-id mirror and captured broadcasts."""
    monkeypatch.setattr(msgdelete, "db", test_db)
    monkeypatch.setattr(radio_store, "db", test_db)
    msgdelete._reset_for_tests()
    await radio_store.ensure_schema()
    await msgdelete.ensure_schema()
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(msgdelete, "_broadcast", lambda e, d: events.append((e, d)))

    async def no_identities():
        return {MY_KEY, OTHER_RADIO_KEY}, {"MyNode", "MyOtherNode"}

    monkeypatch.setattr(msgdelete, "own_identities", no_identities)
    test_db.events = events
    yield test_db
    msgdelete._reset_for_tests()


async def _chan(text="MyNode: hello", outgoing=True, sender_name=None, sender_key=None, ts=None):
    now = ts or int(time.time())
    await ChannelRepository.upsert(key=CHAN, name="#test")
    return await MessageRepository.create(
        msg_type="CHAN",
        text=text,
        conversation_key=CHAN,
        sender_timestamp=now,
        received_at=now,
        outgoing=outgoing,
        sender_name=sender_name,
        sender_key=sender_key,
    )


async def _dm(text="hi there", outgoing=True, conversation_key=PEER, sender_key=None, ts=None):
    now = ts or int(time.time())
    return await MessageRepository.create(
        msg_type="PRIV",
        text=text,
        conversation_key=conversation_key,
        sender_timestamp=now,
        received_at=now,
        outgoing=outgoing,
        sender_key=sender_key,
    )


async def _ids(**kw) -> list[int]:
    return [m.id for m in await MessageRepository.get_all(**kw)]


# ------------------------------------------------------------------ own only


async def test_refuses_someone_elses_message(mdb):
    theirs = await _chan(text="Bob: hey", outgoing=False, sender_name="Bob", sender_key="b0" * 32)
    their_dm = await _dm(text="from bob", outgoing=False)
    for mid in (theirs, their_dm):
        with pytest.raises(HTTPException) as exc:
            await msgdelete.delete_message(mid)
        assert exc.value.status_code == 403
        assert exc.value.detail == msgdelete.NOT_OWN_DETAIL
    assert not msgdelete.deleted_ids()
    assert mdb.events == []


async def test_missing_message_is_404(mdb):
    with pytest.raises(HTTPException) as exc:
        await msgdelete.delete_message(987654)
    assert exc.value.status_code == 404


async def test_other_radios_copies_count_as_own(mdb):
    # a channel send of ours from outside this app, stored with our other radio's key
    by_key = await _chan(
        text="MyOtherNode: keyed",
        outgoing=False,
        sender_name="MyOtherNode",
        sender_key=OTHER_RADIO_KEY,
    )
    # a DM from our other radio, stored on the receiving radio
    dm_between = await _dm(text="radio to radio", outgoing=False, conversation_key=OTHER_RADIO_KEY)
    dm_keyed = await _dm(
        text="radio to radio 2",
        outgoing=False,
        conversation_key=OTHER_RADIO_KEY,
        sender_key=OTHER_RADIO_KEY,
    )
    for mid in (by_key, dm_between, dm_keyed):
        result = await msgdelete.delete_message(mid)
        assert result["message_id"] == mid


async def test_same_name_is_not_enough(mdb):
    """Anyone can call themselves MyNode: without our key the message is not ours."""
    no_key = await _chan(text="MyNode: impostor", outgoing=False, sender_name="MyNode")
    other_key = await _chan(
        text="MyNode: impostor 2", outgoing=False, sender_name="MyNode", sender_key="b0" * 32
    )
    for mid in (no_key, other_key):
        with pytest.raises(HTTPException) as exc:
            await msgdelete.delete_message(mid)
        assert exc.value.status_code == 403
    # our own channel send arriving again from another radio merges into the outgoing row
    sent = await _chan(text="MyNode: once", ts=1_700_000_000)
    again = await MessageRepository.create(
        msg_type="CHAN",
        text="MyNode: once",
        conversation_key=CHAN,
        sender_timestamp=1_700_000_000,
        received_at=1_700_000_005,
        outgoing=False,
        sender_name="MyNode",
    )
    assert again is None
    assert (await msgdelete.delete_message(sent))["message_id"] == sent


def test_is_own_rules():
    keys = {MY_KEY}

    def m(**kw):
        base = {"outgoing": False, "sender_key": None, "type": "CHAN", "conversation_key": CHAN}
        base.update(kw)
        base.setdefault("sender_name", None)
        return MagicMock(**base)

    assert msgdelete.is_own(m(outgoing=True), keys)
    assert msgdelete.is_own(m(sender_key=MY_KEY.upper(), sender_name="Whoever"), keys)
    assert not msgdelete.is_own(m(sender_name="MyNode"), keys)
    assert not msgdelete.is_own(m(sender_name="MyNode", sender_key=PEER), keys)
    assert not msgdelete.is_own(m(type="PRIV", conversation_key=PEER), keys)
    # a DM from someone else to us is not ours, even if they share a name
    assert not msgdelete.is_own(
        m(type="PRIV", conversation_key=PEER, sender_key=PEER, sender_name="MyNode"), keys
    )
    assert msgdelete.is_own(m(type="PRIV", conversation_key=MY_KEY), keys)
    # a DM in our radio's conversation but signed by someone else is not ours
    assert not msgdelete.is_own(m(type="PRIV", conversation_key=MY_KEY, sender_key=PEER), keys)


# ------------------------------------------------------------------ hidden everywhere


async def test_soft_delete_hides_everywhere(mdb):
    keep = await _chan(text="MyNode: keep me")
    gone = await _chan(text="MyNode: secret word")
    dm_keep = await _dm(text="dm keep", ts=int(time.time()) - 5)
    dm_gone = await _dm(text="dm secret word")

    totals_before = await StatisticsRepository.get_database_message_totals()
    stats_before = await MessageRepository.get_channel_stats(CHAN)
    assert await MessageRepository.count_dm_messages(PEER) == 2

    await msgdelete.delete_message(gone)
    await msgdelete.delete_message(dm_gone)

    # timeline (channel and DM) and search
    assert await _ids(msg_type="CHAN", conversation_key=CHAN) == [keep]
    assert await _ids(msg_type="PRIV", conversation_key=PEER) == [dm_keep]
    assert await _ids(q="secret") == []
    assert set(await _ids()) == {keep, dm_keep}
    # jump to a deleted message finds nothing; around a kept one leaves it out
    around, _, _ = await MessageRepository.get_around(gone)
    assert around == []
    around, _, _ = await MessageRepository.get_around(keep, msg_type="CHAN", conversation_key=CHAN)
    assert [m.id for m in around] == [keep]
    # stats
    totals = await StatisticsRepository.get_database_message_totals()
    assert totals["total_channel_messages"] == totals_before["total_channel_messages"] - 1
    assert totals["total_dms"] == totals_before["total_dms"] - 1
    assert totals["total_outgoing"] == totals_before["total_outgoing"] - 2
    stats = await MessageRepository.get_channel_stats(CHAN)
    assert stats["message_counts"]["all_time"] == stats_before["message_counts"]["all_time"] - 1
    assert await MessageRepository.count_dm_messages(PEER) == 1
    # the row itself is still there (undo, and echoes still match it)
    assert await MessageRepository.get_by_id(gone) is not None


async def test_unreads_and_last_message_times_skip_deleted(mdb):
    old = int(time.time()) - 100
    first = await _chan(
        text="MyOtherNode: one",
        outgoing=False,
        sender_name="MyOtherNode",
        sender_key=OTHER_RADIO_KEY,
        ts=old,
    )
    latest = await _chan(
        text="MyOtherNode: two",
        outgoing=False,
        sender_name="MyOtherNode",
        sender_key=OTHER_RADIO_KEY,
    )
    before = await MessageRepository.get_unread_counts()
    key = f"channel-{CHAN}"
    assert before["counts"][key] == 2
    assert before["first_unread_ids"][key] == first

    await msgdelete.delete_message(first)
    await msgdelete.delete_message(latest)
    after = await MessageRepository.get_unread_counts()
    assert key not in after["counts"]
    assert key not in after["last_message_times"]
    assert key not in after.get("first_unread_ids", {})


async def test_nothing_deleted_leaves_queries_untouched(mdb):
    assert msgdelete.hidden_clause("m.") == ""
    assert msgdelete.and_visible("m") == ""
    clause, params = MessageRepository._build_blocked_incoming_clause("m", None, None)
    assert (clause, params) == ("", [])
    mid = await _chan()
    await msgdelete.delete_message(mid)
    clause, _ = MessageRepository._build_blocked_incoming_clause("m", ["aa"], None)
    assert "othex_message_deleted" in clause and clause.startswith("NOT (m.outgoing = 0")


async def test_echo_after_delete_does_not_bring_it_back(mdb):
    now = int(time.time())
    mid = await _chan(text="MyNode: echo me", ts=now)
    await msgdelete.delete_message(mid)
    # an echo / another radio's copy of the same send matches the existing row
    again = await MessageRepository.create(
        msg_type="CHAN",
        text="MyNode: echo me",
        conversation_key=CHAN,
        sender_timestamp=now,
        received_at=now + 2,
        outgoing=True,
    )
    assert again is None
    assert await _ids(msg_type="CHAN", conversation_key=CHAN) == []


# ------------------------------------------------------------------ undo + events


async def test_delete_and_undo_broadcast(mdb):
    mid = await _chan(text="MyNode: oops")
    result = await msgdelete.delete_message(mid)
    assert result["purge_at"] - result["deleted_at"] == msgdelete.PURGE_AFTER
    assert msgdelete.is_deleted(mid)
    # deleting again is harmless and does not broadcast twice
    again = await msgdelete.delete_message(mid)
    assert again["deleted_at"] == result["deleted_at"]
    assert [e for e, _ in mdb.events] == [msgdelete.DELETED_EVENT]
    event = mdb.events[0][1]
    assert event["message_id"] == mid
    assert event["type"] == "CHAN" and event["conversation_key"] == CHAN

    restored = await msgdelete.restore_message(mid)
    assert not msgdelete.is_deleted(mid)
    assert restored["message"]["id"] == mid and restored["message"]["text"] == "MyNode: oops"
    assert mdb.events[-1][0] == msgdelete.RESTORED_EVENT
    assert mdb.events[-1][1]["message"]["id"] == mid
    assert await _ids(msg_type="CHAN", conversation_key=CHAN) == [mid]

    with pytest.raises(HTTPException) as exc:
        await msgdelete.restore_message(mid)
    assert exc.value.status_code == 409


async def test_deleted_messages_never_alert(mdb):
    """A late copy of a deleted message reaches no socket, chime, push or fanout; Undo is not a new message."""
    import asyncio
    from unittest.mock import patch

    from app import websocket

    gone = await _chan(text="MyNode: gone")
    kept = await _chan(text="MyNode: kept")
    await msgdelete.delete_message(gone)
    sent: list[tuple[str, dict]] = []

    async def fake_broadcast(event_type, data):
        sent.append((event_type, data))

    with (
        patch.object(websocket.ws_manager, "broadcast", side_effect=fake_broadcast),
        patch("app.fanout.manager.fanout_manager.broadcast_message", new=AsyncMock()) as fanout,
        patch("app.push.manager.push_manager.dispatch_message", new=AsyncMock()) as dispatch,
    ):
        websocket.broadcast_event("message", {"id": gone, "text": "MyNode: gone"})
        websocket.broadcast_event("message", {"id": kept, "text": "MyNode: kept"})
        await asyncio.sleep(0.01)
        await msgdelete.restore_message(gone)
        await asyncio.sleep(0.01)

    assert sent == [("message", {"id": kept, "text": "MyNode: kept"})]
    assert [c.args[0]["id"] for c in fanout.await_args_list] == [kept]
    assert [c.args[0]["id"] for c in dispatch.await_args_list] == [kept]
    # the restore travels as its own event, never as a new "message"
    assert [e for e, _ in mdb.events] == [msgdelete.DELETED_EVENT, msgdelete.RESTORED_EVENT]
    # odd payloads still pass through
    assert not websocket._othex_deleted({})
    assert not websocket._othex_deleted({"id": "x"})


async def test_marker_survives_restart(mdb):
    mid = await _chan()
    await msgdelete.delete_message(mid)
    msgdelete._reset_for_tests()
    await msgdelete.ensure_schema()  # second start: table exists, ids reload
    assert msgdelete.deleted_ids() == [mid]
    assert await _ids(msg_type="CHAN") == []


# ------------------------------------------------------------------ purge


async def test_purge_after_window_removes_related_rows(mdb):
    mid = await _chan(text="MyNode: purge me")
    keep = await _chan(text="MyNode: stays")
    radio = await radio_store.add_radio("second", "tcp", "10.0.0.2", 5000)
    await radio_store.record_heard(mid, radio["id"], kind="sent")
    await radio_store.record_heard(mid, radio["id"], kind="heard", path="a1")
    await radio_store.record_heard(keep, radio["id"], kind="sent")
    packet_id, _ = await RawPacketRepository.create(b"\x15\x00purge-me-packet")
    await RawPacketRepository.mark_decrypted(packet_id, mid)

    deleted = await msgdelete.delete_message(mid)
    # inside the window nothing is removed
    assert await msgdelete.purge(now=deleted["deleted_at"] + msgdelete.PURGE_AFTER - 1) == 0
    assert await MessageRepository.get_by_id(mid) is not None

    assert await msgdelete.purge(now=deleted["deleted_at"] + msgdelete.PURGE_AFTER) == 1
    assert await MessageRepository.get_by_id(mid) is None
    assert not msgdelete.is_deleted(mid)
    assert await radio_store.heard_for_messages([mid]) in ({}, {mid: []})
    assert await radio_store.heard_for_messages([keep])  # other rows untouched
    assert await RawPacketRepository.get_by_id(packet_id) is None
    async with mdb.readonly() as conn:
        async with conn.execute(f"SELECT COUNT(*) FROM {msgdelete.TABLE}") as cur:
            assert (await cur.fetchone())[0] == 0

    # undo after the purge: gone for good (410, not 404), and still listed for clients
    with pytest.raises(HTTPException) as exc:
        await msgdelete.restore_message(mid)
    assert exc.value.status_code == 410
    listed = await msgdelete.list_deleted()
    assert listed["purged"] == [mid] and listed["ids"] == []
    # the purge log is kept for a week, then dropped
    await msgdelete.purge(now=deleted["deleted_at"] + msgdelete.PURGE_AFTER + msgdelete.PURGED_KEEP)
    assert (await msgdelete.list_deleted())["purged"] == []


async def test_undo_past_the_window_is_refused(mdb):
    mid = await _chan(text="MyNode: late undo")
    deleted = await msgdelete.delete_message(mid)
    real_now = msgdelete._now
    try:
        msgdelete._now = lambda: deleted["deleted_at"] + msgdelete.PURGE_AFTER
        with pytest.raises(HTTPException) as exc:
            await msgdelete.restore_message(mid)
        assert exc.value.status_code == 410
    finally:
        msgdelete._now = real_now
    assert msgdelete.is_deleted(mid)


async def test_purge_drops_heard_rows_a_late_echo_left(mdb):
    mid = await _chan(text="MyNode: echo after purge")
    radio = await radio_store.add_radio("second", "tcp", "10.0.0.2", 5000)
    deleted = await msgdelete.delete_message(mid)
    await msgdelete.purge(now=deleted["deleted_at"] + msgdelete.PURGE_AFTER)
    # a late echo wrote a heard-by row for the purged id (no foreign key on that table)
    async with mdb.tx() as conn:
        await conn.execute(
            "INSERT INTO othex_message_heard (message_id, radio_id, kind, heard_at) "
            "VALUES (?, ?, 'heard', 1)",
            (mid, radio["id"]),
        )
    await msgdelete.purge(now=deleted["deleted_at"] + msgdelete.PURGE_AFTER + 5)  # no new ids
    async with mdb.readonly() as conn:
        async with conn.execute(
            "SELECT COUNT(*) FROM othex_message_heard WHERE message_id = ?", (mid,)
        ) as cur:
            assert (await cur.fetchone())[0] == 0


async def test_purge_drops_a_dms_delivery_record(mdb, monkeypatch):
    monkeypatch.setattr(meshobs, "db", mdb)
    meshobs.reset_cache()
    await meshobs.ensure_schema()
    mid = await _dm(text="gone soon")
    keep = await _dm(text="stays")
    async with mdb.tx() as conn:
        for m in (mid, keep):
            await conn.execute(
                "INSERT INTO othex_dm_delivery (message_id, contact_key, sent_ms) VALUES (?, ?, 1)",
                (m, PEER),
            )
    deleted = await msgdelete.delete_message(mid)
    await msgdelete.purge(now=deleted["deleted_at"] + msgdelete.PURGE_AFTER)
    async with mdb.readonly() as conn:
        async with conn.execute("SELECT message_id FROM othex_dm_delivery") as cur:
            assert [r[0] for r in await cur.fetchall()] == [keep]
    meshobs.reset_cache()


# ------------------------------------------------------------------ pending sends


def _radio_manager(mc):
    rm = MagicMock()

    @asynccontextmanager
    async def op(*_a, **_k):
        yield mc

    rm.radio_operation = op
    rm.othex_note_filled = AsyncMock()
    return rm


def _mc():
    mc = MagicMock()
    mc.self_info = {"name": "MyNode"}
    ok = MagicMock(type=EventType.OK, payload={})
    mc.commands.add_contact = AsyncMock(return_value=ok)
    mc.commands.send_msg = AsyncMock(return_value=ok)
    mc.commands.send_chan_msg = AsyncMock(return_value=ok)
    mc.commands.set_channel = AsyncMock(return_value=ok)
    mc.commands.set_flood_scope = AsyncMock(return_value=ok)
    mc.commands.reset_path = AsyncMock(return_value=ok)
    mc.get_contact_by_key_prefix = MagicMock(return_value=None)
    return mc


async def test_pending_dm_retry_stops_once_deleted(mdb, monkeypatch):
    monkeypatch.setattr(message_send_service, "DM_SEND_MAX_ATTEMPTS", 3)
    mid = await _dm(text="retry me")
    mc = _mc()
    repo = MagicMock()
    repo.get_ack_and_paths = AsyncMock(return_value=(0, None))
    contact = MagicMock(public_key=PEER)
    contact.to_radio_dict = MagicMock(return_value={"public_key": PEER})

    async def sleep_then_delete(_seconds):
        await msgdelete.delete_message(mid)  # deleted while the retry waits

    await message_send_service._retry_direct_message_until_acked(
        othex_sender=message_send_service._othex_sender(mc),
        contact=contact,
        text="retry me",
        message_id=mid,
        sender_timestamp=int(time.time()),
        radio_manager=_radio_manager(mc),
        track_pending_ack_fn=MagicMock(return_value=True),
        broadcast_fn=MagicMock(),
        wait_timeout_ms=10,
        sleep_fn=sleep_then_delete,
        message_repository=repo,
    )
    mc.commands.send_msg.assert_not_called()


async def _watchdog(mid, radio, mc):
    """The watchdog of a message of ours, with the automatic resend on."""
    await AppSettingsRepository.update(auto_resend_channel=True)
    channel = await ChannelRepository.get_by_key(CHAN)
    assert channel is not None
    await message_send_service._channel_echo_watchdog(
        message_id=mid,
        radio_manager=radio,
        broadcast_fn=MagicMock(),
        error_broadcast_fn=MagicMock(),
        route=message_send_service._SendRoute(message_send_service.SCOPE_UNSET, onair.now(mc)),
    )


async def test_channel_echo_resend_skipped_once_deleted(mdb, monkeypatch):
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_DELAY_SECONDS", 0)
    mid = await _chan(text="MyNode: watch me")
    await msgdelete.delete_message(mid)
    mc = _mc()
    await _watchdog(mid, _radio_manager(mc), mc)
    mc.commands.send_chan_msg.assert_not_called()


async def test_manual_resend_of_deleted_message_is_refused(mdb):
    mid = await _chan(text="MyNode: no resend")
    await msgdelete.delete_message(mid)
    message = await MessageRepository.get_by_id(mid)
    mc = _mc()
    with pytest.raises(HTTPException) as exc:
        await message_send_service.resend_channel_message_record(
            message=message,
            channel=MagicMock(),
            new_timestamp=False,
            radio_manager=_radio_manager(mc),
            broadcast_fn=MagicMock(),
            error_broadcast_fn=MagicMock(),
            now_fn=time.time,
            temp_radio_slot=0,
        )
    assert exc.value.status_code == 404
    mc.commands.send_chan_msg.assert_not_called()


async def test_dm_retry_deleted_while_preparing_is_not_sent(mdb, monkeypatch):
    monkeypatch.setattr(message_send_service, "DM_SEND_MAX_ATTEMPTS", 2)
    mid = await _dm(text="prep then stop")
    mc = _mc()
    ok = MagicMock(type=EventType.OK, payload={})

    async def add_contact_then_delete(_data):
        await msgdelete.delete_message(mid)  # deleted while the radio was being prepared
        return ok

    mc.commands.add_contact = AsyncMock(side_effect=add_contact_then_delete)
    repo = MagicMock()
    repo.get_ack_and_paths = AsyncMock(return_value=(0, None))
    contact = MagicMock(public_key=PEER)
    contact.to_radio_dict = MagicMock(return_value={"public_key": PEER})

    async def no_sleep(_seconds):
        return None

    await message_send_service._retry_direct_message_until_acked(
        othex_sender=message_send_service._othex_sender(mc),
        contact=contact,
        text="prep then stop",
        message_id=mid,
        sender_timestamp=int(time.time()),
        radio_manager=_radio_manager(mc),
        track_pending_ack_fn=MagicMock(return_value=True),
        broadcast_fn=MagicMock(),
        wait_timeout_ms=10,
        sleep_fn=no_sleep,
        message_repository=repo,
    )
    mc.commands.add_contact.assert_awaited()
    mc.commands.send_msg.assert_not_called()


@pytest.mark.parametrize("step", ["add_contact", "reset_path"])
async def test_dm_retry_acknowledged_while_preparing_is_not_sent(mdb, monkeypatch, step):
    monkeypatch.setattr(message_send_service, "DM_SEND_MAX_ATTEMPTS", 2)
    mid = await _dm(text="heard after all")
    mc = _mc()
    acks = []

    async def then_acknowledged(_arg):
        acks.append(step)
        return MagicMock(type=EventType.OK, payload={})

    setattr(mc.commands, step, AsyncMock(side_effect=then_acknowledged))
    repo = MagicMock()
    repo.get_ack_and_paths = AsyncMock(side_effect=lambda _id: (len(acks), None))
    contact = MagicMock(public_key=PEER)
    contact.to_radio_dict = MagicMock(return_value={"public_key": PEER})
    await message_send_service._retry_direct_message_until_acked(
        othex_sender=message_send_service._othex_sender(mc),
        contact=contact,
        text="heard after all",
        message_id=mid,
        sender_timestamp=int(time.time()),
        radio_manager=_radio_manager(mc),
        track_pending_ack_fn=MagicMock(return_value=True),
        broadcast_fn=MagicMock(),
        wait_timeout_ms=10,
        sleep_fn=AsyncMock(),
        message_repository=repo,
    )
    assert acks == [step]
    mc.commands.send_msg.assert_not_called()


async def test_resend_deleted_while_waiting_for_the_radio_is_not_sent(mdb):
    mid = await _chan(text="MyNode: wait for radio")
    message = await MessageRepository.get_by_id(mid)
    mc = _mc()
    rm = MagicMock()

    @asynccontextmanager
    async def op(*_a, **_k):
        await msgdelete.delete_message(mid)  # deleted while the radio lock was held elsewhere
        yield mc

    rm.radio_operation = op
    with pytest.raises(HTTPException) as exc:
        await message_send_service.resend_channel_message_record(
            message=message,
            channel=MagicMock(),
            new_timestamp=True,
            radio_manager=rm,
            broadcast_fn=MagicMock(),
            error_broadcast_fn=MagicMock(),
            now_fn=time.time,
            temp_radio_slot=0,
        )
    assert exc.value.status_code == 404
    mc.commands.send_chan_msg.assert_not_called()
    # no stray "resent" copy is left behind
    assert await _ids(msg_type="CHAN", conversation_key=CHAN) == []


async def test_echo_resend_deleted_while_slot_is_set_is_not_sent(mdb, monkeypatch):
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_DELAY_SECONDS", 0)
    mid = await _chan(text="MyNode: slot then stop")
    mc = _mc()
    ok = MagicMock(type=EventType.OK, payload={})

    async def set_channel_then_delete(**_kw):
        await msgdelete.delete_message(mid)  # deleted while the channel slot was being loaded
        return ok

    mc.commands.set_channel = AsyncMock(side_effect=set_channel_then_delete)
    rm = _radio_manager(mc)
    rm.path_hash_mode = None
    rm.path_hash_mode_supported = False
    rm.plan_channel_send_slot = MagicMock(return_value=(0, True, None))
    await _watchdog(mid, rm, mc)
    mc.commands.set_channel.assert_awaited()
    mc.commands.send_chan_msg.assert_not_called()


# ------------------------------------------------------------------ routes


async def test_recent_list_has_text_and_time_left(mdb):
    """Othex 1.1: "Recently deleted" lists text, place and the restore deadline, newest first."""
    first = await _chan(text="MyNode: first")
    second = await _dm(text="second one")
    await msgdelete.delete_message(first)
    await msgdelete.delete_message(second)
    listed = await msgdelete.list_recent()
    assert [i["message_id"] for i in listed["items"]] == [second, first]
    item = listed["items"][1]
    assert item["text"] == "MyNode: first"
    assert item["type"] == "CHAN"
    assert item["conversation_key"] == CHAN
    assert item["purge_at"] == item["deleted_at"] + msgdelete.PURGE_AFTER
    await msgdelete.restore_message(first)
    assert [i["message_id"] for i in (await msgdelete.list_recent())["items"]] == [second]


async def test_recent_list_skips_messages_past_the_window(mdb):
    msg = await _chan(text="MyNode: old")
    await msgdelete.delete_message(msg)
    async with mdb.tx() as conn:
        await conn.execute(
            f"UPDATE {msgdelete.TABLE} SET deleted_at = ? WHERE message_id = ?",
            (int(time.time()) - msgdelete.PURGE_AFTER - 5, msg),
        )
    assert (await msgdelete.list_recent())["items"] == []


async def test_routes(mdb):
    app = FastAPI()
    app.include_router(msgdelete.router, prefix="/api")
    mine = await _chan(text="MyNode: via api")
    theirs = await _chan(text="Bob: no", outgoing=False, sender_name="Bob")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        r = await client.delete(f"/api/othex/messages/{theirs}")
        assert r.status_code == 403
        assert r.json()["detail"] == msgdelete.NOT_OWN_DETAIL
        r = await client.delete(f"/api/othex/messages/{mine}")
        assert r.status_code == 200 and r.json()["message_id"] == mine
        body = (await client.get("/api/othex/messages/deleted")).json()
        assert body["ids"] == [mine]
        assert body["purge_at"][str(mine)] - time.time() > msgdelete.PURGE_AFTER - 5
        assert body["purged"] == []
        assert body["purge_after_seconds"] == msgdelete.PURGE_AFTER
        assert abs(body["now"] - time.time()) < 5
        r = await client.post(f"/api/othex/messages/{mine}/restore")
        assert r.status_code == 200 and r.json()["message"]["id"] == mine
        assert (await client.get("/api/othex/messages/deleted")).json()["ids"] == []


def test_installed_on_the_app_and_open_in_read_only():
    from app.main import app
    from app.othex import hooks

    paths = {getattr(r, "path", "") for r in app.routes}
    assert "/api/othex/messages/{message_id}" in paths
    assert "/api/othex/messages/{message_id}/restore" in paths
    assert "/api/othex/messages/deleted" in paths
    # the read-only and protected-radio gates block radio changes only; an
    # archive delete never touches the radio
    for method, path in (
        ("DELETE", "/api/othex/messages/5"),
        ("POST", "/api/othex/messages/5/restore"),
    ):
        assert not hooks.is_transmit_route(method, path)
        assert not hooks.is_protected_route(method, path)
