"""MESHCORE_SKIP_POST_CONNECT_SYNC wins over the read-only sync."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.config import settings
from app.services.radio_lifecycle import run_post_connect_setup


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


async def _run(monkeypatch, *, skip: bool, order: list | None = None):
    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
    monkeypatch.setattr(settings, "skip_post_connect_sync", skip, raising=False)
    rm = _radio_manager()
    if order is not None:
        rm.meshcore.self_info = {"public_key": "ab" * 32, "name": "Base"}
    waiting = []

    def register(_mc, known):
        async def packet():
            await known.wait()
            order.append("handled")

        if order is not None:
            order.append("subscribed")
            waiting.append(asyncio.create_task(packet()))

    with (
        patch(
            "app.event_handlers.register_event_handlers",
            side_effect=register,
        ),
        patch("app.keystore.export_and_store_private_key", new=AsyncMock()),
        patch("app.radio_sync.sync_radio_time", new=AsyncMock()) as sync_time,
        patch(
            "app.repository.AppSettingsRepository.get",
            new=AsyncMock(return_value=MagicMock(flood_scope=None)),
        ),
        patch(
            "app.othex.readonly.read_only_sync",
            new=AsyncMock(return_value={"contacts": 0, "channels": 0}),
        ) as ro_sync,
        patch("app.radio_sync.sync_and_offload_all", new=AsyncMock()) as offload,
        patch("app.radio_sync.send_advertisement", new=AsyncMock()) as advert,
        patch("app.radio_sync.drain_pending_messages", new=AsyncMock(return_value=0)) as drain,
        patch("app.radio_sync.start_periodic_sync") as periodic_sync,
        patch("app.radio_sync.start_periodic_advert") as periodic_advert,
        patch("app.radio_sync.start_message_polling") as polling,
        patch("app.radio_sync.start_telemetry_collect"),
    ):
        await run_post_connect_setup(rm)
    for task in waiting:
        await asyncio.wait_for(task, 1)
    sync_time.assert_not_awaited()  # read-only never sets the clock
    offload.assert_not_awaited()
    advert.assert_not_awaited()
    periodic_sync.assert_not_called()
    periodic_advert.assert_not_called()
    return ro_sync, drain, polling


@pytest.mark.asyncio
async def test_skip_sync_wins_over_read_only_sync(monkeypatch):
    ro_sync, drain, polling = await _run(monkeypatch, skip=True)
    ro_sync.assert_not_awaited()
    drain.assert_not_awaited()  # no pending-message fetch either
    polling.assert_not_called()


@pytest.mark.asyncio
async def test_read_only_sync_runs_without_skip(monkeypatch):
    ro_sync, drain, polling = await _run(monkeypatch, skip=False)
    ro_sync.assert_awaited_once()
    drain.assert_awaited_once()
    polling.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("works", [True, False])
async def test_the_main_radio_is_noted_before_its_messages_are_handled(monkeypatch, works):
    """What it sends meanwhile waits. Also when noting fails, the radio still starts."""
    from app.othex import radio_store
    from app.othex.radios import manager

    order = []

    async def ensure_schema():
        order.append("noting")
        await asyncio.sleep(0.01)
        if not works:
            raise OSError("no database")

    async def noted(*_args):
        order.append("noted")
        return 1

    monkeypatch.setattr(manager, "primary_id", None)
    monkeypatch.setattr(radio_store, "ensure_schema", ensure_schema)
    monkeypatch.setattr(radio_store, "ensure_primary", AsyncMock(return_value=1))
    monkeypatch.setattr(radio_store, "set_identity", noted)
    ro_sync, _, _ = await _run(monkeypatch, skip=False, order=order)
    assert order == ["subscribed", "noting", *(["noted"] if works else []), "handled"]
    ro_sync.assert_awaited_once()
