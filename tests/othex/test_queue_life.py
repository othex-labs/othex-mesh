"""Othex: the kept queue, the slots and the link over a radio's life: periodic syncs,
reconnects, a radio that says it has more slots than it does, cancelled setups, stops."""

# ruff: noqa: F401, F811  (the connect fixture is imported)
from __future__ import annotations

import asyncio
import gc
import time
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from meshcore import EventType
from meshcore.events import Event

from app import radio_sync
from app.othex import channel_slots
from app.othex.queue_tap import queue_tap
from app.radio import radio_manager
from app.repository import ChannelRepository
from tests.othex.test_queue_tap import (
    PRIVATE,
    PUBLIC,
    SlowRadio,
    _fetching,
    _kept_aside,
    _load,
    _quick,
    _stored,
    _until,
    connect,
)


async def _periodic():
    with patch("app.radio_sync.sync_and_offload_all", radio_sync.sync_and_offload_channels):
        async with radio_manager.radio_operation("periodic_sync", blocking=False) as mc:
            await radio_sync._othex_sync_all_again(mc)


@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
async def test_periodic_with_a_slot_that_does_not_answer(connect, monkeypatch, connection):
    _quick(monkeypatch, finish=0.1)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    radio = await connect(SlowRadio({}, []))
    assert _fetching(radio) and await _load(radio, PRIVATE) == 0
    radio.unreadable.add(3)
    await _periodic()
    tap = queue_tap(radio.mc)
    assert tap is not None and not _fetching(radio)
    assert tap.task is not None and not tap.task.done()
    # sends still get a slot, not 3 and not 0
    async with radio_manager.radio_operation("send"):
        slot = await _load(radio, PUBLIC)
    assert slot not in (0, 3), slot
    await asyncio.sleep(0.5)
    assert queue_tap(radio.mc) is not None and not _fetching(radio)
    radio.unreadable.clear()
    await _until(lambda: _fetching(radio))
    assert queue_tap(radio.mc) is None
    tasks = [t for t in asyncio.all_tasks() if t.get_coro().__name__ == "finish_later"]
    await asyncio.sleep(0.3)
    assert all(t.done() for t in tasks), tasks
    assert radio.slots == {}, radio.slots


@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
async def test_same_link_reconnect_while_slots_are_cleared(connect, monkeypatch, connection):
    _quick(monkeypatch, finish=0.1)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    radio = SlowRadio({}, [])
    await connect(radio)
    assert await _load(radio, PRIVATE) == 0

    def came_in_meanwhile():
        radio.queue.append((0, "Heron: just us"))
        radio.delays.extend([None] * 6)

    radio.on_clear = came_in_meanwhile
    await _periodic()
    assert queue_tap(radio.mc) is not None and radio.slots == {}
    # the app runs its setup again on the same library instance
    await connect(radio)
    async with radio_manager.radio_operation("send"):
        if queue_tap(radio.mc) is not None:
            assert await _load(radio, PUBLIC) != 0
    await _until(lambda: _fetching(radio), 20)
    assert (PRIVATE, "Heron: just us") in await _stored(), await _stored()
    assert all(k != PUBLIC for k, _ in await _stored())


async def test_periodic_twice_and_many_sends(connect, monkeypatch):
    _quick(monkeypatch, finish=0.1)
    monkeypatch.setattr(radio_manager, "_connection_info", "Serial: test")
    radio = await connect(SlowRadio({}, []))
    for _ in range(3):
        assert await _load(radio, PRIVATE) == 0
        assert await _load(radio, PUBLIC) == 1
        await asyncio.wait_for(_periodic(), 10)
        assert queue_tap(radio.mc) is None and _fetching(radio) and radio.slots == {}
        assert not radio_manager._operation_lock.locked()


class Watch(SlowRadio):
    """Records every slot write."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.writes: list[int] = []

    async def send(self, data):
        if data[0] == 0x20:
            self.writes.append(data[1])
        await super().send(data)


@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
@pytest.mark.parametrize("queued", [False, True])
async def test_overstated_slot_count(connect, monkeypatch, connection, queued):
    _quick(monkeypatch, finish=0.1)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    radio = Watch({0: PRIVATE}, [(0, "Heron: one")] if queued else [], [None] * 3 if queued else [])
    radio.slot_errors = dict.fromkeys(range(2, 8), 0.0)  # it has two slots, says eight
    await connect(radio)
    assert radio_manager.othex_denied_slots == set(range(2, 8)), radio_manager.othex_denied_slots
    if queued:
        assert queue_tap(radio.mc) is not None
    for i in range(10, 16):
        await ChannelRepository.upsert(key=f"{i:02X}" * 16, name=f"Channel {i}")
        async with radio_manager.radio_operation("send"):
            try:
                slot = await _load(radio, f"{i:02X}" * 16)
            except HTTPException as exc:
                assert exc.status_code == 503 and queued, exc.detail
                continue
        assert slot in (0, 1), slot
    await _until(lambda: _fetching(radio))
    assert set(radio.writes) <= {0, 1}, radio.writes
    if queued:
        assert await _stored() == [(PRIVATE, "Heron: one")]


@pytest.mark.parametrize("connection", ["Serial: test", "TCP: test"])
async def test_every_slot_denied(connect, monkeypatch, connection):
    _quick(monkeypatch, finish=0.1)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    radio = Watch({}, [])
    radio.slot_errors = dict.fromkeys(range(8), 0.0)
    await asyncio.wait_for(connect(radio), 20)
    assert _fetching(radio) and queue_tap(radio.mc) is None
    with pytest.raises(HTTPException) as err:
        async with radio_manager.radio_operation("send"):
            await _load(radio, PUBLIC)
    assert err.value.status_code == 503
    assert radio.writes == [] and not radio_manager._operation_lock.locked()


async def test_setup_cancelled_in_the_slot_reads(connect, monkeypatch, recwarn):
    _quick(monkeypatch, finish=0.1)
    radio = SlowRadio({0: PRIVATE}, [(0, "Heron: one")])
    radio.slot_delays = [0.01, 0.01, 5.0]
    task = asyncio.create_task(connect(radio))
    await asyncio.sleep(0.6)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gc.collect()
    await asyncio.sleep(0)
    assert not radio_manager._operation_lock.locked()
    radio_manager._setup_in_progress = False
    await _until(lambda: _fetching(radio), 20)
    assert await _stored() == [(PRIVATE, "Heron: one")]
    bad = [str(w.message) for w in recwarn.list if "generator" in str(w.message).lower()]
    assert not bad, bad


def _holds(radio):
    link = radio.mc.connection_manager
    return getattr(link, "othex_holds", 0), link.auto_reconnect


@pytest.mark.parametrize("after", [0.05, 0.3, 0.8, 1.5, 2.5])
async def test_cancelled_setup_releases(connect, monkeypatch, after):
    _quick(monkeypatch)
    radio = SlowRadio({0: PUBLIC, 1: PRIVATE}, [(1, "Heron: one")], [None] * 3)
    radio.unreadable.update({2, 3})
    radio.mc.connection_manager.auto_reconnect = True
    task = asyncio.create_task(connect(radio))
    await asyncio.sleep(after)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.sleep(0.05)
    holds, auto = _holds(radio)
    tap = queue_tap(radio.mc)
    assert holds == (1 if tap is not None else 0)
    assert auto is (tap is None)


async def test_balance_over_a_life(connect, monkeypatch):
    _quick(monkeypatch)
    radio = SlowRadio({0: PUBLIC}, [(0, "Rowan: hello")], [None] * 3)
    link = radio.mc.connection_manager
    link.auto_reconnect = True
    await connect(radio)
    await _until(lambda: _fetching(radio))
    assert _holds(radio) == (0, True)
    for i in range(3):
        radio.slots[0] = PRIVATE
        await radio_sync.sync_and_offload_channels(radio.mc)
        await radio_sync.othex_read_after_clear(radio_manager, radio.mc)
        await _until(lambda: queue_tap(radio.mc) is None)
        assert _holds(radio) == (0, True), i
    # a sync, then the queue not answering: tap open; the link really drops
    radio.slots[0] = PRIVATE
    radio.delays.extend([None] * 30)
    radio.queue.append((0, "Heron: late"))
    await radio_sync.sync_and_offload_channels(radio.mc)
    await radio_sync.othex_read_after_clear(radio_manager, radio.mc)
    assert queue_tap(radio.mc) is not None and _holds(radio)[1] is False
    await link.handle_disconnect("tcp_disconnect")
    await asyncio.sleep(1.5)
    assert not radio.mc.is_connected and link._reconnect_task is None
    assert not radio_manager.is_connected
    # what the monitor does: disconnect the stale one, connect anew
    await radio_manager._disable_meshcore_auto_reconnect(radio.mc)
    again = await connect(SlowRadio(radio.slots, list(radio.queue)))
    await _until(lambda: _fetching(again))
    await _until(lambda: queue_tap(radio.mc) is None)
    assert _holds(radio) == (0, False)
    assert _holds(again)[0] == 0
    assert (PRIVATE, "Heron: late") in await _stored()


async def test_drop_in_setup_then_release(connect, monkeypatch):
    """The hold is released after the link dropped: nothing brings the same instance back."""
    _quick(monkeypatch)
    radio = SlowRadio({i: PUBLIC if not i else PRIVATE for i in range(2)}, [(1, "Heron: x")])
    link, real = radio.mc.connection_manager, radio.send
    link.auto_reconnect = True

    async def send(data):
        if data[0] == 0x1F and data[1] == 1:
            await link.handle_disconnect("tcp_disconnect")
        if link.is_connected:
            await real(data)

    radio.send = send
    await connect(radio)
    await asyncio.sleep(1.5)
    assert not radio.mc.is_connected and link._reconnect_task is None
    assert len(radio.queue) == 1 and await _stored() == []


async def _sync_with_news(radio, idx, text):
    def came_in():
        radio.queue.append((idx, text))

    radio.on_clear = came_in
    await radio_sync.sync_and_offload_channels(radio.mc)
    await radio_sync.othex_read_after_clear(radio_manager, radio.mc)
    await _until(lambda: queue_tap(radio.mc) is None)


@pytest.mark.parametrize("connection", ["TCP: 127.0.0.1:5000", "Serial: /dev/ttyACM0"])
async def test_normal_use_sets_nothing_aside(connect, monkeypatch, connection):
    _quick(monkeypatch)
    monkeypatch.setattr(radio_manager, "_connection_info", connection)
    radio = SlowRadio({0: PUBLIC, 1: PRIVATE}, [(0, "Rowan: q0"), (1, "Heron: q1")])
    radio.on_clear = lambda: radio.queue.append((1, "Heron: during clear"))
    await connect(radio)
    await _until(lambda: _fetching(radio))
    assert await channel_slots.load(radio.mc) == {}
    want = [(PUBLIC, "Rowan: q0"), (PRIVATE, "Heron: q1"), (PRIVATE, "Heron: during clear")]
    # sends load channels in slots that held others at connect; syncs clear them again
    for i in range(3):
        key = PRIVATE if i % 2 == 0 else PUBLIC
        idx = await _load(radio, key)
        text = f"Heron: round {i}"
        await _sync_with_news(radio, idx, text)
        want.append((key, text))
        assert await channel_slots.load(radio.mc) == {}
    assert sorted(await _stored()) == sorted(want)
    assert not await _has() or await _kept_aside() == []
    # and across a reconnect with the queue unread, the slot loaded by nobody
    radio.slots[0] = PRIVATE

    def late():
        radio.queue.append((0, "Heron: last"))
        radio.delays.extend([None] * 30)

    radio.on_clear = late
    await radio_sync.sync_and_offload_channels(radio.mc)
    await radio_sync.othex_read_after_clear(radio_manager, radio.mc)
    assert radio.queue
    radio.mc.connection_manager._is_connected = False
    again = await connect(SlowRadio(radio.slots, list(radio.queue)))
    await _until(lambda: _fetching(again))
    idx = await _load(again, PUBLIC)
    await _sync_with_news(again, idx, "Rowan: after")
    stored = await _stored()
    assert (PRIVATE, "Heron: last") in stored and (PUBLIC, "Rowan: after") in stored
    assert not await _has() or await _kept_aside() == []


async def _has() -> bool:
    async with channel_slots._db().readonly() as conn:
        async with conn.execute("SELECT 1 FROM sqlite_master WHERE name='othex_unplaced'") as cur:
            return await cur.fetchone() is not None


async def test_silent_radio_is_let_go_in_bounded_time(connect, monkeypatch):
    _quick(monkeypatch, finish=5)
    radio = SlowRadio({1: PRIVATE}, [(1, "Heron: one")], [None] * 50)
    closed = radio.disconnect = AsyncMock()
    await connect(radio)
    tap = queue_tap(radio.mc)
    assert tap is not None
    started = time.monotonic()
    await asyncio.wait_for(radio_manager.disconnect(), 8)
    took = time.monotonic() - started
    assert took < 3.5 and closed.await_count >= 1
    assert radio_manager._meshcore is None and not radio_manager._operation_lock.locked()
    assert not radio.mc.is_connected


async def test_fetching_radio_idle_adds_no_wait(connect, monkeypatch):
    _quick(monkeypatch)
    radio = SlowRadio({0: PUBLIC}, [(0, "Rowan: hello")])
    await connect(radio)
    await _until(lambda: _fetching(radio))
    started = time.monotonic()
    await asyncio.wait_for(radio_manager.disconnect(), 8)
    assert time.monotonic() - started < 0.5


def _chan(idx, text, ts):
    return Event(
        EventType.CHANNEL_MSG_RECV, {"channel_idx": idx, "text": text, "sender_timestamp": ts}
    )


async def _gone_with_tap(connect, monkeypatch):
    _quick(monkeypatch, finish=5)
    radio = SlowRadio({1: PRIVATE}, [(1, "Heron: one")], [None] * 50)
    radio.disconnect = AsyncMock()
    await connect(radio)
    tap = queue_tap(radio.mc)
    assert tap is not None and tap.task is not None
    await asyncio.wait_for(radio_manager.disconnect(), 8)
    return radio, tap


async def test_store_rest_cancelled_then_again(connect, monkeypatch):
    radio, tap = await _gone_with_tap(connect, monkeypatch)
    real = radio_sync._othex_store_queued

    async def slow(mc, event):
        await asyncio.sleep(0.5)
        return await real(mc, event)

    monkeypatch.setattr(radio_sync, "_othex_store_queued", slow)
    tap.events.append(_chan(1, "Heron: late", 1420))
    tap.events.append(_chan(9, "Heron: nowhere", 1421))
    first = asyncio.create_task(radio_sync.othex_store_rest())
    await asyncio.sleep(0.7)
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    await asyncio.wait_for(radio_sync.othex_store_rest(), 30)
    assert await _stored() == [(PRIVATE, "Heron: late")]
    assert await _kept_aside() == [(9, "Heron: nowhere")]
