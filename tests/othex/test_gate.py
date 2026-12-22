"""What a radio sends while the app notes which one it is must not get lost."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from meshcore import EventType, MeshCore
from meshcore.events import Event

from app import event_handlers
from app.othex import radio_store, radios
from app.othex.gate import ListeningMeshCore, hand_over, held_until
from app.repository import ContactRepository, MessageRepository
from app.services import radio_lifecycle
from tests.othex.test_radios import profile  # noqa: F401

ADA = "ad" * 32
OLD, NEW = "ab" * 32, "ef" * 32


async def settle():
    for _ in range(20):
        await asyncio.sleep(0)


class Connection:
    """Enough of a transport for the library's own dispatcher."""

    def set_reader(self, _reader):
        pass

    def set_disconnect_callback(self, _cb):
        pass

    async def connect(self):
        return "test"

    async def disconnect(self):
        pass

    async def send(self, _data):
        pass


async def test_held_events_go_on_in_order():
    known, got = asyncio.Event(), []

    async def handler(event):
        got.append(event)

    held = held_until(known, handler)
    tasks = [asyncio.create_task(held(n)) for n in range(5)]
    await settle()
    assert got == []
    known.set()
    await asyncio.gather(*tasks, held(5))
    assert sorted(got) == list(range(6)) and [n for n in got if n < 5] == list(range(5))


@pytest.mark.parametrize("same", [False, True])
async def test_the_key_of_the_radio_before_is_forgotten(monkeypatch, same):
    """The new one may not give its key: nothing is read or signed with the old one."""
    from app import keystore

    mc = MeshCore(Connection())
    await mc.dispatcher.start()
    keystore.set_private_key(b"\x01" * 64)
    own = keystore.get_public_key().hex().upper()
    mc.self_info["public_key"] = own if same else "ab" * 32
    monkeypatch.setattr(radios.manager, "note_main_radio", AsyncMock())
    kept = []

    async def export_refused(_mc):
        kept.append(keystore.has_private_key())
        raise asyncio.CancelledError  # the rest of the start is not needed here

    monkeypatch.setattr("app.keystore.export_and_store_private_key", export_refused)
    rm = SimpleNamespace(
        meshcore=mc,
        _setup_lock=None,
        _setup_in_progress=False,
        _setup_complete=False,
        _acquire_operation_lock=AsyncMock(),
        _release_operation_lock=lambda _name: None,
    )
    try:
        with pytest.raises(asyncio.CancelledError):
            await radio_lifecycle.run_post_connect_setup(rm)
        assert kept == [same]
    finally:
        keystore.clear_keys()
        for sub in event_handlers._active_subscriptions:
            sub.unsubscribe()
        event_handlers._active_subscriptions.clear()
        await asyncio.wait_for(mc.dispatcher.stop(), 2)


@pytest.mark.parametrize("fails", [False, True])
async def test_a_packet_during_the_main_radios_start_is_kept(monkeypatch, fails):
    """The library drops an event that nobody is subscribed to."""
    got, noted = [], []

    async def on_rx(event):
        got.append((event.payload["n"], list(noted)))

    monkeypatch.setattr(event_handlers, "on_rx_log_data", on_rx)
    mc = MeshCore(Connection())
    await mc.dispatcher.start()

    async def note(_mc):
        await mc.dispatcher.dispatch(Event(EventType.RX_LOG_DATA, {"n": 1}))
        await asyncio.sleep(0.05)
        assert got == []
        if fails:
            raise RuntimeError("no database")
        noted.append("noted")

    monkeypatch.setattr(radios.manager, "note_main_radio", note)

    async def stop_here(_mc):
        # A packet for us that comes in now cannot be read before the key is there.
        await mc.dispatcher.dispatch(Event(EventType.RX_LOG_DATA, {"n": 2}))
        await asyncio.sleep(0.05)
        assert got == []
        noted.append("key")
        raise asyncio.CancelledError

    monkeypatch.setattr("app.keystore.export_and_store_private_key", stop_here)
    rm = SimpleNamespace(
        meshcore=mc,
        _setup_lock=None,
        _setup_in_progress=False,
        _setup_complete=False,
        _acquire_operation_lock=AsyncMock(),
        _release_operation_lock=lambda _name: None,
    )
    try:
        with pytest.raises((asyncio.CancelledError, RuntimeError)):
            await radio_lifecycle.run_post_connect_setup(rm)
        await asyncio.sleep(0.05)
        assert got == ([(1, [])] if fails else [(n, ["noted", "key"]) for n in (1, 2)])
    finally:
        for sub in event_handlers._active_subscriptions:
            sub.unsubscribe()
        event_handlers._active_subscriptions.clear()
        await asyncio.wait_for(mc.dispatcher.stop(), 2)


@pytest.mark.parametrize("fails", [False, True])
async def test_a_packet_during_another_radios_start_is_kept(profile, monkeypatch, fails):  # noqa: F811
    fl = await profile.new_link(31)
    got, noted = [], []
    real = radio_store.set_identity

    async def on_rx(self, event):
        if event.payload.get("n"):
            got.append((event.payload["n"], list(noted)))

    async def set_identity(*args, **kw):
        link = next(iter(profile.links.values()))
        await link.mc.dispatcher.dispatch(Event(EventType.RX_LOG_DATA, {"n": 1}))
        await asyncio.sleep(0.05)
        assert got == []
        if fails and not noted:
            noted.append("failed")
            raise OSError("no database")
        await real(*args, **kw)
        noted.append("noted")

    monkeypatch.setattr(radios.SecondaryLink, "_on_rx_log", on_rx)
    monkeypatch.setattr(radio_store, "set_identity", set_identity)
    await profile.add("Travel", "tcp", "127.0.0.1", fl.port)
    async with asyncio.timeout(15):
        while not got:
            await asyncio.sleep(0.02)
    assert got[0] == (1, ["failed" if fails else "noted"])


async def test_the_second_of_the_change_belongs_to_the_new_radio(profile, test_db, monkeypatch):  # noqa: F811
    """Times are whole seconds: the old radio's last and the new one's first may be equal."""
    now = int(time.time())
    monkeypatch.setattr(radio_store, "time", SimpleNamespace(time=lambda: now + 0.5))
    first = await radio_store.ensure_primary("tcp", "192.0.2.1", 5000)
    await radio_store.set_identity(first, OLD, "Base", now)
    await ContactRepository.upsert({"public_key": ADA, "name": "Ada", "type": 1})

    async def heard(text):
        mid = await MessageRepository.create(
            msg_type="PRIV",
            text=text,
            conversation_key=ADA,
            sender_timestamp=now,
            received_at=now,
        )
        await radio_store.record_heard(mid, first, "received", "aa", 1, heard_at=now)
        return mid

    async def route():
        async with test_db.tx() as conn:
            await conn.execute(
                "UPDATE contacts SET direct_path = '', direct_path_len = 0, "
                "direct_path_updated_at = ? WHERE public_key = ?",
                (now, ADA),
            )

    mid = await heard("the old one")
    await route()
    await radio_store.set_identity(first, NEW, "Boat", now)
    assert await radio_store.contact_freshness(ADA, first) == {}
    assert await radio_store.radio_heard(mid, first)  # the history stays
    await route()
    assert await radio_store.contact_freshness(ADA, first) == {first: now}
    await radio_store.set_identity(first, OLD, "Base", now)
    assert await radio_store.contact_freshness(ADA, first) == {}
    await heard("the new one")
    assert await radio_store.contact_freshness(ADA, first) == {first: now}


async def test_an_unusable_key_is_not_noted(profile, monkeypatch):  # noqa: F811
    noted = AsyncMock()
    monkeypatch.setattr(radio_store, "set_identity", noted)
    for key in (None, "", "ab" * 31, "zz" * 32, 7):
        await profile.note_main_radio(SimpleNamespace(self_info={"public_key": key, "name": "x"}))
    noted.assert_not_awaited()
    await profile.note_main_radio(SimpleNamespace(self_info={"public_key": NEW, "name": "x"}))
    noted.assert_awaited_once()


@pytest.mark.parametrize("complete", [True, False])
async def test_a_failed_start_is_not_ready(profile, monkeypatch, complete):  # noqa: F811
    """Every page and the pick go by the same rule as /api/health."""
    from app.services import radio_runtime as rr

    rt = SimpleNamespace(
        is_connected=True,
        is_setup_in_progress=False,
        is_setup_complete=complete,
        meshcore=SimpleNamespace(self_info={}),
    )
    monkeypatch.setattr(rr, "radio_runtime", rt)
    assert profile.primary_online() is complete
    facts = profile._primary_facts()
    assert facts["ready"] is complete
    assert (facts["sync"] is None) is complete


async def test_the_battery_is_read_again_when_the_radio_is_free(profile, monkeypatch):  # noqa: F811
    fl = await profile.new_link(32)
    row = await profile.add("Travel", "tcp", "127.0.0.1", fl.port)
    link = profile.links[row["id"]]
    async with asyncio.timeout(15):
        while not link.ready:
            await asyncio.sleep(0.02)
    sent = []
    monkeypatch.setattr(radios, "_broadcast", sent.append)
    level = SimpleNamespace(type=EventType.BATTERY, payload={"level": 3456})
    asked = AsyncMock(return_value=level)
    monkeypatch.setattr(link.mc.commands, "get_bat", asked)
    await asyncio.sleep(0.3)
    asked.assert_not_awaited()  # not on every look at the link
    async with link.op_lock:
        link._battery_asked -= radios.BATTERY_READ_EVERY
        await asyncio.sleep(0.3)
        asked.assert_not_awaited()  # someone else is using the radio
    async with asyncio.timeout(3):
        while not sent:
            await asyncio.sleep(0.02)
    assert link.battery_mv == 3456 and sent[-1]["battery_mv"] == 3456
    await asyncio.sleep(0.3)
    asked.assert_awaited_once()


async def test_a_packet_right_behind_the_radios_answer_is_kept(monkeypatch):
    """It is there before connect() returns, so before anybody can subscribe."""
    mc, got = ListeningMeshCore(Connection()), []

    async def appstart():
        for n in range(3):
            await mc.dispatcher.dispatch(Event(EventType.RX_LOG_DATA, {"n": n}))
        await mc.dispatcher.dispatch(Event(EventType.ACK, {"code": "aa"}, {"code": "aa"}))
        await settle()
        return Event(EventType.SELF_INFO, {})

    monkeypatch.setattr(mc.commands, "send_appstart", appstart)

    async def on_rx(event):
        got.append(event.payload["n"])

    async def on_ack(event):
        got.append(event.payload["code"])

    async def never(_event):
        raise AssertionError("another code")

    await mc.connect()
    try:
        mc.subscribe(EventType.RX_LOG_DATA, on_rx)
        mc.subscribe(EventType.ACK, on_ack, {"code": "aa"})
        mc.subscribe(EventType.ACK, never, {"code": "bb"})
        await mc.dispatcher.dispatch(Event(EventType.RX_LOG_DATA, {"n": 3}))
        await settle()
        assert got == [3]  # this one from the library
        hand_over(mc)
        await settle()
        assert got == [3, 0, 1, 2, "aa"]  # and only the others here
        hand_over(mc)
        await mc.dispatcher.dispatch(Event(EventType.RX_LOG_DATA, {"n": 4}))
        await settle()
        assert got == [3, 0, 1, 2, "aa", 4]
    finally:
        await asyncio.wait_for(mc.disconnect(), 2)


async def test_the_main_radios_start_hands_over(monkeypatch):
    got = []

    async def on_rx(event):
        got.append(event.payload["n"])

    monkeypatch.setattr(event_handlers, "on_rx_log_data", on_rx)
    mc = ListeningMeshCore(Connection())

    async def appstart():
        await mc.dispatcher.dispatch(Event(EventType.RX_LOG_DATA, {"n": 1}))
        await settle()
        return Event(EventType.SELF_INFO, {})

    monkeypatch.setattr(mc.commands, "send_appstart", appstart)
    await mc.connect()
    monkeypatch.setattr(radios.manager, "note_main_radio", AsyncMock())

    async def stop_here(_mc):
        raise asyncio.CancelledError

    monkeypatch.setattr("app.keystore.export_and_store_private_key", stop_here)
    rm = SimpleNamespace(
        meshcore=mc,
        _setup_lock=None,
        _setup_in_progress=False,
        _setup_complete=False,
        _acquire_operation_lock=AsyncMock(),
        _release_operation_lock=lambda _name: None,
    )
    try:
        with pytest.raises(asyncio.CancelledError):
            await radio_lifecycle.run_post_connect_setup(rm)
        await settle()
        assert got == [1]
    finally:
        for sub in event_handlers._active_subscriptions:
            sub.unsubscribe()
        event_handlers._active_subscriptions.clear()
        await asyncio.wait_for(mc.disconnect(), 2)


async def test_another_radios_start_hands_over(profile, monkeypatch):  # noqa: F811
    fl = await profile.new_link(33)
    got = []
    real = ListeningMeshCore.connect

    async def connect(self):
        res = await real(self)
        await self.dispatcher.dispatch(Event(EventType.RX_LOG_DATA, {"n": 1}))
        await self.dispatcher.queue.join()
        return res

    async def on_rx(_self, event):
        if event.payload.get("n"):
            got.append(event.payload["n"])

    monkeypatch.setattr(ListeningMeshCore, "connect", connect)
    monkeypatch.setattr(radios.SecondaryLink, "_on_rx_log", on_rx)
    await profile.add("Travel", "tcp", "127.0.0.1", fl.port)
    async with asyncio.timeout(10):
        while not got:
            await asyncio.sleep(0.02)
    assert got == [1]


async def test_the_app_connects_with_the_listening_class():
    from app import radio

    assert radio.MeshCore is ListeningMeshCore


async def test_a_look_at_the_radios_writes_nothing_new(profile, test_db, monkeypatch):  # noqa: F811
    now = int(time.time())
    rid = await radio_store.ensure_primary("tcp", "192.0.2.1", 5000)
    await radio_store.set_identity(rid, OLD, "Base", now)
    writes = []
    real = test_db.tx

    def tx():
        writes.append(1)
        return real()

    monkeypatch.setattr(test_db, "tx", tx)
    await radio_store.set_identity(rid, OLD.upper(), "Base", now + 29)
    await radio_store.set_identity(rid, OLD, None, now + 29)
    assert writes == []
    await radio_store.set_identity(rid, OLD, "Base", now + 30)
    await radio_store.set_identity(rid, OLD, "Boat", now + 30)
    await radio_store.set_identity(rid, NEW, "Boat", now + 30)
    assert len(writes) == 3
    await radio_store.ensure_profile_name("Fern")
    writes.clear()
    await radio_store.ensure_profile_name("Other")
    assert writes == []
