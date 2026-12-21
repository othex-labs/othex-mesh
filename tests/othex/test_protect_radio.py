"""Protected radio: writes on, but the radio's own contacts, channels and clock are kept."""

from __future__ import annotations

import asyncio
import importlib
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.othex import hooks, readonly

LINK_DIR = Path(__file__).resolve().parents[2] / "othex" / "radio-link"
if str(LINK_DIR) not in sys.path:
    sys.path.insert(0, str(LINK_DIR))
link = importlib.import_module("othex_radio_link")


@pytest.fixture
def protected(monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    monkeypatch.setattr(settings, "othex_protect_radio", True, raising=False)
    readonly.install_command_guard()
    yield


def test_modes(monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
    monkeypatch.setattr(settings, "othex_protect_radio", True, raising=False)
    assert readonly.enabled() and not readonly.protect_enabled()
    assert readonly.listen_sync_enabled()
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    assert readonly.protect_enabled() and readonly.listen_sync_enabled()
    monkeypatch.setattr(settings, "othex_protect_radio", False, raising=False)
    assert not readonly.protect_enabled() and not readonly.listen_sync_enabled()


class _Handler:
    def __init__(self, keys):
        mc = MagicMock()
        mc._contacts = {k: {} for k in keys}
        self._get_contact_by_prefix = mc.get_contact_by_key_prefix
        self._get_contact_by_prefix.__self__ = mc


def test_decisions():
    known = "ab" * 32
    h = _Handler([known])
    for code in (6, 13, 15, 18, 32, 58):
        assert readonly.protected_decision(h, bytes([code]) + b"\0" * 40) == "refuse"
    assert readonly.protected_decision(h, b"\x09" + bytes.fromhex(known) + b"\0" * 10) == "noop"
    assert readonly.protected_decision(h, b"\x09" + b"\xcd" * 32 + b"\0" * 10) == "refuse"
    assert readonly.protected_decision(object(), b"\x09" + bytes.fromhex(known)) == "refuse"
    for code in (2, 3, 7, 4, 10, 26, 39, 50):  # sends, advert, reads, repeater requests
        assert readonly.protected_decision(h, bytes([code]) + b"\0" * 8) == "send"


async def test_protected_radio_end_to_end(protected):
    """Through a writable link: sends go out, list/clock changes never reach the radio."""
    from meshcore import MeshCore

    backend = link.FakeBackend(traffic=False, seed=12)
    lk = link.Link(backend, ["127.0.0.1"], 0, ["127.0.0.1/32"], read_only=False)
    task = asyncio.create_task(backend.run())
    await lk.bind()
    port = lk.servers[0].sockets[0].getsockname()[1]
    mc = None
    try:
        mc = await asyncio.wait_for(MeshCore.create_tcp("127.0.0.1", port), 10)
        res = await mc.commands.get_contacts(timeout=10)
        assert res.type.name != "ERROR"
        contact = next(iter(mc.contacts.values()))

        res = await mc.commands.set_time(1)
        assert res.payload.get("reason") == "protected"
        res = await mc.commands.set_channel(0, "#othex-test", None)
        assert res.payload.get("reason") == "protected"
        res = await mc.commands.remove_contact(contact["public_key"])
        assert res.payload.get("reason") == "protected"
        res = await mc.commands.add_contact(contact)  # already on the radio
        assert res.type.name == "OK" and res.payload.get("othex") == "kept"
        stranger = dict(contact, public_key="ef" * 32, adv_name="Stranger")
        res = await mc.commands.add_contact(stranger)
        assert res.payload.get("reason") == "protected"
        assert backend.radio.changed == []

        res = await mc.commands.send_advert(flood=False)  # an operator action goes out
        assert res.type.name != "ERROR"
        assert backend.radio.transmitted
    finally:
        if mc is not None:
            await mc.disconnect()
        for srv in lk.servers:
            srv.close()
        await backend.close()
        task.cancel()


@pytest.mark.parametrize(
    "method,path,blocked",
    [
        ("DELETE", "/api/contacts/" + "ab" * 32, True),
        ("POST", "/api/contacts/bulk-delete", True),
        ("POST", "/api/contacts/" + "ab" * 32 + "/routing-override", True),
        ("POST", "/api/messages/channel", False),
        ("POST", "/api/radio/advertise", False),
        ("GET", "/api/contacts", False),
    ],
)
def test_protected_route_gate(monkeypatch, method, path, blocked):
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    monkeypatch.setattr(settings, "othex_protect_radio", True, raising=False)
    app = FastAPI()

    @app.api_route("/{p:path}", methods=["GET", "POST", "DELETE"])
    async def anything(p: str):
        return {"ok": True}

    # Only the gate middleware, not the whole Othex install.
    @app.middleware("http")
    async def gate(request, call_next):
        if readonly.protect_enabled() and hooks.is_protected_route(
            request.method, request.url.path
        ):
            from fastapi.responses import JSONResponse

            return JSONResponse(status_code=409, content={"detail": hooks.PROTECTED_DETAIL})
        return await call_next(request)

    r = TestClient(app).request(method, path, json={})
    assert (r.status_code == 409) is blocked
    if blocked:
        assert "protected" in r.json()["detail"]


def _radio_manager():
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


@pytest.mark.asyncio
async def test_protected_post_connect_is_listen_only(monkeypatch):
    from app.services.radio_lifecycle import run_post_connect_setup

    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    monkeypatch.setattr(settings, "othex_protect_radio", True, raising=False)
    monkeypatch.setattr(settings, "skip_post_connect_sync", False, raising=False)
    rm = _radio_manager()
    with (
        patch("app.event_handlers.register_event_handlers"),
        patch("app.keystore.export_and_store_private_key", new=AsyncMock()),
        patch("app.radio_sync.sync_radio_time", new=AsyncMock()) as sync_time,
        patch(
            "app.repository.AppSettingsRepository.get",
            new=AsyncMock(return_value=MagicMock(flood_scope=None)),
        ),
        patch("app.services.flood_scope.set_radio_flood_scope", new=AsyncMock()) as scope,
        patch(
            "app.othex.readonly.read_only_sync",
            new=AsyncMock(return_value={"contacts": 350, "channels": 8}),
        ) as ro_sync,
        patch("app.radio_sync.sync_and_offload_all", new=AsyncMock()) as offload,
        patch("app.radio_sync.send_advertisement", new=AsyncMock()) as advert,
        patch("app.radio_sync.drain_pending_messages", new=AsyncMock(return_value=0)) as drain,
        patch("app.radio_sync.start_periodic_sync") as periodic_sync,
        patch("app.radio_sync.start_periodic_advert") as periodic_advert,
        patch("app.radio_sync.start_message_polling") as polling,
        patch("app.radio_sync.start_telemetry_collect") as telemetry,
    ):
        await run_post_connect_setup(rm)
    ro_sync.assert_awaited_once()
    drain.assert_awaited_once()
    polling.assert_called_once()
    sync_time.assert_not_awaited()
    scope.assert_not_awaited()
    offload.assert_not_awaited()
    advert.assert_not_awaited()
    periodic_sync.assert_not_called()
    periodic_advert.assert_not_called()
    telemetry.assert_not_called()
