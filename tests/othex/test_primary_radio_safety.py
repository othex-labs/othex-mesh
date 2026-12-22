"""Primary radio safety in read-only / protected mode.

The server never changes the radio's contacts, channels or flood scope on its
own, and never reads (and so removes) a queued message it cannot store.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from meshcore import MeshCore
from meshcore.events import Event, EventType

import app.radio_sync as radio_sync
from app.config import settings
from app.othex import hooks, readonly
from app.othex.queue_tap import reads_by_itself
from app.radio import RadioManager
from app.services import message_send
from app.services.radio_lifecycle import run_post_connect_setup
from app.services.radio_runtime import RadioRuntime

KEY_A = "AA" * 16
KEY_B = "BB" * 16
GET_MSG = 0x0A
SET_CHANNEL = 0x20
SET_FLOOD_SCOPE = 0x36


@pytest.fixture
def protected(monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    monkeypatch.setattr(settings, "othex_protect_radio", True, raising=False)
    monkeypatch.setattr(settings, "skip_post_connect_sync", False, raising=False)
    yield


@pytest.fixture
def writable(monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    monkeypatch.setattr(settings, "othex_protect_radio", False, raising=False)
    monkeypatch.setattr(settings, "skip_post_connect_sync", False, raising=False)
    yield


@pytest.fixture(autouse=True)
def _quiet_broadcasts():
    with patch("app.websocket.broadcast_error") as err:
        yield err


@pytest.fixture
def global_queue(monkeypatch):
    """The module-level radio manager the drain uses, with a clean queue hold."""
    monkeypatch.setattr(radio_sync.radio_manager, "othex_queue_halted", None)
    yield radio_sync.radio_manager
    radio_sync.radio_manager.othex_queue_halted = None


class FakeTransport:
    """Records every frame the real meshcore library would put on the wire."""

    def __init__(self):
        self.frames: list[bytes] = []

    async def connect(self):
        return "fake"

    async def disconnect(self):
        return None

    async def send(self, data):
        self.frames.append(bytes(data))

    def set_reader(self, reader):
        self.reader = reader

    def set_disconnect_callback(self, callback):
        self.on_disconnect = callback

    def codes(self) -> list[int]:
        return [f[0] for f in self.frames if f]


def _real_mc():
    cx = FakeTransport()
    return MeshCore(cx, default_timeout=0.05), cx


def _channel_event(idx: int, key: str, name: str = "#test") -> Event:
    return Event(
        EventType.CHANNEL_INFO,
        {"channel_idx": idx, "channel_name": name, "channel_secret": bytes.fromhex(key)},
    )


# --- Protected post-connect is listen-only -------------------------


def _lifecycle_rm():
    mc = MagicMock()
    mc.commands.send_device_query = AsyncMock(return_value=MagicMock(payload={"max_channels": 8}))
    mc.commands.get_time = AsyncMock(return_value=MagicMock(payload={}))
    mc._reader = MagicMock()
    mc._reader.handle_rx = AsyncMock()
    mc.start_auto_message_fetching = AsyncMock()
    rm = MagicMock()
    rm.meshcore = mc
    rm._setup_lock = None
    rm._setup_in_progress = False
    rm._setup_complete = False
    rm.device_info_loaded = False
    rm.max_contacts = None
    rm.device_model = None
    rm.firmware_build = None
    rm.firmware_version = None
    rm.max_channels = 40
    rm.path_hash_mode = 0
    rm.path_hash_mode_supported = False
    rm._acquire_operation_lock = AsyncMock()
    rm._release_operation_lock = MagicMock()
    return rm


async def _setup(rm, sync_result):
    with (
        patch("app.event_handlers.register_event_handlers"),
        patch("app.keystore.export_and_store_private_key", new=AsyncMock()),
        patch(
            "app.repository.AppSettingsRepository.get",
            new=AsyncMock(return_value=MagicMock(flood_scope="#Denver")),
        ),
        patch("app.othex.readonly.read_only_sync", new=AsyncMock(return_value=sync_result)),
        patch("app.radio_sync.sync_radio_time", new=AsyncMock()) as sync_time,
        patch("app.services.flood_scope.set_radio_flood_scope", new=AsyncMock()) as scope,
        patch("app.radio_sync.sync_and_offload_all", new=AsyncMock()) as offload,
        patch("app.radio_sync.send_advertisement", new=AsyncMock()) as advert,
        patch("app.radio_sync.drain_pending_messages", new=AsyncMock(return_value=0)) as drain,
        patch("app.radio_sync.start_periodic_sync") as periodic_sync,
        patch("app.radio_sync.start_periodic_advert") as periodic_advert,
        patch("app.radio_sync.start_message_polling"),
        patch("app.radio_sync.start_telemetry_collect") as telemetry,
    ):
        await run_post_connect_setup(rm)
    for writer in (sync_time, scope, offload, advert):
        writer.assert_not_awaited()
    for starter in (periodic_sync, periodic_advert, telemetry):
        starter.assert_not_called()
    return drain


async def test_protected_setup_never_writes_and_drains(protected):
    rm = _lifecycle_rm()
    drain = await _setup(rm, {"contacts": 3, "channels": 2, "failed_slots": []})
    drain.assert_awaited_once()
    rm.meshcore.start_auto_message_fetching.assert_awaited_once()
    assert rm.othex_queue_halted is None


async def test_unread_slot_holds_the_queue(protected):
    """A slot not read means no drain and no auto-fetch until reconnect."""
    rm = _lifecycle_rm()
    drain = await _setup(rm, {"contacts": 3, "channels": 2, "failed_slots": [3, 5]})
    drain.assert_not_awaited()
    rm.meshcore.start_auto_message_fetching.assert_not_awaited()
    assert "3, 5" in rm.othex_queue_halted


# --- Skip mode never starts the library's queue reader ---------------


async def test_real_library_auto_fetch_reads_the_queue():
    """Sanity: meshcore's auto-fetch sends get_msg (which removes a message) at once."""
    mc, cx = _real_mc()
    await mc.start_auto_message_fetching()
    await mc.stop_auto_message_fetching()
    assert GET_MSG in cx.codes()


async def test_skip_sync_never_starts_auto_fetch(monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
    monkeypatch.setattr(settings, "skip_post_connect_sync", True, raising=False)
    rm = _lifecycle_rm()
    mc, cx = _real_mc()
    rm.meshcore = mc
    with (
        patch("app.event_handlers.register_event_handlers"),
        patch("app.keystore.export_and_store_private_key", new=AsyncMock()),
        patch(
            "app.repository.AppSettingsRepository.get",
            new=AsyncMock(return_value=MagicMock(flood_scope=None)),
        ),
        patch("app.radio_sync.start_message_polling"),
    ):
        await run_post_connect_setup(rm)
    assert GET_MSG not in cx.codes()


async def test_radio_operation_does_not_restart_held_auto_fetch(monkeypatch):
    rm = RadioManager()
    mc, cx = _real_mc()
    rm._meshcore = mc
    monkeypatch.setattr(settings, "skip_post_connect_sync", True, raising=False)
    async with rm.radio_operation("skip_mode", suspend_auto_fetch=True):
        pass
    assert GET_MSG not in cx.codes()

    monkeypatch.setattr(settings, "skip_post_connect_sync", False, raising=False)
    rm.othex_queue_halted = "A queued message could not be stored"
    async with rm.radio_operation("held", suspend_auto_fetch=True):
        pass
    assert GET_MSG not in cx.codes()

    rm.othex_queue_halted = None
    rm._setup_complete = False  # its start-up starts the reader itself, after the queue
    async with rm.radio_operation("starting", suspend_auto_fetch=True):
        pass
    with pytest.raises(HTTPException):  # refused by the app, and nothing read either
        async with RadioRuntime(rm).radio_operation("early", suspend_auto_fetch=True):
            pass
    async with RadioRuntime(rm).radio_operation(
        "support_snapshot", also_starting=True, suspend_auto_fetch=True
    ):
        pass
    assert GET_MSG not in cx.codes()

    # A start-up that stopped half way has the reader on: a refused request leaves it on
    await mc.start_auto_message_fetching()
    with pytest.raises(HTTPException):
        async with RadioRuntime(rm).radio_operation("early", suspend_auto_fetch=True):
            pass
    assert reads_by_itself(mc)
    await mc.stop_auto_message_fetching()
    cx.frames.clear()

    rm._setup_complete = True  # core behaviour otherwise
    async with rm.radio_operation("normal", suspend_auto_fetch=True):
        pass
    assert GET_MSG in cx.codes()
    await mc.stop_auto_message_fetching()


# --- Stop the drain at the first message not stored ------------


def _dm(n: int) -> Event:
    return Event(EventType.CONTACT_MSG_RECV, {"text": f"m{n}", "pubkey_prefix": "ab" * 6})


def _queue_mc(count: int):
    mc = MagicMock()
    events = [_dm(i) for i in range(count)] + [Event(EventType.NO_MORE_MSGS, {})]
    mc.commands.get_msg = AsyncMock(side_effect=events)
    return mc


async def test_drain_stops_at_first_unstored_message(protected, global_queue, monkeypatch):
    monkeypatch.setattr(radio_sync.asyncio, "sleep", AsyncMock())
    mc = _queue_mc(3)
    store = AsyncMock(side_effect=[True, False, True])
    with patch.object(radio_sync, "_store_pending_direct_message", store):
        assert await radio_sync.drain_pending_messages(mc) == 2
    assert mc.commands.get_msg.await_count == 2  # the third message stays on the radio
    assert global_queue.othex_queue_halted
    # Held: later drains and polls read nothing.
    assert await radio_sync.drain_pending_messages(mc) == 0
    assert await radio_sync.poll_for_messages(mc) == 0
    assert mc.commands.get_msg.await_count == 2


async def test_store_exception_counts_as_not_stored(protected, global_queue, monkeypatch):
    monkeypatch.setattr(radio_sync.asyncio, "sleep", AsyncMock())
    mc = _queue_mc(2)
    with patch.object(radio_sync, "on_contact_message", AsyncMock(side_effect=RuntimeError)):
        assert await radio_sync.poll_for_messages(mc) == 1
    assert mc.commands.get_msg.await_count == 1
    assert global_queue.othex_queue_halted


async def test_unresolved_channel_slot_is_not_stored(protected, global_queue):
    with patch.object(
        radio_sync, "_resolve_channel_for_pending_message", AsyncMock(return_value=(None, None))
    ):
        stored = await radio_sync._store_pending_channel_message(
            MagicMock(), {"channel_idx": 4, "text": "hi"}
        )
    assert stored is False


async def test_writable_drain_keeps_core_behaviour(writable, global_queue, monkeypatch):
    monkeypatch.setattr(radio_sync.asyncio, "sleep", AsyncMock())
    mc = _queue_mc(3)
    store = AsyncMock(side_effect=[True, False, True])
    with patch.object(radio_sync, "_store_pending_direct_message", store):
        assert await radio_sync.drain_pending_messages(mc) == 3
    assert global_queue.othex_queue_halted is None


# --- channel slot reads: absent vs failed, retry, never a write ---------------


def _slot_rm(max_channels: int):
    rm = MagicMock()
    rm.max_channels = max_channels
    return rm


async def test_slot_read_classifies_and_retries(protected, monkeypatch):
    monkeypatch.setattr(radio_sync.radio_manager, "max_channels", 40, raising=False)
    calls: dict[int, int] = {}

    async def get_channel(idx):
        calls[idx] = calls.get(idx, 0) + 1
        if idx == 0:
            return _channel_event(0, KEY_A)
        if idx == 1:
            empty = {"channel_idx": 1, "channel_name": "", "channel_secret": bytes(16)}
            return Event(EventType.CHANNEL_INFO, empty)
        if idx == 2:
            return Event(EventType.ERROR, {"error_code": 2})  # no such slot
        if idx == 3:  # dropped once, then answers
            if calls[idx] == 1:
                return Event(EventType.ERROR, {"reason": "no_event_received"})
            return _channel_event(3, KEY_B)
        if idx == 4:  # always answers for another slot
            return _channel_event(9, KEY_B)
        raise TimeoutError  # idx 5

    mc = MagicMock()
    mc.commands.get_channel = get_channel
    mc.commands.set_channel = AsyncMock()
    rm = _slot_rm(6)
    upsert = AsyncMock(
        side_effect=lambda payload, on_radio: payload["channel_secret"].hex().upper()
    )
    with patch("app.radio_sync.upsert_channel_from_radio_slot", upsert):
        result = await readonly.read_channel_slots(mc, rm)
    assert result == {"channels": 2, "failed": [4, 5]}
    assert calls == {0: 1, 1: 1, 2: 3, 3: 2, 4: 6, 5: 2}  # a denial is asked again
    rm.reset_channel_send_cache.assert_called_once()
    rm.clear_pending_message_channel_slots.assert_called_once()
    rm.note_channel_slot_loaded.assert_any_call(KEY_A, 0)
    assert rm.channel_slots_read is (not result["failed"])
    rm.note_channel_slot_loaded.assert_any_call(KEY_B, 3)
    mc.commands.set_channel.assert_not_called()


@pytest.mark.parametrize("name", ["#x", ""])
@pytest.mark.parametrize("secret", [b"\x01" * 8, bytes(8), b""])
async def test_short_secret_is_a_failed_read(name, secret):
    """A frame cut short says neither what the slot holds nor that it is empty."""
    mc = MagicMock()
    mc.commands.get_channel = AsyncMock(
        return_value=Event(
            EventType.CHANNEL_INFO,
            {"channel_idx": 0, "channel_name": name, "channel_secret": secret},
        )
    )
    assert await readonly._read_slot(mc, 0) == ("failed", {})


# --- The audit re-reads slots, never writes one ---------------------------


async def test_audit_rereads_changed_slots(protected):
    from app.radio import radio_manager as rm

    mc = MagicMock()
    mc.commands.get_channel = AsyncMock(return_value=_channel_event(0, KEY_B))
    mc.commands.set_channel = AsyncMock()
    reread = AsyncMock(return_value={"channels": 1, "failed": []})
    with (
        patch.object(rm, "get_channel_send_cache_snapshot", lambda: [(KEY_A, 0)]),
        patch.object(rm, "reset_channel_send_cache") as reset,
        patch.object(readonly, "read_channel_slots", reread),
        patch.object(radio_sync, "broadcast_error") as err,
        patch("app.radio_sync.ChannelRepository.get_by_key", AsyncMock(return_value=None)),
    ):
        assert await radio_sync.audit_channel_send_cache(mc) is False
    reread.assert_awaited_once()
    reset.assert_not_called()
    err.assert_not_called()
    mc.commands.set_channel.assert_not_called()


async def test_audit_reads_slots_when_cache_is_empty(protected):
    from app.radio import radio_manager as rm

    reread = AsyncMock(return_value={"channels": 1, "failed": []})
    with (
        patch.object(rm, "get_channel_send_cache_snapshot", lambda: []),
        patch.object(readonly, "read_channel_slots", reread),
    ):
        assert await radio_sync.audit_channel_send_cache(MagicMock()) is True
    reread.assert_awaited_once()


# --- Protected channel sends keep the radio's scope and slots --------


def _channel(override=None):
    ch = MagicMock()
    ch.name = "#test"
    ch.flood_scope_override = override
    ch.path_hash_mode_override = None
    return ch


def _send_mc(slot_key: str | None):
    """A radio whose slot 0 holds slot_key (None: an empty slot)."""
    mc = MagicMock()

    async def get_channel(idx):
        if idx == 0 and slot_key:
            return _channel_event(0, slot_key)
        return Event(EventType.ERROR, {"error_code": 2})

    mc.commands.get_channel = get_channel
    mc.commands.set_channel = AsyncMock()
    mc.commands.set_flood_scope = AsyncMock()
    mc.commands.send_chan_msg = AsyncMock(
        return_value=Event(EventType.MSG_SENT, {"expected_ack": b"\x01\x02\x03\x04"})
    )
    return mc


def _send_rm():
    rm = RadioManager()
    rm.max_channels = 1
    return rm


async def _send(mc, rm, channel, key=KEY_A, *, real_scope=False, **kw):
    repo = MagicMock()
    repo.get = AsyncMock(return_value=MagicMock(flood_scope="#Denver"))
    with (
        patch("app.radio_sync.radio_manager", rm),
        patch(
            "app.radio_sync.upsert_channel_from_radio_slot",
            AsyncMock(side_effect=lambda p, on_radio: p["channel_secret"].hex().upper()),
        ),
        patch(
            "app.services.message_send.set_radio_flood_scope",
            message_send.set_radio_flood_scope if real_scope else AsyncMock(),
        ) as scope,
    ):
        try:
            return await message_send.send_channel_message_with_effective_scope(
                mc=mc,
                channel=channel,
                channel_key=key,
                key_bytes=bytes.fromhex(key),
                text="hi",
                timestamp_bytes=b"\0\0\0\0",
                action_label="send",
                radio_manager=rm,
                temp_radio_slot=0,
                error_broadcast_fn=MagicMock(),
                app_settings_repository=repo,
                **kw,
            )
        finally:
            if not real_scope:
                scope.assert_not_awaited()
                mc.commands.set_channel.assert_not_called()


async def test_protected_send_refuses_scope_override(protected):
    mc, rm = _send_mc(KEY_A), _send_rm()
    rm.note_channel_slot_loaded(KEY_A, 0)
    with pytest.raises(HTTPException) as exc:
        await _send(mc, rm, _channel(), flood_scope_override="#Boulder")
    assert exc.value.status_code == 422
    mc.commands.send_chan_msg.assert_not_called()


async def test_protected_send_ignores_saved_channel_scope(protected):
    mc, rm = _send_mc(KEY_A), _send_rm()
    rm.note_channel_slot_loaded(KEY_A, 0)
    await _send(mc, rm, _channel(override="#Boulder"))
    mc.commands.send_chan_msg.assert_awaited_once()
    assert mc.commands.send_chan_msg.await_args.kwargs["chan"] == 0


async def test_protected_send_keeps_the_radio_path_hash_mode(protected):
    mc, rm = _send_mc(KEY_A), _send_rm()
    rm.note_channel_slot_loaded(KEY_A, 0)
    rm.path_hash_mode = 0
    rm.path_hash_mode_supported = True
    mc.commands.set_path_hash_mode = AsyncMock()
    ch = _channel()
    ch.path_hash_mode_override = 2
    await _send(mc, rm, ch)
    mc.commands.set_path_hash_mode.assert_not_called()
    mc.commands.send_chan_msg.assert_awaited_once()


async def test_protected_send_finds_a_moved_channel_by_reading(protected):
    """The cache is empty (e.g. a TCP link); the slot is found with reads only."""
    mc, rm = _send_mc(KEY_A), _send_rm()
    await _send(mc, rm, _channel())
    mc.commands.send_chan_msg.assert_awaited_once()


async def test_protected_send_refuses_channel_not_on_radio(protected):
    mc, rm = _send_mc(KEY_B), _send_rm()
    rm.note_channel_slot_loaded(KEY_B, 0)  # slot 0 full: the core app would evict it
    with pytest.raises(HTTPException) as exc:
        await _send(mc, rm, _channel())
    assert exc.value.status_code == 422 and "not on the radio" in exc.value.detail
    mc.commands.send_chan_msg.assert_not_called()
    assert rm.get_channel_send_cache_snapshot() == [(KEY_B, 0)]  # nothing evicted


async def test_protected_send_rechecks_a_stale_slot(protected):
    """The radio's slot 0 was changed on the radio: refuse, cache re-seeded from reads."""
    mc, rm = _send_mc(KEY_B), _send_rm()
    rm.note_channel_slot_loaded(KEY_A, 0)
    with pytest.raises(HTTPException):
        await _send(mc, rm, _channel())
    mc.commands.send_chan_msg.assert_not_called()
    assert rm.get_channel_send_cache_snapshot() == [(KEY_B, 0)]


async def test_real_library_protected_send_never_writes(protected):
    """End to end on the real library: no set-channel or flood-scope frame."""
    readonly.install_command_guard()
    mc, cx = _real_mc()
    rm = _send_rm()
    with pytest.raises(HTTPException):  # nothing answers the reads: refuse, never write
        await _send(mc, rm, _channel(override="#Boulder"), real_scope=True)
    assert SET_CHANNEL not in cx.codes() and SET_FLOOD_SCOPE not in cx.codes()


# --- The route gate, also under a root_path mount --------------


def _gate_app():
    app = FastAPI()
    seen: list[str] = []

    @app.api_route("/{p:path}", methods=["GET", "POST", "DELETE"])
    async def anything(p: str):
        seen.append(p)
        return {"ok": True}

    app.middleware("http")(hooks.othex_radio_gate)
    return app, seen


@pytest.mark.parametrize("root", ["", "/mesh"])
@pytest.mark.parametrize(
    "method,path,body,blocked",
    [
        ("DELETE", "/api/contacts/" + "ab" * 32, None, True),
        ("POST", "/api/contacts/bulk-delete", {}, True),
        ("POST", "/api/contacts/" + "ab" * 32 + "/routing-override", {}, True),
        ("POST", "/api/channels/" + KEY_A + "/flood-scope-override", {}, True),
        ("POST", "/api/channels/" + KEY_A + "/path-hash-mode-override", {}, True),
        ("POST", "/api/messages/channel", {"text": "x", "flood_scope_override": "#T"}, True),
        ("POST", "/api/messages/channel", {"text": "x", "flood_scope_override": ""}, True),
        ("POST", "/api/othex/radios/send/channel", {"flood_scope_override": "#T"}, True),
        ("POST", "/api/messages/channel", {"text": "x"}, False),
        ("POST", "/api/messages/channel", {"text": "x", "flood_scope_override": None}, False),
        ("POST", "/api/radio/advertise", {}, False),
        ("GET", "/api/contacts", None, False),
    ],
)
def test_protected_gate(protected, root, method, path, body, blocked):
    app, seen = _gate_app()
    client = TestClient(app, root_path=root)
    r = client.request(method, root + path, json=body)
    assert (r.status_code == 409) is blocked
    assert (seen == []) is blocked
    if blocked:
        assert "protected" in r.json()["detail"]


def test_read_only_gate_under_root_path(monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
    app, seen = _gate_app()
    client = TestClient(app, root_path="/mesh")
    assert client.post("/mesh/api/radio/advertise").status_code == 409
    assert client.get("/mesh/api/contacts").status_code == 200


def test_app_path_strips_only_a_whole_prefix():
    assert hooks.app_path({"path": "/mesh/api/x", "root_path": "/mesh"}) == "/api/x"
    assert hooks.app_path({"path": "/api/x", "root_path": ""}) == "/api/x"
    assert hooks.app_path({"path": "/meshy/api/x", "root_path": "/mesh"}) == "/meshy/api/x"
    assert hooks.app_path({"path": "/mesh", "root_path": "/mesh/"}) == "/"
