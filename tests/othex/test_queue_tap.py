"""The queue a radio kept is read one message at a time, each stored before the next.

These run the connect setup against the real library with a radio that answers late.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections import deque
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from meshcore import MeshCore
from meshcore.events import Event, EventType

import app.radio_sync as radio_sync
from app import event_handlers
from app.channel_constants import PUBLIC_CHANNEL_KEY
from app.config import settings
from app.othex import queue_tap, readonly
from app.radio import radio_manager
from app.repository import ChannelRepository, MessageRepository
from app.services.radio_lifecycle import run_post_connect_setup

PUBLIC = PUBLIC_CHANNEL_KEY
PRIVATE = "A7" * 16
LATE = 2.05  # just past the 2 s one get_msg waits


class SlowRadio:
    """A radio behind the real library: a queue, channel slots, and late answers."""

    def __init__(self, slots: dict[int, str], queue: list[tuple[int, str]], delays=()):
        self.slots = dict(slots)
        self.queue = deque(queue)
        self.delays = deque(delays)  # one per queue read; None = never answers
        self.slot_delays: list[float] = []
        self.unreadable: set[int] = set()  # slots it does not answer for
        self.commands: list[str] = []
        self.slot_errors: dict[int, float] = {}  # slots it answers with a bare error
        self.late_once = False  # ... only the first time as late as that
        self.missed: list[int] = []  # slot reads that get no answer, once each
        self.unnamed: set[int] = set()  # slots with a key and no name
        self.on_clear = None  # called once, just before the first slot is cleared
        self.reads = 0
        self.is_connected = True
        self.mc = MeshCore(self, default_timeout=1.0)
        self.mc.connection_manager._is_connected = True

    async def connect(self):
        return "slow"

    async def disconnect(self):
        return None

    def set_reader(self, reader):
        pass

    def set_disconnect_callback(self, callback):
        pass

    def _answer(self, delay: float, event: Event) -> None:
        # one link: an answer never overtakes an earlier one, but for the queue reads
        # (their late ones are placed by hand)
        loop = asyncio.get_running_loop()
        at = loop.time() + delay
        if event.type == EventType.CHANNEL_INFO:
            at = self._slot_at = max(at, getattr(self, "_slot_at", 0.0) + 0.001)
        loop.call_at(at, self.mc.dispatcher.queue.put_nowait, event)

    async def send(self, data):
        code = data[0]
        if code == 0x0A:
            self.reads += 1
            delay = self.delays.popleft() if self.delays else 0.0
            if delay is None:
                return
            if not self.queue:
                self._answer(delay, Event(EventType.NO_MORE_MSGS, {}))
                return
            idx, text = self.queue.popleft()
            payload = {"channel_idx": idx, "text": text, "sender_timestamp": 1300, "txt_type": 0}
            self._answer(delay, Event(EventType.CHANNEL_MSG_RECV, payload))
        elif code == 0x1F and data[1] in self.missed:
            self.missed.remove(data[1])
        elif code == 0x1F and data[1] in self.slot_errors:
            self._answer(self.slot_errors[data[1]], Event(EventType.ERROR, {}))
            if self.late_once:
                self.slot_errors[data[1]] = 0.0
        elif code == 0x1F and data[1] not in self.unreadable:
            key = self.slots.get(data[1])
            payload = {
                "channel_idx": data[1],
                "channel_name": f"#{key[:4]}" if key and data[1] not in self.unnamed else "",
                "channel_secret": bytes.fromhex(key) if key else bytes(16),
            }
            delay = self.slot_delays.pop(0) if self.slot_delays else 0.01
            self._answer(delay, Event(EventType.CHANNEL_INFO, payload))
        elif code == 0x20:
            if self.on_clear and not any(data[34:50]):
                self.on_clear()
                self.on_clear = None
            self.slots.pop(data[1], None)
            self.unnamed.discard(data[1])
            if any(data[34:50]):
                self.slots[data[1]] = bytes(data[34:50]).hex().upper()
            self._answer(0.0, Event(EventType.OK, {}))
        elif code == 0x02:
            self.commands.append(bytes(data[13:]).decode())
            self._answer(0.0, Event(EventType.MSG_SENT, {}))


@pytest.fixture
async def connect(test_db, monkeypatch):
    """Run the connect setup on a SlowRadio; every channel is known to the app."""
    for key, name in ((PUBLIC, "Public"), (PRIVATE, "#private")):
        await ChannelRepository.upsert(key=key, name=name)
    monkeypatch.setattr(settings, "skip_post_connect_sync", False, raising=False)
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    radios: list[SlowRadio] = []
    broadcasts: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        radio_sync, "broadcast_event", lambda kind, data, **_kw: broadcasts.append((kind, data))
    )
    before = radio_manager._meshcore
    # a lock two tasks waited for belongs to the event loop of that test
    monkeypatch.setattr(radio_manager, "_operation_lock", None)

    async def run(radio: SlowRadio, *, listen: bool = False, key_export=None) -> SlowRadio:
        radios.append(radio)
        monkeypatch.setattr(settings, "othex_protect_radio", listen, raising=False)
        await radio.mc.dispatcher.start()
        radio_manager._reset_connected_runtime_state()
        radio_manager._meshcore = radio.mc

        async def sync(*_a):
            slots = await readonly.read_channel_slots(radio.mc, radio_manager)
            return {"contacts": 0, "channels": slots["channels"], "failed_slots": slots["failed"]}

        async def offload(mc):
            return {"channels": await radio_sync.sync_and_offload_channels(mc)}

        radio.mc.commands.send_device_query = AsyncMock(
            return_value=MagicMock(payload={"max_channels": 8})
        )
        radio.mc.commands.set_flood_scope = AsyncMock()
        with (
            patch("app.keystore.export_and_store_private_key", new=key_export or AsyncMock()),
            patch("app.radio_sync.sync_radio_time", new=AsyncMock()),
            patch(
                "app.repository.AppSettingsRepository.get",
                new=AsyncMock(return_value=MagicMock(flood_scope=None)),
            ),
            patch("app.othex.readonly.read_only_sync", new=sync),
            patch("app.radio_sync.sync_and_offload_all", new=offload),
            patch("app.radio_sync.send_advertisement", new=AsyncMock(return_value=False)),
            patch("app.radio_sync.start_periodic_sync"),
            patch("app.radio_sync.start_periodic_advert"),
            patch("app.radio_sync.start_message_polling"),
            patch("app.radio_sync.start_telemetry_collect"),
        ):
            await run_post_connect_setup(radio_manager)
        return radio

    run.broadcasts = broadcasts
    yield run
    finishing = [t for t in asyncio.all_tasks() if t.get_coro().__name__ == "finish_later"]
    for task in finishing:
        task.cancel()
    await asyncio.gather(*finishing, return_exceptions=True)  # one may hold the radio lock
    for radio in radios:
        radio.mc.connection_manager._is_connected = False
        await radio.mc.stop_auto_message_fetching()
        await radio.mc.dispatcher.stop()
    for sub in list(event_handlers._active_subscriptions):
        sub.unsubscribe()
    event_handlers._active_subscriptions.clear()
    radio_manager._meshcore = before
    radio_manager._reset_connected_runtime_state()


async def _stored() -> list[tuple[str, str]]:
    rows = await MessageRepository.get_all(msg_type="CHAN")
    return sorted((m.conversation_key, m.text) for m in rows)


async def _kept_aside() -> list[tuple[int, str]]:
    from app.othex import channel_slots

    async with channel_slots._db().readonly() as conn:
        async with conn.execute("SELECT slot, text FROM othex_unplaced ORDER BY id") as cur:
            return [(r[0], r[1]) for r in await cur.fetchall()]


async def _raw_told(key: str, text: str) -> None:
    """The raw packet of a message was heard and stored in its channel."""
    from app.repository import RawPacketRepository

    packet, _ = await RawPacketRepository.create(text.encode(), 1300)
    sent = {"text": text, "sender_timestamp": 1300, "received_at": 1300}
    message = await MessageRepository.create(msg_type="CHAN", conversation_key=key, **sent)
    await RawPacketRepository.mark_decrypted(packet, message)


async def _load(radio: SlowRadio, key: str) -> int:
    """What a send does before its message: plan a slot and load the channel there."""
    channel = await ChannelRepository.get_by_key(key)
    await radio_sync.othex_slots_before_send(radio_manager, radio.mc, key)
    slot, _configure, _evicted = radio_manager.plan_channel_send_slot(key)
    await radio.mc.commands.set_channel(slot, channel.name, bytes.fromhex(key))
    radio_manager.note_channel_slot_loaded(key, slot)
    return slot


async def _add(i: int) -> bool:
    await ChannelRepository.upsert(key=f"{i:02X}" * 16, name=f"Channel {i}")
    return True


def _fetching(radio: SlowRadio) -> bool:
    return getattr(radio.mc, "_auto_fetch_subscription", None) is not None


async def _until(cond, seconds: float = 8.0) -> None:
    for _ in range(int(seconds / 0.02)):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out")


@pytest.mark.asyncio
@pytest.mark.parametrize("listen", [False, True])
async def test_a_late_private_message_never_lands_in_another_channel(connect, listen):
    radio = SlowRadio(
        {0: PUBLIC, 1: PRIVATE},
        [(1, "Heron: for the crew only"), (0, "Rowan: hello all")],
        [LATE, 0.0],
    )
    await connect(radio, listen=listen)
    await _until(lambda: _fetching(radio))
    await asyncio.sleep(0.3)
    assert await _stored() == sorted(
        [(PRIVATE, "Heron: for the crew only"), (PUBLIC, "Rowan: hello all")]
    )
    sent = [d["conversation_key"] for kind, d in connect.broadcasts if kind == "message"]
    assert sorted(sent) == sorted([PRIVATE, PUBLIC])  # each told once, to its own channel


def _quick(monkeypatch, finish: float = 0.3) -> None:
    from app.othex import queue_tap

    monkeypatch.setattr(queue_tap, "REPLY_TIMEOUT", 0.05)
    monkeypatch.setattr(queue_tap, "LATE_REPLY", 0.05)
    monkeypatch.setattr(queue_tap, "FINISH_DELAY", finish)


@pytest.mark.asyncio
@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
async def test_a_send_leaves_the_slots_of_queued_messages_alone(connect, monkeypatch, connection):
    _quick(monkeypatch)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    radio = SlowRadio({0: PRIVATE}, [(0, "Heron: one"), (0, "Heron: two")], [None] * 3)
    await connect(radio)
    assert not _fetching(radio)
    assert radio.slots == {0: PRIVATE}  # not cleared: messages still wait
    async with radio_manager.radio_operation("send"):
        assert radio_manager.plan_channel_send_slot(PRIVATE) == (0, True, None)
        assert radio_manager.plan_channel_send_slot(PUBLIC) == (1, True, None)
        radio.slots[1] = PUBLIC
        radio_manager.note_channel_slot_loaded(PUBLIC, 1)
        slot, _configure, evicted = radio_manager.plan_channel_send_slot(PUBLIC)
        assert (slot, evicted) == (1, None)
    await _until(lambda: _fetching(radio))
    assert await _stored() == [(PRIVATE, "Heron: one"), (PRIVATE, "Heron: two")]
    assert radio.slots == {}  # and cleared once the queue is read out


@pytest.mark.asyncio
@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
async def test_a_live_reply_is_not_filed_again_under_a_later_send(connect, monkeypatch, connection):
    _quick(monkeypatch)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    radio = SlowRadio({0: "C3" * 16}, [(0, "Heron: kept")], [None] * 3)
    await connect(radio)
    for key, live in ((PRIVATE, "Rowan: just us"), (PUBLIC, None)):
        slot = await _load(radio, key)
        if live:  # heard live (stored from its raw packet), and queued by the radio too
            await _raw_told(key, live)
            radio.queue.append((slot, live))
    await _until(lambda: _fetching(radio))
    assert not radio.queue  # in its own channel; nothing in Public
    assert await _stored() == sorted([("C3" * 16, "Heron: kept"), (PRIVATE, "Rowan: just us")])


@pytest.mark.asyncio
@pytest.mark.parametrize("told", [None, PRIVATE, PUBLIC])
@pytest.mark.parametrize("reconnects", [0, 1, 2])
@pytest.mark.parametrize("skip", [False, True])
async def test_a_send_never_gives_its_channel_to_an_older_message(
    connect, monkeypatch, told, reconnects, skip
):
    """Slot 1 is empty at the connect, but a message in the queue names it: it is from a
    channel nobody knows any more, not from the one a send loads there meanwhile."""
    from app.othex import channel_slots

    _quick(monkeypatch, finish=60 if reconnects else 0.3)
    monkeypatch.setattr(settings, "skip_post_connect_sync", skip, raising=False)
    crew = "Heron: for the crew only"
    if told:
        await _raw_told(told, crew)
    radio = await connect(SlowRadio({0: "C3" * 16}, [(1, crew)], [None] * 3))
    async with radio_manager.radio_operation("send"):
        assert await _load(radio, PUBLIC) == 1
        assert await _load(radio, PUBLIC) == 1
    for left in reversed(range(reconnects)):
        radio.mc.connection_manager._is_connected = False
        if not left:
            monkeypatch.setattr(settings, "skip_post_connect_sync", False, raising=False)
        radio = await connect(SlowRadio(radio.slots, list(radio.queue), [None] * 3 if left else []))
    if skip and not reconnects:
        assert await channel_slots.filled(radio.mc) == {1} and len(radio.queue) == 1
        return
    await _until(lambda: _fetching(radio))
    assert await _stored() == ([(told, crew)] if told else [])
    if not told:
        assert await _kept_aside() == [(1, crew)]

    # read out: from now on a slot tells the channel again
    assert await channel_slots.filled(radio.mc) == set()
    slot = await _load(radio, PUBLIC)
    radio.mc.connection_manager._is_connected = False
    await connect(SlowRadio(radio.slots, [(slot, "Rowan: hello all")]))
    assert (PUBLIC, "Rowan: hello all") in await _stored()


@pytest.mark.asyncio
async def test_no_send_loads_an_empty_slot_that_cannot_be_noted(connect, monkeypatch):
    from app.othex import channel_slots

    _quick(monkeypatch, finish=60)
    radio = await connect(SlowRadio({}, [(1, "Heron: for the crew only")], [None] * 3))
    fill = AsyncMock(side_effect=OSError("disk full"))
    monkeypatch.setattr(channel_slots, "fill", fill)
    with pytest.raises(HTTPException) as refused:
        await _load(radio, PUBLIC)
    assert refused.value.status_code == 503 and radio.slots == {}


@pytest.mark.asyncio
async def test_a_message_of_a_radio_that_left_is_not_placed_by_a_slot_filled_since(
    connect, monkeypatch
):
    from app.othex import channel_slots
    from app.othex.queue_tap import ABSENT, open_tap

    gone = SlowRadio({}, [])
    tap = open_tap(gone.mc, {5: ABSENT})
    try:
        tap.events.append(_crew_message())
        await channel_slots.fill(gone.mc, 5)
        await connect(SlowRadio({5: PUBLIC}, []))
        store = radio_sync._othex_store_queued
        await tap.store_received(lambda event: store(gone.mc, event), hold=True)
        assert not tap.events and await _stored() == []
        assert await _kept_aside() == [(5, "Heron: for the crew only")]
    finally:
        tap.close()


@pytest.mark.asyncio
async def test_a_filled_slot_counts_until_each_radio_has_read_its_queue(test_db):
    """Radios may share an identity, and one may be the main radio now and an extra later."""
    from app.othex import channel_slots

    main, extra, other, stranger = (MagicMock(self_info={"public_key": "ab" * 32}) for _ in "1234")
    extra.othex_extra, other.othex_extra = 3, 4
    stranger.self_info = {"public_key": "cd" * 32}
    assert await channel_slots.filled(main) == set()
    await channel_slots.fill(extra, 2)
    await channel_slots.fill(extra, 5)
    for mc in (main, extra, other):
        assert await channel_slots.filled(mc) == {2, 5}
    assert await channel_slots.filled(stranger) == set()
    await channel_slots.forget(main)
    assert await channel_slots.filled(main) == set()
    assert await channel_slots.filled(extra) == await channel_slots.filled(other) == {2, 5}
    await channel_slots.fill(extra, 6)  # again with a queue unread
    assert await channel_slots.filled(main) == {2, 5, 6}
    await channel_slots.forget_filled(extra)
    assert await channel_slots.filled(main) == await channel_slots.filled(extra) == set()


def _radio_at(link: str, extra: int | None = None, key: str = "ab" * 32):
    mc = MagicMock(self_info={"public_key": key}, othex_link=link)
    mc.othex_extra = extra
    return mc


@pytest.mark.asyncio
async def test_slots_noted_at_the_same_time_all_count(test_db, monkeypatch):
    """One radio notes a slot just as another with its identity is done with its queue."""
    from app.othex import channel_slots

    main, extra = _radio_at("tcp:a:1"), _radio_at("tcp:b:1", 3)
    await channel_slots.fill(main, 0)
    real = channel_slots._fills

    async def then_filled(mc):
        seen = await real(mc)
        monkeypatch.setattr(channel_slots, "_fills", real)
        await channel_slots.fill(main, 1)
        return seen

    monkeypatch.setattr(channel_slots, "_fills", then_filled)
    await channel_slots.forget_filled(extra)
    assert await channel_slots.filled(main) == {0, 1}
    await asyncio.gather(*(channel_slots.fill(main, idx) for idx in (2, 3, 4)))
    assert await channel_slots.filled(main) == {0, 1, 2, 3, 4}


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [None, 3])
async def test_a_queue_read_out_at_one_address_says_nothing_of_another(test_db, extra):
    from app.othex import channel_slots

    other = _radio_at("tcp:a:1", 9)
    await channel_slots.fill(other, 5)
    here, there = _radio_at("tcp:b:1", extra), _radio_at("tcp:a:1", extra)
    await channel_slots.forget_filled(here)
    assert await channel_slots.filled(here) == set()
    assert await channel_slots.filled(there) == {5}  # its connection leads there now
    # nor does it forget what it noted itself at the other address
    await channel_slots.fill(there, 6)
    await channel_slots.forget_filled(here)
    assert await channel_slots.filled(there) == {5, 6}


@pytest.mark.asyncio
@pytest.mark.parametrize("moved", [False, True])
async def test_slots_saved_at_another_address_do_not_tell_a_channel(connect, monkeypatch, moved):
    """Two main radios with one identity, one after the other: what a slot of the first held
    is not what the second had there."""
    from app.othex import channel_slots

    first, second = SlowRadio({}, []), SlowRadio({}, [(1, "Heron: for the crew only")])
    first.mc.othex_link = "tcp:a:1"
    second.mc.othex_link = "tcp:b:1" if moved else "tcp:a:1"
    await channel_slots.save(first.mc, {1: PUBLIC})
    assert await channel_slots.in_doubt(second.mc) is moved
    await connect(second)
    await _until(lambda: _fetching(second))
    if moved:
        assert await _stored() == [] and await _kept_aside() == [(1, "Heron: for the crew only")]
    else:
        assert await _stored() == [(PUBLIC, "Heron: for the crew only")]
    assert not await channel_slots.in_doubt(second.mc)


@pytest.mark.asyncio
async def test_slots_saved_at_two_addresses_are_in_doubt_at_both(test_db):
    from app.othex import channel_slots

    a, b = _radio_at("tcp:a:1"), _radio_at("tcp:b:1")
    await channel_slots.save(a, {1: PRIVATE})
    await channel_slots.save(a, {2: PRIVATE})
    assert not await channel_slots.in_doubt(a)
    await channel_slots.save(b, {1: PUBLIC, 2: PRIVATE})
    for radio in (a, b, _radio_at("tcp:c:1")):  # nothing tells which channel slot 1 had
        assert await channel_slots.load(radio) == {1: channel_slots.FREE, 2: PRIVATE}
        assert await channel_slots.in_doubt(radio)
    # what one has read out says nothing of the queue of the other
    await channel_slots.forget(b)
    assert await channel_slots.load(b) == {} and not await channel_slots.in_doubt(b)
    assert await channel_slots.load(a) == {1: PRIVATE, 2: PRIVATE}
    assert await channel_slots.in_doubt(a)  # that one may have been this radio, moved
    await channel_slots.save(a, {3: PRIVATE})
    assert await channel_slots.in_doubt(a) and len(await channel_slots.load(b)) == 3
    await channel_slots.forget(a)
    assert await channel_slots.load(a) == {} == await channel_slots.load(b)
    await channel_slots.save(a, {1: PUBLIC})
    assert not await channel_slots.in_doubt(a)


@pytest.mark.asyncio
@pytest.mark.parametrize("between", [False, True])
@pytest.mark.parametrize("now", [None, PUBLIC])
async def test_a_queue_read_elsewhere_leaves_what_was_saved_here(connect, between, now):
    """A private slot is cleared with a message queued. Another radio with this identity is
    the main one for a while, and somebody puts Public in the slot, or nothing."""
    from app.othex import channel_slots

    text = "Heron: for the crew only"
    first = SlowRadio({1: now} if now else {}, [(1, text)])
    second = SlowRadio({}, [])
    first.mc.othex_link, second.mc.othex_link = "tcp:a:1", "tcp:b:1"
    await channel_slots.save(first.mc, {1: PRIVATE})
    if between:
        cleared: list[int] = []
        real = second.mc.commands.set_channel

        async def set_channel(channel_idx, *args, **kwargs):
            cleared.append(channel_idx)
            return await real(channel_idx, *args, **kwargs)

        second.mc.commands.set_channel = set_channel
        await connect(second)
        await _until(lambda: _fetching(second))
        assert cleared == []  # all its slots are empty
        assert await channel_slots.load(second.mc) == {}
    await connect(first)
    await _until(lambda: _fetching(first))
    if between or now:
        assert await _stored() == [] and await _kept_aside() == [(1, text)]
    else:
        assert await _stored() == [(PRIVATE, text)]
    assert await channel_slots.load(first.mc) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("now", [None, PRIVATE, PUBLIC])
async def test_a_slot_two_addresses_disagree_on_tells_no_channel(connect, now):
    from app.othex import channel_slots

    text = "Heron: for the crew only"
    radio = SlowRadio({1: now} if now else {}, [(1, text)])
    radio.mc.othex_link = "tcp:a:1"
    await channel_slots.save(_radio_at("tcp:a:1", key=""), {1: PRIVATE})
    await channel_slots.save(_radio_at("tcp:b:1", key=""), {1: PUBLIC})
    await connect(radio)
    await _until(lambda: _fetching(radio))
    assert await _stored() == [] and await _kept_aside() == [(1, text)]


def test_where_a_connection_leads(monkeypatch, tmp_path):
    from meshcore.serial_cx import SerialConnection
    from meshcore.tcp_cx import TCPConnection

    from app.othex import channel_slots

    def link(cx):
        return channel_slots.link_of(MeshCore(cx))

    assert link(TCPConnection("Radio.local", 5000)) == "tcp:radio.local:5000"
    assert channel_slots.link_of(MagicMock(self_info={})) == ""
    names, port = tmp_path / "by-id", tmp_path / "ttyUSB1"
    monkeypatch.setattr(channel_slots, "PORT_NAMES", names)
    assert link(SerialConnection(str(port), 115200)) == f"serial:{port}"
    names.mkdir()
    port.touch()
    (names / "usb-radio-7").symlink_to(port)
    mc = MeshCore(SerialConnection(str(port), 115200))
    assert channel_slots.link_of(mc) == "serial:usb-radio-7"
    (names / "usb-radio-7").unlink()  # unplugged: it stays the same radio
    assert channel_slots.link_of(mc) == "serial:usb-radio-7"


@pytest.mark.asyncio
@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
async def test_a_reply_to_a_send_keeps_its_channel_across_a_reconnect(
    connect, monkeypatch, connection
):
    _quick(monkeypatch, finish=60)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    first = await connect(SlowRadio({0: "C3" * 16}, [(0, "Heron: kept")], [None] * 3))
    for key, reply in ((PRIVATE, "Rowan: just us"), (PUBLIC, None)):
        slot = await _load(first, key)
        if reply:
            await _raw_told(key, reply)
            first.queue.append((slot, reply))
    first.mc.connection_manager._is_connected = False
    second = await connect(SlowRadio(first.slots, list(first.queue)))
    assert not second.queue and _fetching(second)
    assert await _stored() == sorted([("C3" * 16, "Heron: kept"), (PRIVATE, "Rowan: just us")])


@pytest.mark.asyncio
@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
async def test_a_message_for_a_cleared_slot_keeps_its_channel_across_reconnects(
    connect, monkeypatch, connection
):
    _quick(monkeypatch, finish=60)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    first = SlowRadio({0: PRIVATE}, [])

    def came_in_meanwhile():
        first.queue.append((0, "Heron: just us"))
        first.delays.extend([None] * 3)

    first.on_clear = came_in_meanwhile
    await connect(first)
    assert first.slots == {} and len(first.queue) == 1 and not _fetching(first)
    first.mc.connection_manager._is_connected = False

    second = await connect(SlowRadio(first.slots, list(first.queue), [None] * 3))
    assert await _load(second, PUBLIC) == 1  # not the slot the message names
    second.mc.connection_manager._is_connected = False

    third = await connect(SlowRadio(second.slots, list(second.queue)))
    assert _fetching(third) and await _stored() == [(PRIVATE, "Heron: just us")]
    assert third.slots == {}
    third.mc.connection_manager._is_connected = False

    fourth = await connect(SlowRadio({}, [], [None] * 3))  # read out: slot 0 is free again
    assert await _load(fourth, PUBLIC) == 0


@pytest.mark.asyncio
async def test_a_private_hashtag_channel_is_loaded_with_its_own_key(connect, monkeypatch):
    _quick(monkeypatch, finish=60)
    radio = await connect(SlowRadio({0: PRIVATE}, [(0, "Heron: just us")], [None] * 3))
    assert (await ChannelRepository.get_by_key(PRIVATE)).name == "#A7A7"
    assert await _load(radio, PRIVATE) == 0
    assert radio.slots == {0: PRIVATE}  # not the key made from "#A7A7"
    radio.mc.connection_manager._is_connected = False
    await connect(SlowRadio(radio.slots, list(radio.queue)))
    assert await _stored() == [(PRIVATE, "Heron: just us")]


@pytest.mark.asyncio
@pytest.mark.parametrize("skip", [False, True])
async def test_a_slot_with_a_key_and_no_name_is_not_empty(connect, monkeypatch, skip):
    _quick(monkeypatch, finish=60)
    secret = "D4" * 16  # not known to the app
    monkeypatch.setattr(settings, "skip_post_connect_sync", skip, raising=False)
    first = SlowRadio({0: secret}, [(0, "Heron: just us")], [None] * 3)
    first.unnamed = {0}
    await connect(first)
    await radio_sync.othex_slots_before_send(radio_manager, first.mc, PUBLIC)
    assert await _load(first, PUBLIC) == 1
    first.mc.connection_manager._is_connected = False

    monkeypatch.setattr(settings, "skip_post_connect_sync", False, raising=False)
    second = SlowRadio(first.slots, list(first.queue))
    second.unnamed = {0}
    await connect(second)
    assert await _stored() == [(secret, "Heron: just us")]
    assert (await ChannelRepository.get_by_key(secret)).name == "Unnamed D4D4"
    assert second.slots == {}  # the app has it now, as any other channel


@pytest.mark.asyncio
@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
async def test_a_nameless_channel_is_a_channel(connect, monkeypatch, connection):
    _quick(monkeypatch)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    secret = "D4" * 16
    radio = SlowRadio({0: secret, 1: PUBLIC, 2: PRIVATE}, [])
    radio.unnamed = {0, 1, 2}
    await connect(radio)
    # the app knows its key, so live packets on it are read, and nothing is lost when
    # its slot is used again
    assert _fetching(radio) and radio.slots == {}
    names = {c.key: c.name for c in await ChannelRepository.get_all()}
    assert {key: names[key] for key in (secret, PUBLIC, PRIVATE)} == {
        secret: "Unnamed D4D4",
        PUBLIC: "Public",
        PRIVATE: "#private",
    }

    # a reply on it, then the next connect: still the same channel
    assert await _load(radio, secret) == 0
    radio.mc.connection_manager._is_connected = False
    await connect(SlowRadio(radio.slots, [(0, "Heron: just us")]))
    assert await _stored() == [(secret, "Heron: just us")]


@pytest.mark.asyncio
@pytest.mark.parametrize("known", [True, False])
async def test_a_nameless_channel_is_shown_on_a_read_only_radio(connect, known):
    secret = "D4" * 16
    if known:
        await ChannelRepository.upsert(key=secret, name="Crew")
    radio = SlowRadio({3: secret}, [(3, "Heron: just us")])
    radio.unnamed = {3}
    await connect(radio, listen=True)
    channel = await ChannelRepository.get_by_key(secret)
    assert channel.name == ("Crew" if known else "Unnamed D4D4")
    assert await _stored() == [(secret, "Heron: just us")]
    assert radio.slots == {3: secret}
    assert radio_manager.plan_channel_send_slot(secret) == (3, False, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
async def test_a_nameless_channel_keeps_its_slot_until_the_queue_is_read(
    connect, monkeypatch, connection
):
    _quick(monkeypatch, finish=0.1)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    secret = "D4" * 16
    first = SlowRadio({0: secret, 1: PRIVATE}, [], [None] * 3)
    first.unnamed = {0}

    def came_in_meanwhile():
        first.queue.append((0, "Heron: just us"))
        first.delays.extend([None] * 50)

    first.on_clear = came_in_meanwhile
    await connect(first)
    await _until(lambda: first.slots == {} and first.queue)
    async with radio_manager.radio_operation("send"):
        assert await _load(first, PUBLIC) == 2
    first.mc.connection_manager._is_connected = False
    await connect(SlowRadio(first.slots, list(first.queue)))
    assert await _stored() == [(secret, "Heron: just us")]


@pytest.mark.asyncio
@pytest.mark.parametrize("unnamed", [True, False])
async def test_a_slot_denied_by_a_late_error_is_read_again(connect, monkeypatch, unnamed):
    _quick(monkeypatch)
    secret = "D4" * 16
    radio = SlowRadio({0: secret}, [])
    radio.unnamed = {0} if unnamed else set()
    radio.mc.commands.default_timeout = 0.1
    radio.missed = [0]
    radio.slot_errors, radio.late_once = {7: 0.12}, True  # while slot 0 is asked again
    radio.slot_delays = [0.01] * 6 + [0.08]
    await connect(radio)
    await _until(lambda: _fetching(radio))
    assert await ChannelRepository.get_by_key(secret) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
@pytest.mark.parametrize("reading", [True, False])
async def test_no_send_gets_a_slot_the_radio_denied(connect, monkeypatch, connection, reading):
    from fastapi import HTTPException

    _quick(monkeypatch, finish=60)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    radio = SlowRadio({0: PRIVATE}, [], [None] * 3 if reading else [])
    radio.slot_errors = {0: 0.0}
    await connect(radio)
    assert await _load(radio, PUBLIC) == 1 and radio.slots[0] == PRIVATE
    radio.mc.connection_manager._is_connected = False

    none = SlowRadio({}, [])
    none.slot_errors = dict.fromkeys(range(8), 0.0)
    await connect(none)
    with pytest.raises(HTTPException) as refused:
        radio_manager.plan_channel_send_slot(PUBLIC)
    assert refused.value.status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize("said", [PRIVATE, "", "-", "empty"])
async def test_a_held_message_keeps_its_channel_over_many_reconnects(test_db, monkeypatch, said):
    """Its slot goes to another channel once the radio is back and its queue is read."""
    from app.othex import channel_slots
    from app.othex.queue_tap import open_tap

    for key, name in ((PUBLIC, "Public"), (PRIVATE, "#private")):
        await ChannelRepository.upsert(key=key, name=name)
    monkeypatch.setattr(radio_manager, "_meshcore", MagicMock())
    radios = [SlowRadio({}, []) for _ in range(4)]
    taps = [open_tap(radio.mc, {0: ""}) for radio in radios]
    try:
        # the radio that took it off held Public there earlier: that is no answer
        channel_slots.note_read(radios[0].mc, 0, PUBLIC)
        if said:
            state = {"-": "absent", "empty": "empty"}.get(said, "channel")
            key = said if state == "channel" else None
            radio_sync._othex_note_slot(radios[1].mc, taps[1], 0, state, key)
        if said == PRIVATE:  # its queue is read and the slot loaded with Public since
            channel_slots.note_read(radios[1].mc, 0, PUBLIC)
            channel_slots.note_read(radios[2].mc, 0, PUBLIC)
        else:  # not known there, so no send got the slot
            channel_slots.note_read(radios[2].mc, 0, PRIVATE)
        channel_slots.note_read(radios[3].mc, 0, PUBLIC)
        payload = {"channel_idx": 0, "text": "Heron: just us", "sender_timestamp": 1300}
        event = Event(EventType.CHANNEL_MSG_RECV, payload)
        if said == "empty":  # another app emptied it: no guess
            assert await radio_sync._othex_store_queued(radios[0].mc, event)
            assert await _stored() == []
            assert await _kept_aside() == [(0, "Heron: just us")]
        else:
            assert await radio_sync._othex_store_queued(radios[0].mc, event)
            assert await _stored() == [(PRIVATE, "Heron: just us")]
    finally:
        for tap in taps:
            tap.close()


@pytest.mark.asyncio
async def test_a_message_from_a_slot_denied_in_a_later_sync_is_not_guessed(connect, monkeypatch):
    """Slot 0 held Public at the connect and Private since; the radio leaves before it can
    be read again."""
    from app.othex.queue_tap import queue_tap

    _quick(monkeypatch, finish=0.05)
    monkeypatch.setattr(radio_manager, "_connection_info", "Serial: test")
    first = SlowRadio({0: PUBLIC}, [])
    await connect(first)
    assert await _load(first, PRIVATE) == 0 and await _load(first, PUBLIC) == 1

    def came_in_meanwhile():
        first.queue.append((0, "Heron: just us"))

    first.on_clear = came_in_meanwhile
    first.slot_errors = {0: 0.0}
    with patch("app.radio_sync.sync_and_offload_all", radio_sync.sync_and_offload_channels):
        async with radio_manager.radio_operation("periodic_sync") as mc:
            await radio_sync._othex_sync_all_again(mc)
    tap = queue_tap(first.mc)
    await _until(lambda: not first.queue and tap.events)
    first.mc.connection_manager._is_connected = False
    assert first.slots == {0: PRIVATE}

    await connect(SlowRadio(first.slots, []))
    await _until(lambda: tap.task.done())
    assert await _stored() == [(PRIVATE, "Heron: just us")]


@pytest.mark.asyncio
@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
@pytest.mark.parametrize("cut", [True, False])
async def test_a_denied_slot_is_not_taken_for_what_it_held_before(
    connect, monkeypatch, connection, cut
):
    """Slot 0 was cleared with the queue unread, and another app loaded Private in it."""
    _quick(monkeypatch, finish=0.1)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    first = SlowRadio({0: PUBLIC}, [])
    first.on_clear = lambda: first.delays.extend([None] * 50)
    await connect(first)
    await _until(lambda: first.slots == {})
    first.mc.connection_manager._is_connected = False

    second = SlowRadio({0: PRIVATE}, [(0, "Heron: just us")], [None] * 3 if cut else [])
    second.slot_errors = {0: 0.0}
    await connect(second)
    async with radio_manager.radio_operation("send"):
        assert await _load(second, PUBLIC) == 1
    assert second.slots[0] == PRIVATE  # neither cleared nor given to a send
    second.slot_errors = {}
    await _until(lambda: _fetching(second))
    assert await _stored() == []  # it may be from either channel
    assert await _kept_aside() == [(0, "Heron: just us")]


@pytest.mark.asyncio
@pytest.mark.parametrize("listen", [True, False])
async def test_every_connect_tells_what_the_slots_hold(connect, monkeypatch, listen):
    from app.othex import channel_slots

    _quick(monkeypatch)
    gone = SlowRadio({}, [])
    channel_slots.note_connection(gone.mc)
    radio = SlowRadio({0: PRIVATE}, [])
    radio.slot_errors = {2: 0.0}
    await connect(radio, listen=listen)
    said = [channel_slots.slot_of_radio_that_left(gone.mc, idx) for idx in (0, 1, 2, 9)]
    assert said == [PRIVATE, channel_slots.FREE, "-", ""]


@pytest.mark.asyncio
async def test_a_slot_only_remembered_is_asked_for(connect, monkeypatch):
    """The radio says it has 8 slots now; one past them held Public before."""
    from app.othex import channel_slots

    _quick(monkeypatch)
    radio = SlowRadio({9: PRIVATE}, [(9, "Heron: just us")])
    await channel_slots.save(radio.mc, {9: PUBLIC})
    await connect(radio)
    # it holds another channel now, so the message may be from either
    assert await _stored() == [] and await _kept_aside() == [(9, "Heron: just us")]


@pytest.mark.asyncio
async def test_a_message_for_a_nameless_channel_while_slots_are_cleared_shows(connect, monkeypatch):
    _quick(monkeypatch)
    secret = "D4" * 16
    radio = SlowRadio({0: PUBLIC, 1: secret}, [])
    radio.unnamed = {1}
    radio.on_clear = lambda: radio.queue.append((1, "Heron: just us"))
    await connect(radio)
    assert await _stored() == [(secret, "Heron: just us")]
    assert (await ChannelRepository.get_by_key(secret)).name == "Unnamed D4D4"


@pytest.mark.asyncio
@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
@pytest.mark.parametrize("when", ["put off", "periodic"])
async def test_a_message_while_slots_are_cleared_later_keeps_its_channel(
    connect, monkeypatch, connection, when
):
    from app.othex.queue_tap import queue_tap

    _quick(monkeypatch, finish=0.1)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    late = when == "put off"  # the first read was cut short: cleared in the background
    first = SlowRadio({0: PRIVATE} if late else {}, [], [None] * 3 if late else [])

    def came_in_meanwhile():
        first.queue.append((0, "Heron: just us"))
        first.delays.extend([None] * 50)

    first.on_clear = came_in_meanwhile
    await connect(first)
    if not late:
        assert _fetching(first) and await _load(first, PRIVATE) == 0
        with patch("app.radio_sync.sync_and_offload_all", radio_sync.sync_and_offload_channels):
            async with radio_manager.radio_operation("periodic_sync") as mc:
                await radio_sync._othex_sync_all_again(mc)
    await _until(lambda: first.slots == {} and first.queue)
    async with radio_manager.radio_operation("send"):
        assert queue_tap(first.mc) is not None and not _fetching(first)
        assert await _load(first, PUBLIC) == 1  # not the slot the message names
    first.mc.connection_manager._is_connected = False

    second = await connect(SlowRadio(first.slots, list(first.queue)))
    assert _fetching(second) and await _stored() == [(PRIVATE, "Heron: just us")]


@pytest.mark.asyncio
async def test_what_came_in_while_slots_were_cleared_is_read_in_the_background(
    connect, monkeypatch
):
    _quick(monkeypatch, finish=0.1)
    radio = SlowRadio({0: PRIVATE}, [], [None] * 3)

    def came_in_meanwhile():
        radio.queue.append((0, "Heron: just us"))
        radio.delays.extend([None] * 5)

    radio.on_clear = came_in_meanwhile
    await connect(radio)
    await _until(lambda: _fetching(radio))
    assert await _stored() == [(PRIVATE, "Heron: just us")] and radio.slots == {}
    assert await _load(radio, PUBLIC) == 0  # read out: free again


@pytest.mark.asyncio
@pytest.mark.parametrize("skip", [False, True])
async def test_no_slot_is_used_while_what_it_held_is_not_loaded(connect, monkeypatch, skip):
    import sqlite3

    from fastapi import HTTPException

    from app.othex import channel_slots

    _quick(monkeypatch, finish=60 if skip else 0.1)
    monkeypatch.setattr(settings, "skip_post_connect_sync", skip, raising=False)
    first = SlowRadio({}, [(0, "Heron: just us")])
    await channel_slots.save(first.mc, {0: PRIVATE})  # cleared, and the queue not read
    real = channel_slots.load
    monkeypatch.setattr(
        channel_slots, "load", AsyncMock(side_effect=sqlite3.OperationalError("locked"))
    )
    await connect(first)
    for _ in range(2):
        with pytest.raises(HTTPException) as refused:
            await radio_sync.othex_slots_before_send(radio_manager, first.mc, PUBLIC)
        assert refused.value.status_code == 503
    assert first.reads == 0 and len(first.queue) == 1 and not _fetching(first)

    monkeypatch.setattr(channel_slots, "load", real)
    if skip:
        await radio_sync.othex_slots_before_send(radio_manager, first.mc, PUBLIC)
        assert await _load(first, PUBLIC) == 1
        first.mc.connection_manager._is_connected = False
        monkeypatch.setattr(settings, "skip_post_connect_sync", False, raising=False)
        await connect(SlowRadio(first.slots, list(first.queue)))
    else:
        await _until(lambda: _fetching(first))
    assert await _stored() == [(PRIVATE, "Heron: just us")]


@pytest.mark.asyncio
async def test_a_lone_message_waits_until_its_slot_can_be_read(connect, monkeypatch):
    from app.othex import queue_tap

    _quick(monkeypatch, finish=0.02)
    monkeypatch.setattr(queue_tap, "FINISH_DELAY_MAX", 0.02)
    monkeypatch.setattr(queue_tap, "STORE_RETRY", 0.001)
    first = SlowRadio({11: PRIVATE}, [(11, "Heron: just us")])  # it says it has 8 slots
    first.unreadable = {11}
    first.mc.commands.default_timeout = 0.02
    await connect(first)
    task = queue_tap.queue_tap(first.mc).task
    first.mc.connection_manager._is_connected = False
    radio_manager._meshcore = None
    await asyncio.sleep(0.6)  # many more than ten rounds
    assert not task.done() and await _stored() == []

    second = await connect(SlowRadio(first.slots, []))
    await _until(task.done)
    assert await _stored() == [(PRIVATE, "Heron: just us")]
    assert _fetching(second) and second.slots == {11: PRIVATE}


@pytest.mark.asyncio
async def test_a_slot_the_connect_did_not_read_is_asked_for(connect, monkeypatch):
    _quick(monkeypatch)
    radio = SlowRadio({11: PRIVATE}, [(11, "Heron: one"), (11, "Heron: two")])
    await connect(radio)  # it said it has 8 slots
    assert await _stored() == [(PRIVATE, "Heron: one"), (PRIVATE, "Heron: two")]


@pytest.mark.asyncio
async def test_a_late_error_for_another_slot_loses_nothing(connect, monkeypatch):
    _quick(monkeypatch)
    radio = SlowRadio({0: PUBLIC, 1: PRIVATE}, [(1, "Heron: one"), (1, "Heron: two")])
    radio.mc.commands.default_timeout = 0.1
    radio.missed = [1]
    radio.slot_errors, radio.late_once = {7: 0.12}, True  # while slot 1 is asked again
    await connect(radio)
    await _until(lambda: _fetching(radio))
    assert await _stored() == [(PRIVATE, "Heron: one"), (PRIVATE, "Heron: two")]


@pytest.mark.asyncio
async def test_repeated_late_errors_lose_nothing(connect, monkeypatch):
    _quick(monkeypatch)
    radio = SlowRadio({0: PUBLIC, 1: PRIVATE}, [(1, "Heron: one"), (1, "Heron: two")], [0.045, 0.0])
    radio.mc.commands.default_timeout = 0.1
    radio.missed = [1, 1]
    radio.slot_errors = {7: 0.12}
    radio.slot_delays = [0.01] * 6 + [0.085]
    await connect(radio)
    await _until(lambda: _fetching(radio))
    assert await _stored() == [(PRIVATE, "Heron: one"), (PRIVATE, "Heron: two")]


@pytest.mark.asyncio
@pytest.mark.parametrize("known", [True, False])
async def test_a_held_message_outlives_the_connection(connect, monkeypatch, known):
    import sqlite3

    from app.othex import queue_tap

    _quick(monkeypatch, finish=0.05)
    monkeypatch.setattr(queue_tap, "FINISH_DELAY_MAX", 0.05)
    monkeypatch.setattr(queue_tap, "STORE_RETRY", 0.01)
    real = radio_sync.create_fallback_channel_message
    full = AsyncMock(side_effect=sqlite3.OperationalError("database or disk is full"))
    monkeypatch.setattr(radio_sync, "create_fallback_channel_message", full)
    slot = 1 if known else 11  # the radio says it has 8 slots
    first = SlowRadio({slot: PRIVATE}, [(slot, "Heron: one"), (slot, "Heron: two")])
    if not known:
        first.unreadable = {slot}
        first.mc.commands.default_timeout = 0.05
    await connect(first)
    assert len(first.queue) == 1
    first.mc.connection_manager._is_connected = False
    task = queue_tap.queue_tap(first.mc).task
    second = SlowRadio(first.slots, list(first.queue))
    await connect(second)
    await asyncio.sleep(0.3)
    assert not task.done() and await _stored() == []
    monkeypatch.setattr(radio_sync, "create_fallback_channel_message", real)
    await _until(lambda: _fetching(second) and task.done())
    assert await _stored() == [(PRIVATE, "Heron: one"), (PRIVATE, "Heron: two")]


@pytest.mark.asyncio
@pytest.mark.parametrize("waiting", [True, False])
async def test_a_held_message_does_not_hold_up_a_shutdown(connect, monkeypatch, waiting):
    from app.othex import queue_tap

    _quick(monkeypatch, finish=0.05)
    monkeypatch.setattr(queue_tap, "FINISH_DELAY_MAX", 30)
    monkeypatch.setattr(queue_tap, "STORE_RETRY", 0.01)
    closed = AsyncMock(side_effect=RuntimeError("Database not connected"))
    monkeypatch.setattr(radio_sync, "create_fallback_channel_message", closed)
    radio = SlowRadio({1: PRIVATE}, [(1, "Heron: one")])
    await connect(radio)
    tap = queue_tap.queue_tap(radio.mc)
    assert tap.stuck
    if waiting:  # the radio left a while ago
        await connect(SlowRadio({}, []))
        await asyncio.sleep(0.3)
    else:
        await asyncio.sleep(0.01)
        radio_manager._meshcore = None
    tap.task.cancel()
    done, _ = await asyncio.wait([tap.task], timeout=2)
    assert done and len(tap.events) == 1  # left for the shutdown, which puts it aside
    await asyncio.wait_for(radio_sync.othex_store_rest(), 2)
    assert queue_tap.queue_tap(radio.mc) is None and not tap.events
    assert await _kept_aside() == [(1, "Heron: one")]


@pytest.mark.asyncio
async def test_a_storage_failure_keeps_the_rest_on_the_radio(connect, monkeypatch):
    import sqlite3

    from app.othex import queue_tap

    _quick(monkeypatch, finish=0.05)
    monkeypatch.setattr(queue_tap, "FINISH_DELAY_MAX", 0.05)
    monkeypatch.setattr(queue_tap, "STORE_RETRY", 0.01)
    alerts = MagicMock()
    monkeypatch.setattr(radio_sync, "broadcast_error", alerts)
    real = radio_sync.create_fallback_channel_message
    full = AsyncMock(side_effect=sqlite3.OperationalError("database or disk is full"))
    monkeypatch.setattr(radio_sync, "create_fallback_channel_message", full)
    radio = SlowRadio(
        {0: PUBLIC, 1: PRIVATE}, [(1, "Heron: one"), (1, "Heron: three"), (0, "Heron: two")]
    )
    await connect(radio)
    await _until(lambda: full.await_count > 3 * queue_tap.HELD_ROUNDS)
    assert len(radio.queue) == 2 and radio.reads == 1 and not _fetching(radio)
    assert radio.slots == {0: PUBLIC, 1: PRIVATE}
    alerts.assert_called_once()

    monkeypatch.setattr(radio_sync, "create_fallback_channel_message", real)
    await _until(lambda: _fetching(radio))
    assert await _stored() == sorted(
        [(PRIVATE, "Heron: one"), (PRIVATE, "Heron: three"), (PUBLIC, "Heron: two")]
    )


@pytest.mark.asyncio
async def test_a_message_that_can_never_be_stored_does_not_hold_the_rest(connect, monkeypatch):
    from app.othex import queue_tap

    _quick(monkeypatch, finish=0.02)
    monkeypatch.setattr(queue_tap, "FINISH_DELAY_MAX", 0.02)
    monkeypatch.setattr(queue_tap, "STORE_RETRY", 0.001)
    real = radio_sync.create_fallback_channel_message

    async def picky(**kw):
        if kw["message_text"] == "odd":
            raise ValueError("odd")
        return await real(**kw)

    monkeypatch.setattr(radio_sync, "create_fallback_channel_message", picky)
    radio = await connect(SlowRadio({1: PRIVATE}, [(1, "Heron: odd"), (1, "Heron: fine")]))
    await _until(lambda: _fetching(radio))
    assert await _stored() == [(PRIVATE, "Heron: fine")]


@pytest.mark.asyncio
async def test_a_slot_that_answers_late_in_the_connect_is_cleared_too(connect, monkeypatch):
    _quick(monkeypatch)
    radio = SlowRadio({0: PUBLIC, 1: PRIVATE}, [(1, "Heron: kept")])
    radio.mc.commands.default_timeout = 0.05
    radio.missed = [1, 1]
    await connect(radio)
    assert _fetching(radio) and radio.slots == {}
    assert await _stored() == [(PRIVATE, "Heron: kept")]


@pytest.mark.asyncio
@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
async def test_with_the_sync_skipped_the_queue_and_its_slots_stay(connect, monkeypatch, connection):
    from fastapi import HTTPException

    from app.services.radio_runtime import radio_runtime

    _quick(monkeypatch)
    monkeypatch.setattr(settings, "skip_post_connect_sync", True, raising=False)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    radio = await connect(SlowRadio({0: PRIVATE}, [(0, "Heron: just us")]))
    for manager in (radio_runtime, radio_manager):
        await radio_sync.othex_slots_before_send(manager, radio.mc, PUBLIC)
        assert radio_manager.plan_channel_send_slot(PUBLIC) == (1, True, None)
    with pytest.raises(HTTPException) as refused:
        await _command(monkeypatch, "one")
    assert refused.value.status_code == 409
    assert radio.reads == 0 and radio.commands == [] and not _fetching(radio)
    assert radio.slots == {0: PRIVATE}


@pytest.mark.asyncio
@pytest.mark.parametrize("skip_sync", [False, True])
async def test_a_bot_reply_leaves_the_slots_of_queued_messages_alone(
    connect, monkeypatch, skip_sync
):
    from app.othex.bot.engine import GatedRadio
    from app.services import message_send
    from app.services.radio_runtime import radio_runtime

    _quick(monkeypatch)
    monkeypatch.setattr(settings, "skip_post_connect_sync", skip_sync, raising=False)
    radio = await connect(SlowRadio({0: PRIVATE}, [(0, "Heron: just us")], [None] * 3))
    radio.mc._self_info = {"name": "Base", "public_key": "ab" * 32}
    said = radio.mc.commands.send_chan_msg = AsyncMock(return_value=Event(EventType.OK, {}))
    # not `radio_runtime` itself: the wrapper a bot sends through
    await message_send.send_channel_message_to_channel(
        channel=await ChannelRepository.get_by_key(PUBLIC),
        channel_key_upper=PUBLIC,
        key_bytes=bytes.fromhex(PUBLIC),
        text="pong",
        radio_manager=GatedRadio(radio_runtime, lambda: None),
        broadcast_fn=MagicMock(),
        error_broadcast_fn=MagicMock(),
        now_fn=time.time,
        temp_radio_slot=0,
    )
    assert said.await_args.kwargs["chan"] == 1
    assert radio.slots == {0: PRIVATE, 1: PUBLIC}


@pytest.mark.asyncio
async def test_a_send_with_no_free_slot_waits_for_the_queue(connect, monkeypatch):
    from fastapi import HTTPException

    _quick(monkeypatch)
    slots = {i: f"{i:02X}" * 16 for i in range(8)}
    radio = await connect(SlowRadio(slots, [(0, "Heron: one")], [None] * 3))
    with pytest.raises(HTTPException) as err:
        radio_manager.plan_channel_send_slot(PUBLIC)
    assert err.value.status_code == 503
    await _until(lambda: _fetching(radio))
    assert radio_manager.plan_channel_send_slot(PUBLIC)[0] == 0


@pytest.mark.asyncio
async def test_a_reconnect_before_the_queue_is_read_loses_nothing(connect, monkeypatch):
    _quick(monkeypatch, finish=5)
    first = SlowRadio({1: PRIVATE}, [(1, "Heron: one"), (1, "Heron: two")], [0.0] + [None] * 3)
    await connect(first)
    assert await _stored() == [(PRIVATE, "Heron: one")] and first.queue
    first.mc.connection_manager._is_connected = False
    again = await connect(SlowRadio(first.slots, list(first.queue)))
    assert _fetching(again) and not again.queue
    assert await _stored() == [(PRIVATE, "Heron: one"), (PRIVATE, "Heron: two")]


@pytest.mark.asyncio
async def test_a_short_link_drop_does_not_end_the_reading(connect, monkeypatch):
    _quick(monkeypatch)
    radio = SlowRadio({1: PRIVATE}, [(1, "Heron: one"), (1, "Heron: two")], [None] * 3)
    await connect(radio)
    # a reconnect of the library that was already under way when the setup began
    radio.mc.connection_manager._is_connected = False
    await asyncio.sleep(0.6)
    assert radio.queue and not _fetching(radio)
    radio.mc.connection_manager._is_connected = True
    await _until(lambda: _fetching(radio))
    assert await _stored() == [(PRIVATE, "Heron: one"), (PRIVATE, "Heron: two")]


@pytest.mark.asyncio
@pytest.mark.parametrize("connection", ["TCP: 127.0.0.1:5000", "Serial: /dev/ttyACM0"])
async def test_a_slot_given_away_during_a_link_drop_keeps_its_messages_apart(
    connect, monkeypatch, connection
):
    _quick(monkeypatch)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    radio = SlowRadio({0: PUBLIC}, [])
    link = radio.mc.connection_manager
    link.auto_reconnect = True
    # the slots are cleared, and the radio is silent when its queue is read once more
    radio.on_clear = lambda: radio.delays.extend([None] * 3)
    await connect(radio)
    assert radio.slots == {} and not _fetching(radio)
    await link.handle_disconnect("tcp_disconnect")
    # another app loads a channel, and a message comes in on it
    radio.slots[0] = PRIVATE
    radio.queue.append((0, "Heron: just us"))
    await asyncio.sleep(1.3)  # the library would be back by now, and nobody would know
    assert not radio.mc.is_connected and len(radio.queue) == 1

    again = await connect(SlowRadio(radio.slots, list(radio.queue)))  # the monitor's
    assert _fetching(again) and await _stored() == []
    assert await _kept_aside() == [(0, "Heron: just us")]
    assert not [d for kind, d in connect.broadcasts if d.get("conversation_key") == PUBLIC]


@pytest.mark.asyncio
@pytest.mark.parametrize("drops_at", ["a slot read", "a clear"])
async def test_a_link_that_drops_during_the_connect_does_not_hold_it_up(
    connect, monkeypatch, drops_at
):
    """Nothing is asked slot after slot of a link that is down: the next connect comes soon."""
    _quick(monkeypatch)
    radio = SlowRadio({i: PRIVATE if i else PUBLIC for i in range(8)}, [(1, "Heron: just us")])
    link, real, code = radio.mc.connection_manager, radio.send, 0x1F
    if drops_at == "a clear":
        code = 0x20
    link.auto_reconnect = True

    async def send(data):
        if data[0] == code and data[1] == 2:
            await link.handle_disconnect("tcp_disconnect")
        if link.is_connected:
            await real(data)

    radio.send = send
    started = time.monotonic()
    await connect(radio)
    assert time.monotonic() - started < 4  # one answer that never came
    assert not radio.mc.is_connected and not _fetching(radio)
    assert len(radio.slots) == (6 if code == 0x20 else 8)
    again = await connect(SlowRadio(radio.slots, list(radio.queue)))
    assert _fetching(again) and await _stored() == [(PRIVATE, "Heron: just us")]


@pytest.mark.asyncio
async def test_the_library_restores_a_link_only_while_no_queue_waits(connect, monkeypatch):
    _quick(monkeypatch)
    radio = SlowRadio({0: PUBLIC}, [(0, "Rowan: hello")], [None] * 3)
    link = radio.mc.connection_manager
    link.auto_reconnect = True
    seen: list[bool] = []
    radio.on_clear = lambda: seen.append(link.auto_reconnect)
    await connect(radio)
    assert not link.auto_reconnect  # the queue is not read out yet
    await _until(lambda: _fetching(radio))
    assert link.auto_reconnect and seen == [False]
    # the periodic sync, with no queue open when it begins
    radio.slots[0] = PRIVATE
    radio.on_clear = lambda: seen.append(link.auto_reconnect)
    await radio_sync.sync_and_offload_channels(radio.mc)
    assert not link.auto_reconnect  # what came in meanwhile is read next
    await radio_sync.othex_read_after_clear(radio_manager, radio.mc)
    assert link.auto_reconnect and seen == [False, False] and not radio.slots
    await link.handle_disconnect("tcp_disconnect")
    await _until(lambda: radio.mc.is_connected)
    # a disconnect while a queue waits: the library stays off after it
    tap = queue_tap.open_tap(radio.mc)
    await radio_manager._disable_meshcore_auto_reconnect(radio.mc)
    tap.close()
    tap.close()
    assert not link.auto_reconnect


@pytest.mark.asyncio
async def test_a_held_queue_keeps_what_its_slots_held(connect, monkeypatch):
    """Cleared by the main radio, then listen-only: a message that cannot be stored leaves
    the rest on the radio, and the next connect still knows the channel."""
    from app.othex import channel_slots

    _quick(monkeypatch)
    first = SlowRadio({0: PRIVATE}, [])

    def came_in_meanwhile():
        first.queue.extend([(5, "Rowan: from nowhere"), (0, "Heron: just us")])
        first.delays.extend([None] * 9)

    first.on_clear = came_in_meanwhile
    await connect(first)
    first.mc.connection_manager._is_connected = False
    aside, told = channel_slots.keep_aside, []
    full = AsyncMock(side_effect=OSError("disk full"))
    monkeypatch.setattr(channel_slots, "keep_aside", full)
    second = await connect(SlowRadio({}, list(first.queue)), listen=True)
    assert len(second.queue) == 1 and await _stored() == [] and full.await_count == 3

    async def kept(_mc, idx, text, *_a):
        told.append((idx, text))
        await aside(_mc, idx, text, *_a)

    monkeypatch.setattr(channel_slots, "keep_aside", kept)
    second.queue.insert(0, (5, "Rowan: from nowhere"))  # nothing tells its channel
    second.mc.connection_manager._is_connected = False
    await connect(SlowRadio({}, list(second.queue)), listen=True)
    assert await _stored() == [(PRIVATE, "Heron: just us")] and told == [(5, "Rowan: from nowhere")]


@pytest.mark.asyncio
async def test_a_message_answered_after_the_queue_was_called_empty_is_stored(connect, monkeypatch):
    _quick(monkeypatch)
    radio = await connect(SlowRadio({1: PRIVATE}, [(1, "Heron: slow")], [0.13]))
    assert _fetching(radio)
    assert await _stored() == [(PRIVATE, "Heron: slow")]


@pytest.mark.asyncio
async def test_a_late_slot_answer_is_not_taken_for_the_next_slot(connect):
    radio = SlowRadio({0: PUBLIC, 1: PRIVATE}, [(1, "Heron: for the crew only")])
    radio.slot_delays = [1.03]  # Public's answer comes while slot 1 is asked about
    await connect(radio)
    assert await _stored() == [(PRIVATE, "Heron: for the crew only")]
    assert radio.slots == {}


@pytest.mark.asyncio
async def test_listen_only_leaves_the_rest_on_the_radio_when_storing_fails(connect, monkeypatch):
    monkeypatch.setattr("app.websocket.broadcast_error", lambda *_a, **_kw: None)
    calls = 0

    async def slow_failure(**_kw):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.4)
        raise OSError("disk full")

    monkeypatch.setattr(radio_sync, "create_fallback_channel_message", slow_failure)
    radio = SlowRadio(
        {0: PUBLIC, 1: PRIVATE},
        [(1, "Heron: one"), (0, "Heron: two"), (1, "Heron: three"), (0, "Heron: four")],
        [LATE],
    )
    await connect(radio, listen=True)
    await _until(lambda: readonly.queue_halted(radio_manager))
    await asyncio.sleep(0.5)
    assert calls == 3  # tried three times, then given up on
    assert [text for _, text in radio.queue] == ["Heron: two", "Heron: three", "Heron: four"]
    assert radio.reads == 1 and not _fetching(radio)
    assert await _stored() == []


@pytest.mark.asyncio
async def test_nothing_starts_the_fetcher_while_the_queue_is_unread(connect, monkeypatch):
    from app.othex import queue_tap

    monkeypatch.setattr(queue_tap, "REPLY_TIMEOUT", 0.05)
    monkeypatch.setattr(queue_tap, "LATE_REPLY", 0.05)
    monkeypatch.setattr(queue_tap, "FINISH_DELAY", 0.4)
    radio = SlowRadio({1: PRIVATE}, [(1, "Heron: kept")], [None] * 3)
    await connect(radio)
    assert queue_tap.queue_tap(radio.mc).unread
    async with radio_manager.radio_operation("send", suspend_auto_fetch=True):
        pass
    assert not _fetching(radio)
    assert await radio_sync.poll_for_messages(radio.mc) == 0  # reads on, reports nothing missed
    await _until(lambda: _fetching(radio))
    assert await _stored() == [(PRIVATE, "Heron: kept")]
    assert queue_tap.queue_tap(radio.mc) is None


@pytest.mark.asyncio
async def test_a_setup_that_ends_half_way_still_finishes_the_queue(connect, monkeypatch):
    from app.othex import queue_tap
    from app.services import radio_lifecycle

    monkeypatch.setattr(radio_lifecycle, "POST_CONNECT_SETUP_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(queue_tap, "FINISH_DELAY", 0.2)
    radio = SlowRadio({1: PRIVATE}, [(1, "Heron: kept")], [None])
    with pytest.raises(TimeoutError):
        await connect(radio)
    await _until(lambda: _fetching(radio))
    assert await _stored() == [(PRIVATE, "Heron: kept")]


@pytest.mark.asyncio
async def test_the_next_try_reads_nothing_before_it_knows_the_slots(connect, monkeypatch):
    """The reader that the half-finished try left on does not go on beside the next one."""
    from app.othex import queue_tap
    from app.services import radio_lifecycle

    monkeypatch.setattr(radio_lifecycle, "POST_CONNECT_SETUP_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(queue_tap, "FINISH_DELAY", 0.2)
    radio = SlowRadio({1: PRIVATE}, [], [None])
    with pytest.raises(TimeoutError):
        await connect(radio, listen=True)
    await _until(lambda: _fetching(radio))

    async def arrives_meanwhile(_mc):
        radio.queue.append((1, "Heron: kept"))
        await radio.mc.dispatcher.dispatch(Event(EventType.MESSAGES_WAITING, {}))
        await asyncio.sleep(0.1)
        raise OSError("the radio does not answer")

    reads = radio.reads
    with pytest.raises(OSError):
        await connect(radio, listen=True, key_export=arrives_meanwhile)
    assert not _fetching(radio) and radio.reads == reads
    assert [text for _, text in radio.queue] == ["Heron: kept"] and await _stored() == []
    await connect(radio, listen=True)  # the try that gets through has it, in its own channel
    await _until(lambda: _fetching(radio))
    assert await _stored() == [(PRIVATE, "Heron: kept")]


@pytest.mark.asyncio
async def test_a_store_is_tried_three_times(connect, monkeypatch):
    from app.othex import queue_tap

    monkeypatch.setattr(queue_tap, "STORE_RETRY", 0.01)
    real, calls = radio_sync.create_fallback_channel_message, 0

    async def busy_twice(**kw):
        nonlocal calls
        calls += 1
        if calls < 3:
            raise OSError("database is locked")
        return await real(**kw)

    monkeypatch.setattr(radio_sync, "create_fallback_channel_message", busy_twice)
    radio = await connect(SlowRadio({1: PRIVATE}, [(1, "Heron: kept")]), listen=True)
    assert calls == 3 and _fetching(radio)
    assert await _stored() == [(PRIVATE, "Heron: kept")]


@pytest.mark.asyncio
async def test_a_message_that_came_in_just_before_the_radio_left_is_stored(connect, monkeypatch):
    from app.othex import queue_tap

    monkeypatch.setattr(queue_tap, "REPLY_TIMEOUT", 0.05)
    monkeypatch.setattr(queue_tap, "LATE_REPLY", 0.05)
    monkeypatch.setattr(queue_tap, "FINISH_DELAY", 0.4)
    radio = SlowRadio({1: PRIVATE}, [(1, "Heron: kept")], [None, None, 0.3])
    await connect(radio)
    tap = queue_tap.queue_tap(radio.mc)
    async with radio_manager.radio_operation("send"):
        await _until(lambda: tap.events)
        radio.mc.connection_manager._is_connected = False
        radio_manager._meshcore = None
        radio_manager._reset_connected_runtime_state()
    await tap.task
    assert await _stored() == [(PRIVATE, "Heron: kept")]


@pytest.mark.asyncio
async def test_a_message_of_a_radio_that_left_never_takes_the_next_ones_channel(test_db):
    from app.othex import channel_slots
    from app.othex.queue_tap import ABSENT, open_tap

    await ChannelRepository.upsert(key=PUBLIC, name="Public")
    gone = SlowRadio({}, [])
    tap = open_tap(gone.mc, {1: ""})  # its slot 1 could not be read
    before = radio_manager._meshcore
    radio_manager._reset_connected_runtime_state()
    radio_manager._meshcore = MagicMock()  # the replacement holds Public there
    radio_manager.remember_pending_message_channel_slot(PUBLIC, 1)
    radio_manager.note_channel_slot_loaded(PUBLIC, 1)
    payload = {"channel_idx": 1, "text": "Heron: for the crew only", "sender_timestamp": 1300}
    try:
        for said in ("", ABSENT):  # held until that radio comes back; "-" is no channel
            tap.slots[1] = said
            channel_slots.note_read(gone.mc, 1, ABSENT)
            with pytest.raises(TimeoutError):
                await radio_sync._othex_store_queued(
                    gone.mc, Event(EventType.CHANNEL_MSG_RECV, payload)
                )
        back = SlowRadio({}, [])  # the same radio, connected again
        channel_slots.note_read(back.mc, 1, ABSENT)
        with pytest.raises(LookupError):
            await radio_sync._othex_store_queued(
                gone.mc, Event(EventType.CHANNEL_MSG_RECV, payload)
            )
    finally:
        tap.close()
        radio_manager._reset_connected_runtime_state()
        radio_manager._meshcore = before
    assert await _stored() == []


@pytest.mark.asyncio
async def test_nothing_is_read_while_a_slot_is_unknown(connect, monkeypatch):
    from app.othex.queue_tap import queue_tap

    _quick(monkeypatch)
    alerts = MagicMock()
    monkeypatch.setattr(radio_sync, "broadcast_error", alerts)
    radio = SlowRadio({0: PUBLIC, 1: PRIVATE}, [(1, "Heron: kept"), (0, "Rowan: hello")])
    radio.unreadable = {1}
    radio.mc.commands.default_timeout = 0.05
    await connect(radio)
    await radio_sync.poll_for_messages(radio.mc)
    await asyncio.sleep(0.8)  # the background reading asked for the slot again
    assert radio.reads == 0 and len(radio.queue) == 2 and not _fetching(radio)
    assert radio.slots == {0: PUBLIC, 1: PRIVATE}
    assert queue_tap(radio.mc) is not None
    alerts.assert_called_once()

    radio.unreadable = set()
    await _until(lambda: _fetching(radio))
    assert await _stored() == sorted([(PRIVATE, "Heron: kept"), (PUBLIC, "Rowan: hello")])
    assert radio.slots == {}


REPEATER = "5E" * 32


async def _command(monkeypatch, how: str):
    from app.models import Contact
    from app.routers import server_control

    monkeypatch.setattr(server_control, "_ensure_on_radio", AsyncMock())
    contact = Contact(public_key=REPEATER.lower(), name="Hilltop", type=2)
    if how == "one":
        return await server_control.send_contact_cli_command(contact, "ver", operation_name="t")
    return await server_control.batch_cli_fetch(contact, "t", [("ver", "firmware")])


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["one", "batch"])
@pytest.mark.parametrize("listen", [False, True])
async def test_a_repeater_command_never_reads_past_a_held_queue(connect, monkeypatch, listen, how):
    from fastapi import HTTPException

    _quick(monkeypatch, finish=60)
    radio = SlowRadio({0: PUBLIC, 1: PRIVATE}, [(1, "Heron: kept"), (0, "Rowan: hello")])
    radio.unreadable = {1}
    radio.mc.commands.default_timeout = 0.05
    await connect(radio, listen=listen)
    with pytest.raises(HTTPException) as refused:
        await _command(monkeypatch, how)
    assert refused.value.status_code == 409
    assert radio.commands == [] and radio.reads == 0 and len(radio.queue) == 2


@pytest.mark.asyncio
async def test_a_command_stops_reading_at_a_message_it_cannot_store(connect, monkeypatch):
    _quick(monkeypatch)
    radio = await connect(SlowRadio({1: PRIVATE}, []), listen=True)
    send = radio.mc.commands.send_cmd

    async def heard_meanwhile(*args, **kw):
        radio.queue.extend([(1, "Heron: lost"), (1, "Heron: stays"), (1, "Heron: stays too")])
        return await send(*args, **kw)

    monkeypatch.setattr(radio.mc.commands, "send_cmd", heard_meanwhile)
    monkeypatch.setattr(
        radio_sync, "create_fallback_channel_message", AsyncMock(side_effect=OSError("disk"))
    )
    reply = await _command(monkeypatch, "one")
    assert "no response" in reply.response and radio.commands
    assert len(radio.queue) == 2 and not _fetching(radio)
    assert readonly.queue_halted(radio_manager)


@pytest.mark.asyncio
async def test_an_answer_about_another_slot_is_not_taken(test_db):
    await ChannelRepository.upsert(key=PUBLIC, name="Public")
    radio_manager._reset_connected_runtime_state()
    radio_manager.remember_pending_message_channel_slot(PRIVATE, 1)
    mc = MagicMock()
    mc.commands.get_channel = AsyncMock(
        return_value=Event(
            EventType.CHANNEL_INFO,
            {
                "channel_idx": 0,
                "channel_name": "Public",
                "channel_secret": bytes.fromhex(PUBLIC),
            },
        )
    )
    try:
        key, _ = await radio_sync._resolve_channel_for_pending_message(mc, 1)
    finally:
        radio_manager._reset_connected_runtime_state()
    assert key == PRIVATE


@pytest.mark.asyncio
@pytest.mark.parametrize("told", [None, PRIVATE, PUBLIC])
async def test_a_message_that_may_be_from_either_of_two_channels_goes_to_neither(
    connect, monkeypatch, told
):
    """A private message comes in while the slots are cleared; before the next connect
    another app loads Public in that slot."""
    from app.othex import channel_slots, queue_tap

    _quick(monkeypatch, finish=5)
    errors: list[str] = []
    monkeypatch.setattr("app.websocket.broadcast_error", lambda what, _d=None: errors.append(what))
    first = SlowRadio({0: PRIVATE}, [])

    def came_in_meanwhile():
        first.queue.extend([(0, "Heron: just us"), (0, "Heron: still us")])
        first.delays.extend([None] * 3)

    first.on_clear = came_in_meanwhile
    await connect(first)
    assert first.slots == {} and len(first.queue) == 2
    first.mc.connection_manager._is_connected = False
    if told:  # its raw packet came in on another way
        await _raw_told(told, "Heron: just us")

    again = await connect(SlowRadio({0: PUBLIC}, list(first.queue)))
    assert _fetching(again) and not again.queue
    assert await _stored() == ([(told, "Heron: just us")] if told else [])
    both = [(0, "Heron: just us"), (0, "Heron: still us")]
    assert await _kept_aside() == (both[1:] if told else both)
    assert errors.count("Queued messages kept aside") == 1
    assert not [d for _k, d in connect.broadcasts if d.get("conversation_key") == PUBLIC]
    # read out: what comes in now is from the channel the slot holds
    assert await channel_slots.load(again.mc) == {} and queue_tap.queue_tap(again.mc) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("compared", [False, True])
@pytest.mark.parametrize("stored", [None, PUBLIC, PRIVATE])
async def test_a_held_message_of_a_slot_that_changed_is_kept_aside(
    test_db, monkeypatch, compared, stored
):
    """Taken off before its slot was known; then the radio is back with another channel."""
    from app.othex import channel_slots
    from app.othex.queue_tap import open_tap

    gone, back = SlowRadio({}, []), SlowRadio({}, [])
    monkeypatch.setattr(radio_manager, "_meshcore", back.mc)
    tap = open_tap(gone.mc, {0: ""})
    aside: list[str] = []
    real = channel_slots.keep_aside

    async def keep(mc, idx, text, at, why):
        aside.append(text)
        await real(mc, idx, text, at, why)

    monkeypatch.setattr(channel_slots, "keep_aside", keep)
    try:
        await channel_slots.save(gone.mc, {0: PRIVATE})
        channel_slots.note_read(back.mc, 0, PUBLIC)
        if compared:
            channel_slots.note_memory(back.mc, {0: PRIVATE})
            await channel_slots.forget(back.mc)
        if stored:
            await ChannelRepository.upsert(key=stored, name="Crew")
            await _raw_told(stored, "Heron: just us")
        payload = {"channel_idx": 0, "text": "Heron: just us", "sender_timestamp": 1300}
        event = Event(EventType.CHANNEL_MSG_RECV, payload)
        assert await radio_sync._othex_store_queued(gone.mc, event)
        assert await _stored() == ([(stored, "Heron: just us")] if stored else [])
        if not stored:
            assert await _kept_aside() == [(0, "Heron: just us")]
        else:
            assert not aside
    finally:
        tap.close()


@pytest.mark.asyncio
async def test_a_message_that_cannot_be_kept_aside_waits(connect, monkeypatch):
    from app.othex import channel_slots

    _quick(monkeypatch, finish=0.1)
    real, full = channel_slots.keep_aside, [True]

    async def keep(*args):
        if full[0]:
            raise OSError("disk full")
        await real(*args)

    monkeypatch.setattr(channel_slots, "keep_aside", keep)
    radio = SlowRadio({0: PUBLIC}, [(0, "Heron: just us")])
    await channel_slots.save(radio.mc, {0: PRIVATE})
    await connect(radio)
    assert not _fetching(radio) and await _stored() == []
    full[0] = False
    await _until(lambda: _fetching(radio))
    assert await _kept_aside() == [(0, "Heron: just us")] and await _stored() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("events", [1, 2, 5])
async def test_a_link_that_drops_with_news_in_can_be_let_go(connect, monkeypatch, events):
    """The library stops handling events first, and then waits for them all."""
    _quick(monkeypatch, finish=5)
    radio = SlowRadio({1: PRIVATE}, [(1, "Heron: one"), (1, "Heron: two")], [0.0] + [None] * 3)
    await connect(radio)
    from app.othex.queue_tap import queue_tap

    tap = queue_tap(radio.mc)
    for _ in range(events):
        radio.mc.dispatcher.queue.put_nowait(Event(EventType.MESSAGES_WAITING, {}))
    late = {"channel_idx": 1, "text": "Heron: three", "sender_timestamp": 1303}
    radio.mc.dispatcher.queue.put_nowait(Event(EventType.CHANNEL_MSG_RECV, late))
    await radio.mc.connection_manager.handle_disconnect("ble_disconnect")
    await asyncio.wait_for(radio_manager.disconnect(), 2)
    assert radio_manager._meshcore is None and not radio_manager._operation_lock.locked()
    await _until(lambda: tap.task.done())
    assert (PRIVATE, "Heron: three") in await _stored()  # it was off the radio already


@pytest.mark.asyncio
async def test_a_library_that_does_not_let_go_is_closed_anyway(connect, monkeypatch):
    from app.othex import teardown

    monkeypatch.setattr(teardown, "DISCONNECT", 0.1)
    radio = SlowRadio({}, [])
    closed = radio.disconnect = AsyncMock()
    await connect(radio)
    radio.mc.disconnect = lambda: asyncio.sleep(60)
    await asyncio.wait_for(radio_manager.disconnect(), 2)
    closed.assert_awaited()
    assert radio_manager._meshcore is None and not radio_manager._operation_lock.locked()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "comes", ["on its way", "just before", "while it settles", "as the link closes"]
)
async def test_a_message_that_comes_in_with_the_disconnect_is_stored(connect, monkeypatch, comes):
    """Real bytes over a real socket: the library decodes them a moment after they came in."""
    from meshcore.tcp_cx import TCPConnection

    from app.othex.queue_tap import queue_tap

    _quick(monkeypatch, finish=5)
    radio = SlowRadio({1: PRIVATE}, [(1, "Heron: one")], [None] * 3)
    await connect(radio)
    tap, cx = queue_tap(radio.mc), TCPConnection("127.0.0.1", 1)
    cx.set_reader(radio.mc._reader)
    sent = bytes([0x08, 1, 0xFF, 0]) + (1303).to_bytes(4, "little") + b"Heron: late"
    frame = b"\x3e" + len(sent).to_bytes(2, "little") + sent

    def come_in():
        cx.handle_rx(frame)

    async def close():
        if comes == "as the link closes":
            come_in()

    radio.disconnect = close
    if comes == "on its way":
        asyncio.get_running_loop().call_later(0.5, come_in)
    elif comes == "while it settles":
        asyncio.get_running_loop().call_later(0.01, come_in)
    elif comes == "just before":
        come_in()
    await asyncio.wait_for(radio_manager.disconnect(), 4)
    await _until(lambda: tap.task.done())
    assert await _stored() == [(PRIVATE, "Heron: late")]


@pytest.mark.asyncio
async def test_the_message_the_fetcher_asked_for_is_waited_for():
    """And it asks for no other one: that would be off the radio and nowhere."""
    from app.othex import teardown

    radio = SlowRadio({}, [])
    got: list[str] = []
    await radio.mc.dispatcher.start()
    radio.mc.subscribe(EventType.CHANNEL_MSG_RECV, lambda e: got.append(e.payload["text"]))
    await radio.mc.start_auto_message_fetching()
    radio.queue.extend([(0, "Heron: one"), (0, "Heron: two")])
    radio.delays.append(0.4)
    await radio.mc.dispatcher.dispatch(Event(EventType.MESSAGES_WAITING, {}))
    await _until(lambda: radio.reads == 2)
    await asyncio.wait_for(teardown.disconnect(radio.mc), 2)
    assert got == ["Heron: one"] and len(radio.queue) == 1


@pytest.mark.asyncio
async def test_a_message_asked_for_by_someone_stopped_since_is_waited_for():
    from app.othex import teardown

    radio = SlowRadio({}, [(0, "Heron: one")], [0.4])
    got: list[str] = []
    await radio.mc.dispatcher.start()
    radio.mc.subscribe(EventType.CHANNEL_MSG_RECV, lambda e: got.append(e.payload["text"]))
    ask = asyncio.create_task(radio.mc.commands.get_msg())
    await _until(lambda: radio.reads == 1)
    ask.cancel()
    await asyncio.wait_for(teardown.disconnect(radio.mc), 2)
    assert got == ["Heron: one"]


@pytest.mark.asyncio
async def test_a_silent_radio_is_let_go_soon(connect, monkeypatch):
    _quick(monkeypatch, finish=5)
    radio = SlowRadio({1: PRIVATE}, [(1, "Heron: one")], [None] * 50)
    closed = radio.disconnect = AsyncMock()
    await connect(radio)
    await asyncio.wait_for(radio_manager.disconnect(), 3.5)
    closed.assert_awaited()
    assert radio_manager._meshcore is None and not radio_manager._operation_lock.locked()


@pytest.mark.asyncio
@pytest.mark.parametrize("after", [0.01, 0.5, 2.03, 2.1])
async def test_a_disconnect_cancelled_half_way_still_closes(connect, monkeypatch, after):
    _quick(monkeypatch, finish=5)
    radio = SlowRadio({1: PRIVATE}, [(1, "Heron: one")], [None] * 50)
    closed = radio.disconnect = AsyncMock()
    await connect(radio)
    task = asyncio.create_task(radio_manager.disconnect())
    await asyncio.sleep(after)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    closed.assert_awaited()
    assert not radio.mc.is_connected and not radio_manager._operation_lock.locked()
    await asyncio.wait_for(radio_manager.disconnect(), 8)
    assert radio_manager._meshcore is None


async def _shut_down(monkeypatch, read):
    """The app stops as it really does. Returns what ``read`` finds as the database closes."""
    import app.main as main
    from app.fanout.manager import fanout_manager

    found = []

    async def closing():
        found.append(await read())

    monkeypatch.setattr(main, "db", MagicMock(connect=AsyncMock(), disconnect=closing))
    monkeypatch.setattr("app.push.vapid.ensure_vapid_keys", AsyncMock())
    monkeypatch.setattr(main, "start_radio_stats_sampling", AsyncMock())
    monkeypatch.setattr(radio_manager, "start_connection_monitor", AsyncMock())
    monkeypatch.setattr(main, "_startup_radio_connect_and_setup", AsyncMock())
    monkeypatch.setattr(fanout_manager, "load_from_db", AsyncMock())
    monkeypatch.setattr(fanout_manager, "stop_all", AsyncMock())
    running = main.lifespan(main.app)
    await running.__aenter__()
    await asyncio.wait_for(running.__aexit__(None, None, None), 10)
    return found[0]


@pytest.mark.asyncio
async def test_the_app_stops_with_a_direct_message_on_its_way(connect, monkeypatch):
    async def direct():
        return [m.text for m in await MessageRepository.get_all(msg_type="PRIV")]

    radio = SlowRadio({0: PUBLIC}, [])
    await connect(radio)
    await _until(lambda: _fetching(radio))
    asked, real = radio.reads, radio_manager.disconnect
    payload = {"pubkey_prefix": "ab" * 6, "text": "see you at the ramp", "path_len": 0}
    late = Event(EventType.CONTACT_MSG_RECV, {**payload, "sender_timestamp": 1303, "txt_type": 0})

    async def disconnect():  # the answer comes in once the radio is being let go
        asyncio.get_running_loop().call_later(0.4, radio.mc.dispatcher.queue.put_nowait, late)
        await real()

    monkeypatch.setattr(radio_manager, "disconnect", disconnect)
    radio.delays.append(None)
    await radio.mc.dispatcher.dispatch(Event(EventType.MESSAGES_WAITING, {}))
    await _until(lambda: radio.reads == asked + 1)
    assert await _shut_down(monkeypatch, direct) == ["see you at the ramp"]


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", ["known", "never read"])
async def test_the_app_stops_with_a_queued_message_not_stored_yet(connect, monkeypatch, slot):
    from app.othex.queue_tap import queue_tap

    _quick(monkeypatch, finish=5)
    real = radio_sync._othex_store_queued

    async def slow(mc, event):
        await asyncio.sleep(2.5 if slot == "known" else 0)  # longer than the link takes to close
        return await real(mc, event)

    monkeypatch.setattr(radio_sync, "_othex_store_queued", slow)
    radio = SlowRadio({1: PRIVATE}, [(1, "Heron: one")], [None] * 50)
    await connect(radio)
    tap = queue_tap(radio.mc)
    if slot == "never read":
        tap.slots[1] = ""
        radio.unreadable.add(1)
    late = {"channel_idx": 1, "text": "Heron: late", "sender_timestamp": 1303}
    radio.mc.dispatcher.queue.put_nowait(Event(EventType.CHANNEL_MSG_RECV, late))

    async def both():
        return await _stored(), await _kept_aside() if slot == "never read" else []

    stored, aside = await _shut_down(monkeypatch, both)
    if slot == "known":
        assert stored == [(PRIVATE, "Heron: late")]
    else:
        assert stored == [] and aside == [(1, "Heron: late")]
    assert queue_tap(radio.mc) is None


@pytest.mark.asyncio
async def test_the_app_stops_in_the_middle_of_a_poll(connect, monkeypatch):
    """The poll stores the message it asked for; the next one stays on the radio."""
    radio = SlowRadio({1: PRIVATE}, [])
    await connect(radio, listen=True)  # its slots stay as they are
    await _until(lambda: _fetching(radio))
    asked, stop = radio.reads, radio_sync.stop_message_polling

    async def stop_polling():
        radio.queue.extend([(1, "Heron: one"), (1, "Heron: two")])
        radio.delays.extend([0.4, 0.42])
        radio_manager.othex_closing = False  # not by monkeypatch: that would put True back
        radio_sync.start_message_polling()
        await _until(lambda: radio.reads > asked)
        radio_manager.othex_closing = True
        await stop()

    monkeypatch.setattr(radio_sync, "MESSAGE_POLL_AUDIT_INTERVAL", 0.01)
    monkeypatch.setattr("app.main.stop_message_polling", stop_polling)
    assert await _shut_down(monkeypatch, _stored) == [(PRIVATE, "Heron: one")]
    assert [text for _, text in radio.queue] == ["Heron: two"]
    assert radio_manager.othex_closing is False


@pytest.mark.asyncio
async def test_a_stop_that_failed_does_not_keep_the_next_start_from_reading(connect, monkeypatch):
    await connect(SlowRadio({}, []))
    monkeypatch.setattr(radio_manager, "othex_closing", False)
    with patch("app.main.stop_periodic_sync", new=AsyncMock(side_effect=OSError("disk full"))):
        with pytest.raises(OSError):
            await _shut_down(monkeypatch, _stored)
    assert radio_manager.othex_closing is True
    seen = []
    monkeypatch.setattr(
        "app.radio_sync.ensure_default_channels",
        AsyncMock(side_effect=lambda: seen.append(radio_manager.othex_closing)),
    )
    await _shut_down(monkeypatch, _stored)
    assert seen == [False]


@pytest.mark.asyncio
async def test_the_app_stops_while_the_rest_of_a_busy_queue_is_read(connect, monkeypatch):
    """Messages come in as fast as they are read: the reading ends all the same."""
    _quick(monkeypatch, finish=0.1)
    monkeypatch.setattr("app.othex.queue_tap.REPLY_TIMEOUT", 0.5)
    radio, sent = SlowRadio({1: PRIVATE}, [], [None] * 3), []

    async def traffic():
        while True:
            if len(radio.queue) < 3:
                sent.append(f"Heron: {len(sent):03}")
                radio.queue.append((1, sent[-1]))
                radio.delays.append(0.1)
            await asyncio.sleep(0.01)

    await connect(radio)
    assert not _fetching(radio)
    busy = asyncio.create_task(traffic())
    try:
        await _until(lambda: len(sent) > 8)  # the background reader is at it
        began = time.monotonic()
        stored = await _shut_down(monkeypatch, _stored)
        assert time.monotonic() - began < 4
    finally:
        busy.cancel()
    left = [text for _, text in radio.queue]
    assert left and [text for _, text in stored] + left == sent  # each in one place


@pytest.mark.asyncio
@pytest.mark.parametrize("errors", [2, 3])
async def test_a_direct_message_outlives_a_locked_database_at_the_stop(
    connect, monkeypatch, errors
):
    _quick(monkeypatch, finish=5)
    monkeypatch.setattr(queue_tap, "REST", 0.0)  # past the time for three tries each
    monkeypatch.setattr(queue_tap, "STORE_RETRY", 0.01)
    radio = await connect(SlowRadio({}, [], [None] * 50))
    real, left = radio_sync._othex_store_queued, [errors]

    async def locked(mc, event):
        if left[0]:
            left[0] -= 1
            raise sqlite3.OperationalError("database is locked")
        return await real(mc, event)

    monkeypatch.setattr(radio_sync, "_othex_store_queued", locked)
    direct = {"pubkey_prefix": "ab" * 6, "text": "see you", "path_len": 0, "txt_type": 0}
    tap = queue_tap.queue_tap(radio.mc)
    tap.events.append(Event(EventType.CONTACT_MSG_RECV, {**direct, "sender_timestamp": 1302}))
    radio.mc.connection_manager._is_connected = False
    await radio_sync.othex_store_rest()
    assert [m.text for m in await MessageRepository.get_all(msg_type="PRIV")] == ["see you"]


@pytest.mark.asyncio
async def test_putting_a_message_aside_is_tried_again(monkeypatch):
    from app.othex.queue_tap import QueueTap, store_rest

    monkeypatch.setattr(queue_tap, "STORE_RETRY", 0.01)
    tap, tried = QueueTap(SlowRadio({}, []).mc), []
    tap.events.append("late")

    async def aside(event):
        tried.append(event)
        if len(tried) < 3:
            raise sqlite3.OperationalError("database is locked")
        return True

    await store_rest(tap, AsyncMock(side_effect=TimeoutError), aside)
    assert tried == ["late"] * 3


@pytest.mark.asyncio
async def test_storing_the_rest_takes_one_try_each_after_a_while(monkeypatch):
    from app.othex.queue_tap import QueueTap, store_rest

    monkeypatch.setattr("app.othex.queue_tap.REST", 0.2)
    monkeypatch.setattr("app.othex.queue_tap.STORE_RETRY", 0.01)
    tap, tried, aside = QueueTap(SlowRadio({}, []).mc), [], []
    tap.events.extend(["slow", "locked", "locked too"])

    async def store(event):
        tried.append(event)
        if event == "slow":
            await asyncio.sleep(0.3)
            return True
        raise OSError("database is locked")

    async def put_aside(event):
        aside.append(event)
        return True

    await store_rest(tap, store, put_aside)
    assert tried == ["slow", "locked", "locked too"]
    assert aside == ["locked", "locked too"]


@pytest.mark.asyncio
async def test_a_busy_database_costs_no_message_as_the_app_stops(connect, monkeypatch):
    from app.othex.queue_tap import queue_tap

    _quick(monkeypatch, finish=5)
    monkeypatch.setattr("app.othex.queue_tap.REST", 0.2)
    radio = SlowRadio({1: PRIVATE}, [(1, "Heron: one")], [None] * 50)
    await connect(radio)
    tap, real = queue_tap(radio.mc), radio_sync._othex_store_queued

    async def slow(mc, event):
        await asyncio.sleep(0.5)
        return await real(mc, event)

    monkeypatch.setattr(radio_sync, "_othex_store_queued", slow)
    direct = {"pubkey_prefix": "ab" * 6, "text": "see you", "path_len": 0, "txt_type": 0}
    unread = {"channel_idx": 7, "text": "Heron: where", "sender_timestamp": 1301}
    known = {"channel_idx": 1, "text": "Heron: late", "sender_timestamp": 1303}
    tap.slots[7] = ""
    for kind, payload in (
        (EventType.CHANNEL_MSG_RECV, unread),
        (EventType.CONTACT_MSG_RECV, {**direct, "sender_timestamp": 1302}),
        (EventType.CHANNEL_MSG_RECV, known),
    ):
        tap.events.append(Event(kind, payload))
    radio.unreadable.add(7)
    radio.mc.connection_manager._is_connected = False
    await radio_sync.othex_store_rest()
    assert [m.text for m in await MessageRepository.get_all(msg_type="PRIV")] == ["see you"]
    assert await _stored() == [(PRIVATE, "Heron: late")]
    assert await _kept_aside() == [(7, "Heron: where")]
    assert queue_tap(radio.mc) is None


@pytest.mark.asyncio
async def test_a_message_is_kept_aside_once(connect):
    from app.othex.channel_slots import keep_aside

    radio = await connect(SlowRadio({0: PUBLIC}, []))
    for sent_at in (1300, 1300, None, None, 1301):
        await keep_aside(radio.mc, 3, "Heron: one", sent_at)
    assert len(await _kept_aside()) == 3


@pytest.mark.asyncio
async def test_a_message_still_being_stored_outlives_the_disconnect(monkeypatch):
    from app.othex import teardown

    monkeypatch.setattr(teardown, "SETTLE", 0.1)
    monkeypatch.setattr(teardown, "DISCONNECT", 0.1)
    radio, stored = SlowRadio({}, []), []

    async def store(event):
        await asyncio.sleep(0.6)  # the database is busy
        stored.append(event.payload["text"])

    await radio.mc.dispatcher.start()
    radio.mc.subscribe(EventType.CONTACT_MSG_RECV, store)
    await radio.mc.dispatcher.dispatch(Event(EventType.CONTACT_MSG_RECV, {"text": "see you"}))
    await asyncio.wait_for(teardown.disconnect(radio.mc), 3)
    assert stored == ["see you"]


def _crew_message(text: str = "Heron: for the crew only") -> Event:
    payload = {"channel_idx": 5, "text": text, "sender_timestamp": 1300}
    return Event(EventType.CHANNEL_MSG_RECV, payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("told", [False, True])
@pytest.mark.parametrize("saved", ["never", "sure", "in doubt"])
@pytest.mark.parametrize("listen", [False, True])
async def test_a_message_whose_slot_is_empty_after_the_reconnect(connect, saved, told, listen):
    """The radio denied the slot, handed the message over and left. When it is back, the slot
    is empty: the message is never lost, and in no channel nobody can be sure of."""
    from app.othex import channel_slots
    from app.othex.queue_tap import ABSENT, open_tap

    gone = SlowRadio({}, [])
    if saved != "never":
        await channel_slots.save(gone.mc, {5: PUBLIC})
    if saved == "in doubt":
        await channel_slots.note_extra(gone.mc)  # connected as an extra radio in between
    if told:
        await _raw_told(PRIVATE, "Heron: for the crew only")
    tap = open_tap(gone.mc, {5: ABSENT})
    try:
        tap.events.append(_crew_message())
        await connect(SlowRadio({0: PRIVATE}, []), listen=listen)
        store = radio_sync._othex_store_queued
        await asyncio.wait_for(
            tap.store_received(lambda event: store(gone.mc, event), hold=True), 5
        )
        assert not tap.events and not tap.stuck
        assert not channel_slots.wanted(gone.mc)
    finally:
        tap.close()
    if saved == "sure" and not listen:  # cleared by this server, and by nobody else since
        expected = PUBLIC
        assert (expected, "Heron: for the crew only") in await _stored()
    elif told:
        assert await _stored() == [(PRIVATE, "Heron: for the crew only")]
    else:
        assert await _stored() == []
        assert await _kept_aside() == [(5, "Heron: for the crew only")]


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", [False, True])
async def test_a_message_given_up_on_for_a_denied_slot_is_kept_aside(test_db, monkeypatch, hold):
    from app.othex.queue_tap import open_tap

    monkeypatch.setattr(queue_tap, "STORE_RETRY", 0)
    radio = SlowRadio({}, [])
    tap = open_tap(radio.mc, {})
    store = AsyncMock(side_effect=LookupError("denied"))
    try:
        tap.events.append(_crew_message())
        rounds = queue_tap.HELD_ROUNDS if hold else 1
        for _ in range(rounds):
            assert tap.events
            result = await tap.store_received(store, hold=hold)
        assert result == (0, 1) and not tap.events
        assert await _kept_aside() == [(5, "Heron: for the crew only")]
    finally:
        tap.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [sqlite3.OperationalError("locked"), OSError("disk full")])
async def test_a_message_of_a_denied_slot_waits_for_the_database(test_db, monkeypatch, error):
    from app.othex import channel_slots
    from app.othex.queue_tap import open_tap

    monkeypatch.setattr(queue_tap, "STORE_RETRY", 0)
    real, full = channel_slots.keep_aside, [True]

    async def keep(*args):
        if full[0]:
            raise error
        await real(*args)

    monkeypatch.setattr(channel_slots, "keep_aside", keep)
    tap = open_tap(SlowRadio({}, []).mc, {})
    store = AsyncMock(side_effect=LookupError("denied"))
    try:
        tap.events.append(_crew_message())
        for _ in range(queue_tap.HELD_ROUNDS + 3):
            assert await tap.store_received(store, hold=True) == (0, 0)
            assert tap.stuck and tap.events
        full[0] = False
        assert await tap.store_received(store, hold=True) == (0, 1)
        assert not tap.stuck and not tap.events
        assert await _kept_aside() == [(5, "Heron: for the crew only")]
    finally:
        tap.close()


@pytest.mark.asyncio
async def test_the_same_text_elsewhere_does_not_tell_the_channel(test_db, monkeypatch):
    """Stored in one of the two channels, but not from its raw packet."""
    from app.othex import channel_slots
    from app.othex.queue_tap import open_tap

    radio = SlowRadio({}, [])
    monkeypatch.setattr(radio_manager, "_meshcore", radio.mc)
    await ChannelRepository.upsert(key=PUBLIC, name="Public")
    sent = {"text": "Heron: on my way", "sender_timestamp": 1300, "received_at": 1300}
    await MessageRepository.create(msg_type="CHAN", conversation_key=PUBLIC, **sent)
    await channel_slots.save(radio.mc, {5: PRIVATE})
    tap = open_tap(radio.mc)
    try:
        await radio_sync._othex_recall(radio.mc, tap)
        radio_sync._othex_note_slot(radio.mc, tap, 5, "channel", PUBLIC)
        assert await radio_sync._othex_store_queued(radio.mc, _crew_message("Heron: on my way"))
        assert await _kept_aside() == [(5, "Heron: on my way")]
    finally:
        tap.close()
