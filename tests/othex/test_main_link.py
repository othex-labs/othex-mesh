"""The main radio's link over the real library (fake radio): only the app restores it."""

import asyncio
from unittest.mock import patch

import pytest

from app.radio import radio_manager
from app.repository import AppSettingsRepository
from app.routers.settings import AppSettingsUpdate, update_settings
from app.services import radio_lifecycle
from tests.othex.test_radios import FakeLink, until

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def main_radio(test_db, monkeypatch):
    fl = await FakeLink(21, read_only=False).start()
    monkeypatch.setattr(radio_manager, "_meshcore", None)
    monkeypatch.setattr(radio_manager, "_operation_lock", None)
    monkeypatch.setattr(radio_manager, "firmware_ver_code", None)
    with patch("app.radio.settings") as conf:
        conf.connection_type, conf.tcp_host, conf.tcp_port = "tcp", "127.0.0.1", fl.port
        await radio_manager.connect()
        radio_manager._setup_complete = True
        try:
            yield radio_manager.meshcore
        finally:
            await radio_manager.disconnect()
            await fl.stop()


async def drop(mc) -> None:
    """The radio's end goes away."""
    mc.connection_manager.connection.transport.abort()
    await until(lambda: not mc.is_connected, 3, "the drop is noticed")


async def test_a_dropped_link_stays_down_until_the_app_connects_anew(main_radio):
    lost = main_radio
    await drop(lost)
    await asyncio.sleep(1.5)  # the library tries again after one second
    assert not radio_manager.is_connected  # the monitor sees it, and sets up the next one
    await radio_manager.connect()
    assert radio_manager.is_connected and radio_manager.meshcore is not lost


async def test_the_monitor_sets_the_new_connection_up(main_radio, monkeypatch):
    lost, set_up = main_radio, []

    class Fast:  # the monitor looks every five seconds
        sleep = staticmethod(lambda seconds: asyncio.sleep(min(seconds, 0.05)))

        def __getattr__(self, name):
            return getattr(asyncio, name)

    async def prepare(manager, *, broadcast_on_success):
        set_up.append(manager.meshcore)
        manager._last_connected = manager._setup_complete = True
        return True

    monkeypatch.setattr(radio_lifecycle, "asyncio", Fast())
    monkeypatch.setattr(radio_lifecycle, "prepare_connected_radio", prepare)
    monkeypatch.setattr(radio_manager, "_last_connected", True)
    monkeypatch.setattr(radio_manager, "_setup_complete", True)
    monitor = asyncio.create_task(radio_lifecycle.connection_monitor_loop(radio_manager))
    try:
        await asyncio.sleep(0.2)
        assert set_up == []  # nothing to do while the link is fine
        await drop(lost)
        await until(lambda: set_up, 5, "the monitor connects anew")
        assert set_up == [radio_manager.meshcore] and set_up[0] is not lost
        assert radio_manager.is_connected
    finally:
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)


async def test_a_region_is_not_written_to_what_answers_after_a_drop(main_radio, monkeypatch):
    """Confirmed for one radio; its link drops while the setting is being saved."""
    written = []
    real_update, real_send = AppSettingsRepository.update, main_radio.commands.set_flood_scope

    async def update(**kwargs):
        await drop(main_radio)
        await asyncio.sleep(1.3)
        return await real_update(**kwargs)

    async def set_flood_scope(*args):
        written.append(main_radio.connection_manager.is_connected)
        return await asyncio.wait_for(real_send(*args), 0.2)

    await until(lambda: main_radio.self_info.get("public_key"))
    monkeypatch.setattr(AppSettingsRepository, "update", update)
    monkeypatch.setattr(main_radio.commands, "set_flood_scope", set_flood_scope)
    with pytest.raises(Exception, match="saved on the server"):
        await update_settings(
            AppSettingsUpdate(flood_scope="West"), main_radio.self_info["public_key"]
        )
    assert True not in written
