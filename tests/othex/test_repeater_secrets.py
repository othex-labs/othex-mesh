"""Othex: repeater commands and replies can carry passwords, so they never reach the log."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from meshcore import EventType

from app.models import CommandRequest
from app.radio import radio_manager
from app.repository import ContactRepository
from app.routers.repeaters import send_repeater_command

KEY = "ab" * 32
SECRET = "hunter-fake-77"


def _result(event_type, payload=None):
    r = MagicMock()
    r.type = event_type
    r.payload = payload or {}
    return r


def _clock():
    t = [0.0]

    def tick():
        t[0] += 0.1
        return t[0]

    return tick


@pytest.mark.asyncio
async def test_password_commands_and_replies_are_not_logged(test_db, caplog):
    await ContactRepository.upsert(
        {
            "public_key": KEY,
            "name": "Acme Relay",
            "type": 2,
            "flags": 0,
            "direct_path": None,
            "direct_path_len": -1,
            "direct_path_hash_mode": -1,
            "last_advert": None,
            "lat": None,
            "lon": None,
            "last_seen": None,
            "on_radio": False,
            "last_contacted": None,
            "first_seen": None,
        }
    )
    mc = MagicMock()
    mc.commands = MagicMock()
    mc.commands.add_contact = AsyncMock(return_value=_result(EventType.OK))
    mc.commands.send_cmd = AsyncMock(return_value=_result(EventType.OK))
    mc.commands.get_msg = AsyncMock(
        return_value=_result(
            EventType.CONTACT_MSG_RECV,
            {"pubkey_prefix": KEY[:12], "text": f"> {SECRET}", "txt_type": 1},
        )
    )
    mc.subscribe = MagicMock(return_value=MagicMock(unsubscribe=MagicMock()))
    mc.stop_auto_message_fetching = AsyncMock()
    mc.start_auto_message_fetching = AsyncMock()

    prev = radio_manager._meshcore
    # The command takes the radio operation lock; leave no lock behind that a
    # later test's event loop would inherit.
    prev_lock = radio_manager._operation_lock
    radio_manager._operation_lock = None
    try:
        with (
            caplog.at_level(logging.DEBUG),
            patch("app.routers.server_control._flush_pending_messages", new_callable=AsyncMock),
            patch("app.routers.server_control._monotonic", side_effect=_clock()),
            patch("app.routers.server_control.asyncio.sleep", new_callable=AsyncMock),
            patch("app.routers.repeaters.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
        ):
            sent = await send_repeater_command(
                KEY, CommandRequest(command=f"set guest.password {SECRET}")
            )
            got = await send_repeater_command(KEY, CommandRequest(command="get guest.password"))
    finally:
        radio_manager._meshcore = prev
        radio_manager._operation_lock = prev_lock

    assert sent.response == SECRET and got.response == SECRET  # the operator still sees it
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "Sending a command to" in logged
    assert SECRET not in logged
    assert "guest.password" not in logged
