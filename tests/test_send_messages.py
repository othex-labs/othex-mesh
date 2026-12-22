"""Tests for outgoing message sending via the messages router."""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from fastapi import HTTPException
from meshcore import EventType

import app.services.message_send as message_send_service
from app.models import (
    SendChannelMessageRequest,
    SendDirectMessageRequest,
)
from app.othex import onair
from app.radio import radio_manager
from app.region_scope import normalize_region_scope
from app.repository import (
    AppSettingsRepository,
    ChannelRepository,
    ContactRepository,
    MessageRepository,
)
from app.routers.messages import (
    resend_channel_message,
    send_channel_message,
    send_direct_message,
)
from app.services import dm_ack_tracker
from app.services.flood_scope import FORCE_UNSCOPED_FRAME, set_radio_flood_scope
from app.services.message_send import NO_RADIO_RESPONSE_AFTER_SEND_DETAIL
from app.services.radio_runtime import radio_runtime


@pytest.fixture(autouse=True)
def _reset_radio_state():
    """Save/restore radio_manager state so tests don't leak."""
    prev = radio_manager._meshcore
    prev_lock = radio_manager._operation_lock
    prev_max_channels = radio_manager.max_channels
    prev_connection_info = radio_manager._connection_info
    prev_slot_by_key = radio_manager._channel_slot_by_key.copy()
    prev_key_by_slot = radio_manager._channel_key_by_slot.copy()
    prev_pending_acks = dm_ack_tracker._pending_acks.copy()
    prev_buffered_acks = dm_ack_tracker._buffered_acks.copy()
    yield
    radio_manager._meshcore = prev
    radio_manager._operation_lock = prev_lock
    radio_manager.max_channels = prev_max_channels
    radio_manager._connection_info = prev_connection_info
    radio_manager._channel_slot_by_key = prev_slot_by_key
    radio_manager._channel_key_by_slot = prev_key_by_slot
    dm_ack_tracker._pending_acks.clear()
    dm_ack_tracker._pending_acks.update(prev_pending_acks)
    dm_ack_tracker._buffered_acks.clear()
    dm_ack_tracker._buffered_acks.update(prev_buffered_acks)


def _make_radio_result(payload=None):
    """Create a mock radio command result."""
    result = MagicMock()
    result.type = EventType.MSG_SENT
    result.payload = payload or {}
    return result


def _make_mc(name="TestNode"):
    """Create a mock MeshCore connection."""
    mc = MagicMock()
    mc.self_info = {"name": name}
    mc.commands = MagicMock()
    mc.commands.set_flood_scope = AsyncMock(return_value=_make_radio_result())
    mc.commands.send = AsyncMock(return_value=_make_radio_result())
    mc.commands.send_msg = AsyncMock(return_value=_make_radio_result())
    mc.commands.send_chan_msg = AsyncMock(return_value=_make_radio_result())
    mc.commands.add_contact = AsyncMock(return_value=_make_radio_result())
    mc.commands.reset_path = AsyncMock(return_value=MagicMock(type=EventType.OK, payload={}))
    mc.commands.set_channel = AsyncMock(return_value=_make_radio_result())
    mc.get_contact_by_key_prefix = MagicMock(return_value=None)
    return mc


async def _insert_contact(public_key, name="Alice", **overrides):
    """Insert a contact into the test database."""
    data = {
        "public_key": public_key,
        "name": name,
        "type": 0,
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
    }
    data.update(overrides)
    await ContactRepository.upsert(data)


@pytest.fixture(autouse=True)
def _disable_background_dm_retries(monkeypatch):
    monkeypatch.setattr(message_send_service, "DM_SEND_MAX_ATTEMPTS", 1)
    yield


class TestOutgoingDMBroadcast:
    """Test that outgoing DMs are broadcast via broadcast_event for fanout dispatch."""

    @pytest.mark.asyncio
    async def test_send_dm_broadcasts_outgoing(self, test_db):
        """Sending a DM broadcasts the message with outgoing=True for fanout dispatch."""
        mc = _make_mc()
        pub_key = "ab" * 32
        await _insert_contact(pub_key, "Alice")

        broadcasts = []

        def capture_broadcast(event_type, data):
            broadcasts.append({"type": event_type, "data": data})

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event", side_effect=capture_broadcast),
        ):
            request = SendDirectMessageRequest(destination=pub_key, text="!lasttime Alice")
            await send_direct_message(request)

        msg_broadcasts = [b for b in broadcasts if b["type"] == "message"]
        assert len(msg_broadcasts) == 1
        data = msg_broadcasts[0]["data"]
        assert data["text"] == "!lasttime Alice"
        assert data["outgoing"] is True
        assert data["type"] == "PRIV"
        assert data["conversation_key"] == pub_key

    @pytest.mark.asyncio
    async def test_send_dm_ambiguous_prefix_returns_409(self, test_db):
        """Ambiguous destination prefix should fail instead of selecting a random contact."""
        mc = _make_mc()

        # Insert two contacts that share the prefix "abc123"
        await _insert_contact("abc123" + "00" * 29, "ContactA")
        await _insert_contact("abc123" + "ff" * 29, "ContactB")

        with patch("app.routers.messages.radio_manager.require_connected", return_value=mc):
            with pytest.raises(HTTPException) as exc_info:
                await send_direct_message(
                    SendDirectMessageRequest(destination="abc123", text="Hello")
                )

        assert exc_info.value.status_code == 409
        assert "ambiguous" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_send_dm_preserves_stored_direct_path_hash_mode(self, test_db):
        """Direct-message send pushes the persisted path hash mode back to the radio."""
        mc = _make_mc()
        pub_key = "cd" * 32
        await _insert_contact(
            pub_key,
            "Alice",
            direct_path="aa00bb00",
            direct_path_len=2,
            direct_path_hash_mode=1,
        )

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            request = SendDirectMessageRequest(destination=pub_key, text="Hello")
            await send_direct_message(request)

        contact_payload = mc.commands.add_contact.call_args.args[0]
        assert contact_payload["public_key"] == pub_key
        assert contact_payload["out_path"] == "aa00bb00"
        assert contact_payload["out_path_len"] == 2
        assert contact_payload["out_path_hash_mode"] == 1

    @pytest.mark.asyncio
    async def test_send_dm_prefers_route_override_over_learned_path(self, test_db):
        mc = _make_mc()
        pub_key = "ef" * 32
        await _insert_contact(
            pub_key,
            "Alice",
            direct_path="aabb",
            direct_path_len=1,
            direct_path_hash_mode=0,
            route_override_path="cc00dd00",
            route_override_len=2,
            route_override_hash_mode=1,
        )

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            request = SendDirectMessageRequest(destination=pub_key, text="Hello")
            await send_direct_message(request)

        contact_payload = mc.commands.add_contact.call_args.args[0]
        assert contact_payload["out_path"] == "cc00dd00"
        assert contact_payload["out_path_len"] == 2
        assert contact_payload["out_path_hash_mode"] == 1

    @pytest.mark.asyncio
    async def test_send_dm_same_second_duplicate_bumps_timestamp(self, test_db):
        mc = _make_mc()
        pub_key = "fa" * 32
        await _insert_contact(pub_key, "Alice")

        now = int(time.time())
        original_id = await MessageRepository.create(
            msg_type="PRIV",
            text="hello",
            conversation_key=pub_key,
            sender_timestamp=now,
            received_at=now,
            outgoing=True,
        )
        assert original_id is not None

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch("app.routers.messages.time") as mock_time,
        ):
            mock_time.time.return_value = float(now)
            result = await send_direct_message(
                SendDirectMessageRequest(destination=pub_key, text="hello")
            )

        assert result.id != original_id
        assert result.sender_timestamp == now + 1
        assert result.received_at == now
        assert mc.commands.send_msg.await_args.kwargs["timestamp"] == now + 1

    @pytest.mark.asyncio
    async def test_send_dm_applies_buffered_ack_from_early_arrival(self, test_db):
        from app.event_handlers import on_ack

        mc = _make_mc()
        ack_bytes = b"\xde\xad\xbe\xef"
        result = MagicMock()
        result.type = EventType.MSG_SENT
        result.payload = {
            "expected_ack": ack_bytes,
            "suggested_timeout": 8000,
        }
        mc.commands.send_msg = AsyncMock(return_value=result)

        pub_key = "fb" * 32
        await _insert_contact(pub_key, "Alice")

        class MockAckEvent:
            payload = {"code": "deadbeef"}

        broadcasts = []

        def capture_broadcast(event_type, data):
            broadcasts.append((event_type, data))

        with (
            patch("app.event_handlers.broadcast_event", side_effect=capture_broadcast),
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event", side_effect=capture_broadcast),
        ):
            await on_ack(MockAckEvent())
            message = await send_direct_message(
                SendDirectMessageRequest(destination=pub_key, text="Hello")
            )

        ack_count, _ = await MessageRepository.get_ack_and_paths(message.id)
        assert ack_count == 1
        assert message.acked == 1
        assert any(event_type == "message_acked" for event_type, _data in broadcasts)

    @pytest.mark.asyncio
    async def test_send_dm_without_expected_ack_does_not_schedule_retries(self, test_db):
        mc = _make_mc()
        pub_key = "fb" * 32
        await _insert_contact(pub_key, "Alice")

        mc.commands.send_msg = AsyncMock(return_value=_make_radio_result({}))

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch("app.services.message_send.asyncio.create_task") as mock_create_task,
        ):
            message = await send_direct_message(
                SendDirectMessageRequest(destination=pub_key, text="Hello")
            )

        assert message.acked == 0
        mock_create_task.assert_not_called()

    @pytest.mark.asyncio
    async def test_send_dm_background_retries_reset_path_before_final_attempt(self, test_db):
        mc = _make_mc()
        pub_key = "fc" * 32
        await _insert_contact(pub_key, "Alice")

        mc.commands.send_msg = AsyncMock(
            side_effect=[
                _make_radio_result(
                    {"expected_ack": b"\x00\x00\x00\x01", "suggested_timeout": 8000}
                ),
                _make_radio_result(
                    {"expected_ack": b"\x00\x00\x00\x02", "suggested_timeout": 7000}
                ),
                _make_radio_result(
                    {"expected_ack": b"\x00\x00\x00\x03", "suggested_timeout": 6000}
                ),
            ]
        )

        retry_tasks = []
        loop = asyncio.get_running_loop()
        slept_for = []

        def schedule_retry(coro):
            task = loop.create_task(coro)
            retry_tasks.append(task)
            return task

        async def no_wait(seconds):
            slept_for.append(seconds)
            return None

        with (
            patch.object(message_send_service, "DM_SEND_MAX_ATTEMPTS", 3),
            patch("app.routers.messages.track_pending_ack", return_value=False),
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch("app.services.message_send.asyncio.create_task", side_effect=schedule_retry),
            patch("app.services.message_send.asyncio.sleep", side_effect=no_wait),
        ):
            await send_direct_message(SendDirectMessageRequest(destination=pub_key, text="Hello"))
            await asyncio.gather(*retry_tasks)

        assert mc.commands.send_msg.await_count == 3
        assert mc.commands.add_contact.await_count == 3
        assert mc.commands.send_msg.await_args_list[1].kwargs["attempt"] == 1
        assert mc.commands.send_msg.await_args_list[2].kwargs["attempt"] == 2
        mc.commands.reset_path.assert_awaited_once_with(pub_key)
        assert slept_for == pytest.approx([9.6, 8.4])

    @pytest.mark.asyncio
    async def test_send_dm_background_retry_stops_after_late_ack(self, test_db):
        from app.event_handlers import on_ack

        mc = _make_mc()
        pub_key = "fd" * 32
        await _insert_contact(pub_key, "Alice")

        mc.commands.send_msg = AsyncMock(
            return_value=_make_radio_result(
                {"expected_ack": b"\xde\xad\xbe\xef", "suggested_timeout": 8000}
            )
        )

        retry_tasks = []
        sleep_gate = asyncio.Event()
        loop = asyncio.get_running_loop()

        def schedule_retry(coro):
            task = loop.create_task(coro)
            retry_tasks.append(task)
            return task

        async def gated_sleep(_seconds):
            await sleep_gate.wait()

        class MockAckEvent:
            payload = {"code": "deadbeef"}

        with (
            patch.object(message_send_service, "DM_SEND_MAX_ATTEMPTS", 3),
            patch("app.event_handlers.broadcast_event"),
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch("app.services.message_send.asyncio.create_task", side_effect=schedule_retry),
            patch("app.services.message_send.asyncio.sleep", side_effect=gated_sleep),
        ):
            message = await send_direct_message(
                SendDirectMessageRequest(destination=pub_key, text="Hello")
            )
            await on_ack(MockAckEvent())
            sleep_gate.set()
            await asyncio.gather(*retry_tasks)

        ack_count, _ = await MessageRepository.get_ack_and_paths(message.id)
        assert ack_count == 1
        assert mc.commands.send_msg.await_count == 1

    @pytest.mark.asyncio
    async def test_buffered_retry_ack_clears_older_dm_ack_codes(self, test_db):
        from app.event_handlers import on_ack

        mc = _make_mc()
        pub_key = "fe" * 32
        await _insert_contact(pub_key, "Alice")

        mc.commands.send_msg = AsyncMock(
            side_effect=[
                _make_radio_result(
                    {"expected_ack": b"\xaa\xaa\xaa\x01", "suggested_timeout": 8000}
                ),
                _make_radio_result(
                    {"expected_ack": b"\xbb\xbb\xbb\x02", "suggested_timeout": 8000}
                ),
            ]
        )

        retry_tasks = []
        sleep_gate = asyncio.Event()
        loop = asyncio.get_running_loop()

        def schedule_retry(coro):
            task = loop.create_task(coro)
            retry_tasks.append(task)
            return task

        async def gated_sleep(_seconds):
            await sleep_gate.wait()

        class RetryAckEvent:
            payload = {"code": "bbbbbb02"}

        class FirstAckEvent:
            payload = {"code": "aaaaaa01"}

        with (
            patch.object(message_send_service, "DM_SEND_MAX_ATTEMPTS", 3),
            patch("app.event_handlers.broadcast_event"),
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch("app.services.message_send.asyncio.create_task", side_effect=schedule_retry),
            patch("app.services.message_send.asyncio.sleep", side_effect=gated_sleep),
        ):
            message = await send_direct_message(
                SendDirectMessageRequest(destination=pub_key, text="Hello")
            )
            await on_ack(RetryAckEvent())
            sleep_gate.set()
            await asyncio.gather(*retry_tasks)
            await on_ack(FirstAckEvent())

        ack_count, _ = await MessageRepository.get_ack_and_paths(message.id)
        assert ack_count == 1


class TestOutgoingChannelBroadcast:
    """Test that outgoing channel messages are broadcast via broadcast_event for fanout dispatch."""

    @pytest.mark.asyncio
    async def test_send_channel_msg_broadcasts_outgoing(self, test_db):
        """Sending a channel message broadcasts with outgoing=True for fanout dispatch."""
        mc = _make_mc(name="MyNode")
        chan_key = "aa" * 16
        await ChannelRepository.upsert(key=chan_key, name="#general")

        broadcasts = []

        def capture_broadcast(event_type, data):
            broadcasts.append({"type": event_type, "data": data})

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event", side_effect=capture_broadcast),
        ):
            request = SendChannelMessageRequest(channel_key=chan_key, text="!lasttime5 someone")
            await send_channel_message(request)

        msg_broadcasts = [b for b in broadcasts if b["type"] == "message"]
        assert len(msg_broadcasts) == 1
        data = msg_broadcasts[0]["data"]
        assert data["outgoing"] is True
        assert data["type"] == "CHAN"
        assert data["conversation_key"] == chan_key.upper()
        assert data["sender_name"] == "MyNode"
        assert data["channel_name"] == "#general"

    @pytest.mark.asyncio
    async def test_send_channel_same_second_duplicate_bumps_timestamp(self, test_db):
        mc = _make_mc(name="MyNode")
        chan_key = "ac" * 16
        await ChannelRepository.upsert(key=chan_key, name="#general")

        now = int(time.time())
        original_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: hello",
            conversation_key=chan_key.upper(),
            sender_timestamp=now,
            received_at=now,
            outgoing=True,
        )
        assert original_id is not None

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch("app.routers.messages.time") as mock_time,
        ):
            mock_time.time.return_value = float(now)
            result = await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="hello")
            )

        assert result.id != original_id
        assert result.sender_timestamp == now + 1
        assert result.received_at == now
        sent_timestamp = int.from_bytes(
            mc.commands.send_chan_msg.await_args.kwargs["timestamp"], "little"
        )
        assert sent_timestamp == now + 1

    @pytest.mark.asyncio
    async def test_send_channel_msg_response_includes_current_ack_count(self, test_db):
        """Send response reflects latest DB ack count at response time."""
        mc = _make_mc(name="MyNode")
        chan_key = "ff" * 16
        await ChannelRepository.upsert(key=chan_key, name="#acked")

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            request = SendChannelMessageRequest(channel_key=chan_key, text="acked now")
            message = await send_channel_message(request)

        # Fresh message has acked=0
        assert message.id is not None
        assert message.acked == 0
        assert message.channel_name == "#acked"

    @pytest.mark.asyncio
    async def test_send_channel_msg_includes_sender_key(self, test_db):
        """Outgoing channel message includes our public key as sender_key."""
        our_pubkey = "ab" * 32
        mc = _make_mc(name="MyNode")
        mc.self_info["public_key"] = our_pubkey
        chan_key = "ee" * 16
        await ChannelRepository.upsert(key=chan_key, name="#test")

        broadcasts = []

        def capture_broadcast(event_type, data):
            broadcasts.append({"type": event_type, "data": data})

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event", side_effect=capture_broadcast),
        ):
            request = SendChannelMessageRequest(channel_key=chan_key, text="hello")
            message = await send_channel_message(request)

        # Response message includes sender_key
        assert message.sender_key == our_pubkey
        assert message.sender_name == "MyNode"

        # Broadcast also includes sender_key
        msg_broadcasts = [b for b in broadcasts if b["type"] == "message"]
        assert len(msg_broadcasts) == 1
        assert msg_broadcasts[0]["data"]["sender_key"] == our_pubkey

        # DB row also has sender_key
        db_msg = await MessageRepository.get_by_id(message.id)
        assert db_msg is not None
        assert db_msg.sender_key == our_pubkey

    @pytest.mark.asyncio
    async def test_send_channel_msg_uses_channel_flood_scope_override(self, test_db):
        mc = _make_mc(name="MyNode")
        chan_key = "de" * 16
        await ChannelRepository.upsert(key=chan_key, name="#lantern")
        await ChannelRepository.update_flood_scope_override(chan_key, "Esperance")
        await AppSettingsRepository.update(flood_scope="Baseline")

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            request = SendChannelMessageRequest(channel_key=chan_key, text="hello")
            await send_channel_message(request)

        assert mc.commands.set_flood_scope.await_args_list == [
            call("#Esperance"),
            call("#Baseline"),
        ]

    @pytest.mark.asyncio
    async def test_send_channel_msg_skips_temporary_scope_when_override_matches_global(
        self, test_db
    ):
        mc = _make_mc(name="MyNode")
        chan_key = "df" * 16
        await ChannelRepository.upsert(key=chan_key, name="#matching")
        await ChannelRepository.update_flood_scope_override(chan_key, "Esperance")
        await AppSettingsRepository.update(flood_scope="Esperance")
        await set_radio_flood_scope(mc, "Esperance")  # at the connect

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            request = SendChannelMessageRequest(channel_key=chan_key, text="hello")
            await send_channel_message(request)

        mc.commands.set_flood_scope.assert_awaited_once()

    @pytest.mark.parametrize("picked", ["for the message", "for the channel"])
    @pytest.mark.parametrize("again", ["taken", "refused", "no answer"])
    @pytest.mark.asyncio
    async def test_a_region_refused_at_the_connect_is_not_taken_for_set(
        self, test_db, again, picked
    ):
        """Othex: the setting says the same region, but the radio did not take it."""
        refused = MagicMock(type=EventType.ERROR, payload={"error_code": 2})
        mc = _make_mc(name="MyNode")
        mc.commands.set_flood_scope = AsyncMock(return_value=refused)
        chan_key = "e1" * 16
        await ChannelRepository.upsert(key=chan_key, name="#west")
        await AppSettingsRepository.update(flood_scope="West")
        await set_radio_flood_scope(mc, "West")
        extra = {}
        if picked == "for the channel":
            await ChannelRepository.update_flood_scope_override(chan_key, "West")
        else:
            extra = {"flood_scope_override": "West"}
        answers = {"taken": _make_radio_result(), "refused": refused, "no answer": None}
        mc.commands.set_flood_scope = AsyncMock(return_value=answers[again])

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch("app.routers.messages.broadcast_error") as problem,
        ):
            request = SendChannelMessageRequest(channel_key=chan_key, text="hello", **extra)
            if again == "taken":
                await send_channel_message(request)
                await send_channel_message(request)  # and it is not written again
            else:
                with pytest.raises(HTTPException) as failed:
                    await send_channel_message(request)
                assert failed.value.status_code == 422
        assert mc.commands.set_flood_scope.await_args_list == [call("#West")]
        assert mc.commands.send_chan_msg.await_count == (2 if again == "taken" else 0)
        problem.assert_not_called()  # nothing to put back

    @pytest.mark.asyncio
    async def test_send_channel_msg_request_override_beats_channel_override(self, test_db):
        """A per-send flood_scope_override wins over the channel's persisted override."""
        mc = _make_mc(name="MyNode")
        chan_key = "d0" * 16
        await ChannelRepository.upsert(key=chan_key, name="#lantern")
        await ChannelRepository.update_flood_scope_override(chan_key, "Esperance")
        await AppSettingsRepository.update(flood_scope="Baseline")

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            request = SendChannelMessageRequest(
                channel_key=chan_key, text="hello", flood_scope_override="Override"
            )
            await send_channel_message(request)

        # Per-send "Override" applied (not the channel's "Esperance"); baseline restored.
        assert mc.commands.set_flood_scope.await_args_list == [
            call("#Override"),
            call("#Baseline"),
        ]

    @pytest.mark.asyncio
    async def test_send_channel_msg_request_override_scopes_unscoped_channel(self, test_db):
        """A per-send override scopes a channel that has no persisted override."""
        mc = _make_mc(name="MyNode")
        chan_key = "d1" * 16
        await ChannelRepository.upsert(key=chan_key, name="#plain")
        await AppSettingsRepository.update(flood_scope="")

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch.object(radio_manager, "firmware_ver_code", 13),
            patch("app.routers.messages.broadcast_event"),
        ):
            request = SendChannelMessageRequest(
                channel_key=chan_key, text="hello", flood_scope_override="Region"
            )
            await send_channel_message(request)

        # Apply the region, then restore the empty baseline via explicit unscoped mode.
        assert mc.commands.set_flood_scope.await_args_list == [call("#Region")]
        assert mc.commands.send.await_args_list == [
            call(FORCE_UNSCOPED_FRAME, [EventType.OK, EventType.ERROR])
        ]

    @pytest.mark.asyncio
    async def test_send_channel_msg_explicit_unscoped_override_forces_plain_flood(self, test_db):
        """An explicit empty override forces unscoped flood even over a scoped baseline."""
        mc = _make_mc(name="MyNode")
        chan_key = "d2" * 16
        await ChannelRepository.upsert(key=chan_key, name="#lantern")
        await ChannelRepository.update_flood_scope_override(chan_key, "Esperance")
        await AppSettingsRepository.update(flood_scope="Baseline")

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch.object(radio_manager, "firmware_ver_code", 13),
            patch("app.routers.messages.broadcast_event"),
        ):
            request = SendChannelMessageRequest(
                channel_key=chan_key, text="hello", flood_scope_override=""
            )
            await send_channel_message(request)

        # Explicit unscoped uses firmware mode 1, then restores the global baseline.
        assert mc.commands.send.await_args_list == [
            call(FORCE_UNSCOPED_FRAME, [EventType.OK, EventType.ERROR])
        ]
        assert mc.commands.set_flood_scope.await_args_list == [call("#Baseline")]

    @pytest.mark.asyncio
    async def test_persisted_unscoped_channel_forces_plain_flood_over_scoped_global(self, test_db):
        """A channel persistently marked unscoped ('*') sends unscoped even when the
        companion has a global region set — the core of issue #303. No per-send
        override is supplied, so this exercises the persisted-override path."""
        mc = _make_mc(name="MyNode")
        chan_key = "d3" * 16
        await ChannelRepository.upsert(key=chan_key, name="#plain")
        await ChannelRepository.update_flood_scope_override(chan_key, "*")
        await AppSettingsRepository.update(flood_scope="Baseline")

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch.object(radio_manager, "firmware_ver_code", 13),
            patch("app.routers.messages.broadcast_event"),
        ):
            # No per-send flood_scope_override: fall back to the channel's persisted "*".
            request = SendChannelMessageRequest(channel_key=chan_key, text="hello")
            await send_channel_message(request)

        # Force unscoped via mode 1, then restore the global region baseline.
        assert mc.commands.send.await_args_list == [
            call(FORCE_UNSCOPED_FRAME, [EventType.OK, EventType.ERROR])
        ]
        assert mc.commands.set_flood_scope.await_args_list == [call("#Baseline")]

    @pytest.mark.asyncio
    async def test_send_channel_msg_aborts_when_override_apply_fails(self, test_db):
        mc = _make_mc(name="MyNode")
        chan_key = "a1" * 16
        await ChannelRepository.upsert(key=chan_key, name="#lantern")
        await ChannelRepository.update_flood_scope_override(chan_key, "#Esperance")
        await AppSettingsRepository.update(flood_scope="#Baseline")
        mc.commands.set_flood_scope = AsyncMock(
            return_value=MagicMock(type=EventType.ERROR, payload="unsupported")
        )

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            pytest.raises(HTTPException) as exc_info,
        ):
            request = SendChannelMessageRequest(channel_key=chan_key, text="hello")
            await send_channel_message(request)

        assert exc_info.value.status_code == 422
        assert "regional override" in exc_info.value.detail.lower()
        mc.commands.set_channel.assert_not_awaited()
        mc.commands.send_chan_msg.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_send_channel_msg_reuses_cached_slot_for_same_channel(self, test_db):
        mc = _make_mc(name="MyNode")
        chan_key = "b1" * 16
        await ChannelRepository.upsert(key=chan_key, name="#cached")
        radio_manager.max_channels = 4
        radio_manager._connection_info = "Serial: /dev/ttyUSB0"

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="first send")
            )
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="second send")
            )

        assert mc.commands.set_channel.await_count == 1
        assert mc.commands.send_chan_msg.await_count == 2
        assert [call.kwargs["chan"] for call in mc.commands.send_chan_msg.await_args_list] == [0, 0]

    @pytest.mark.asyncio
    async def test_send_channel_msg_uses_lru_slot_eviction(self, test_db):
        mc = _make_mc(name="MyNode")
        chan_key_a = "c1" * 16
        chan_key_b = "c2" * 16
        chan_key_c = "c3" * 16
        await ChannelRepository.upsert(key=chan_key_a, name="#alpha")
        await ChannelRepository.upsert(key=chan_key_b, name="#bravo")
        await ChannelRepository.upsert(key=chan_key_c, name="#charlie")
        radio_manager.max_channels = 2
        radio_manager._connection_info = "Serial: /dev/ttyUSB0"

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key_a, text="to alpha")
            )
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key_b, text="to bravo")
            )
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key_a, text="alpha again")
            )
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key_c, text="to charlie")
            )

        assert [call.kwargs["channel_idx"] for call in mc.commands.set_channel.await_args_list] == [
            0,
            1,
            1,
        ]
        assert [call.kwargs["chan"] for call in mc.commands.send_chan_msg.await_args_list] == [
            0,
            1,
            0,
            1,
        ]
        assert radio_manager.get_cached_channel_slot(chan_key_a) == 0
        assert radio_manager.get_cached_channel_slot(chan_key_b) is None
        assert radio_manager.get_cached_channel_slot(chan_key_c) == 1

    @pytest.mark.asyncio
    async def test_send_channel_msg_tcp_always_reconfigures_slot(self, test_db):
        mc = _make_mc(name="MyNode")
        chan_key = "d1" * 16
        await ChannelRepository.upsert(key=chan_key, name="#tcp")
        radio_manager.max_channels = 4
        radio_manager._connection_info = "TCP: 127.0.0.1:4000"

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="first send")
            )
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="second send")
            )

        assert mc.commands.set_channel.await_count == 2
        assert mc.commands.send_chan_msg.await_count == 2
        assert radio_manager.get_cached_channel_slot(chan_key) is None

    @pytest.mark.asyncio
    async def test_send_channel_msg_force_reconfigure_env_disables_reuse(self, test_db):
        mc = _make_mc(name="MyNode")
        chan_key = "e1" * 16
        await ChannelRepository.upsert(key=chan_key, name="#forced")
        radio_manager.max_channels = 4
        radio_manager._connection_info = "Serial: /dev/ttyUSB0"

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch("app.radio.settings.force_channel_slot_reconfigure", True),
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="first send")
            )
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="second send")
            )

        assert mc.commands.set_channel.await_count == 2
        assert radio_manager.get_cached_channel_slot(chan_key) is None

    @pytest.mark.asyncio
    async def test_send_channel_msg_error_invalidates_cached_slot(self, test_db):
        mc = _make_mc(name="MyNode")
        chan_key = "f1" * 16
        await ChannelRepository.upsert(key=chan_key, name="#stale")
        radio_manager.max_channels = 4
        radio_manager._connection_info = "Serial: /dev/ttyUSB0"

        mc.commands.send_chan_msg = AsyncMock(
            return_value=MagicMock(type=EventType.ERROR, payload="bad slot")
        )

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            pytest.raises(HTTPException) as exc_info,
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="this will fail")
            )

        assert exc_info.value.status_code == 422
        assert radio_manager.get_cached_channel_slot(chan_key) is None


class TestResendChannelMessage:
    """Test the user-triggered resend endpoint."""

    @pytest.mark.asyncio
    async def test_resend_within_window_succeeds(self, test_db):
        """Resend within 30-second window sends with same timestamp bytes."""
        mc = _make_mc(name="MyNode")
        chan_key = "aa" * 16
        await ChannelRepository.upsert(key=chan_key, name="#resend")

        now = int(time.time()) - 10  # 10 seconds ago
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: hello",
            conversation_key=chan_key.upper(),
            sender_timestamp=now,
            received_at=now,
            outgoing=True,
        )
        assert msg_id is not None

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
        ):
            result = await resend_channel_message(msg_id, new_timestamp=False)

        assert result.status == "ok"
        assert result.message_id == msg_id

        # Verify radio was called with correct timestamp bytes
        mc.commands.send_chan_msg.assert_awaited_once()
        call_kwargs = mc.commands.send_chan_msg.await_args.kwargs
        assert call_kwargs["timestamp"] == now.to_bytes(4, "little")
        assert call_kwargs["msg"] == "hello"  # Sender prefix stripped

    @pytest.mark.asyncio
    async def test_resend_outside_window_returns_400(self, test_db):
        """Resend after 30-second window fails."""
        mc = _make_mc(name="MyNode")
        chan_key = "bb" * 16
        await ChannelRepository.upsert(key=chan_key, name="#old")

        old_ts = int(time.time()) - 60  # 60 seconds ago
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: old message",
            conversation_key=chan_key.upper(),
            sender_timestamp=old_ts,
            received_at=old_ts,
            outgoing=True,
        )
        assert msg_id is not None

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await resend_channel_message(msg_id, new_timestamp=False)

        assert exc_info.value.status_code == 400
        assert "expired" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_resend_uses_current_channel_flood_scope_override(self, test_db):
        mc = _make_mc(name="MyNode")
        chan_key = "be" * 16
        await ChannelRepository.upsert(key=chan_key, name="#lantern")
        await ChannelRepository.update_flood_scope_override(chan_key, "#CurrentRegion")
        await AppSettingsRepository.update(flood_scope="#Baseline")

        now = int(time.time()) - 10
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: hello",
            conversation_key=chan_key.upper(),
            sender_timestamp=now,
            received_at=now,
            outgoing=True,
        )
        assert msg_id is not None

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
        ):
            await resend_channel_message(msg_id, new_timestamp=False)

        assert mc.commands.set_flood_scope.await_args_list == [
            call("#CurrentRegion"),
            call("#Baseline"),
        ]

    @pytest.mark.asyncio
    async def test_resend_restore_failure_broadcasts_warning(self, test_db):
        mc = _make_mc(name="MyNode")
        chan_key = "b1" * 16
        await ChannelRepository.upsert(key=chan_key, name="#lantern")
        await ChannelRepository.update_flood_scope_override(chan_key, "#CurrentRegion")
        await AppSettingsRepository.update(flood_scope="#Baseline")

        now = int(time.time()) - 10
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: hello",
            conversation_key=chan_key.upper(),
            sender_timestamp=now,
            received_at=now,
            outgoing=True,
        )
        assert msg_id is not None

        mc.commands.set_flood_scope = AsyncMock(
            side_effect=[
                _make_radio_result(),
                MagicMock(type=EventType.ERROR, payload="restore failed"),
            ]
        )

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_error") as mock_broadcast_error,
        ):
            result = await resend_channel_message(msg_id, new_timestamp=False)

        assert result.status == "ok"
        mock_broadcast_error.assert_called_once()
        assert "restore failed" in mock_broadcast_error.call_args.args[0].lower()

    @pytest.mark.asyncio
    async def test_resend_new_timestamp_collision_bumps_timestamp(self, test_db):
        """New-timestamp resend should bump the transmit timestamp instead of reusing the row."""
        mc = _make_mc(name="MyNode")
        chan_key = "dd" * 16
        await ChannelRepository.upsert(key=chan_key, name="#collision")

        now = int(time.time())
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: duplicate",
            conversation_key=chan_key.upper(),
            sender_timestamp=now,
            received_at=now,
            outgoing=True,
        )
        assert msg_id is not None

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch("app.routers.messages.time") as mock_time,
        ):
            mock_time.time.return_value = float(now)
            result = await resend_channel_message(msg_id, new_timestamp=True)

        assert result.status == "ok"
        assert result.message_id != msg_id
        resent = await MessageRepository.get_by_id(result.message_id)
        assert resent is not None
        assert result.message is not None
        assert result.message.id == resent.id
        assert result.message.conversation_key == resent.conversation_key
        assert result.message.text == resent.text
        assert result.message.sender_timestamp == resent.sender_timestamp
        assert result.message.outgoing is True
        assert resent.sender_timestamp == now + 1
        assert resent.received_at == now
        sent_timestamp = int.from_bytes(
            mc.commands.send_chan_msg.await_args.kwargs["timestamp"], "little"
        )
        assert sent_timestamp == now + 1

    @pytest.mark.asyncio
    async def test_resend_no_radio_response_returns_408_and_creates_no_new_row(self, test_db):
        """When resend returns None, report unknown outcome and create no new message row."""
        mc = _make_mc(name="MyNode")
        chan_key = "c1" * 16
        await ChannelRepository.upsert(key=chan_key, name="#resend-none")

        now = int(time.time()) - 5
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: hello",
            conversation_key=chan_key.upper(),
            sender_timestamp=now,
            received_at=now,
            outgoing=True,
        )
        assert msg_id is not None

        mc.commands.send_chan_msg = AsyncMock(return_value=None)

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await resend_channel_message(msg_id, new_timestamp=True)

        assert exc_info.value.status_code == 408
        assert exc_info.value.detail == NO_RADIO_RESPONSE_AFTER_SEND_DETAIL

        messages = await MessageRepository.get_all(
            msg_type="CHAN", conversation_key=chan_key.upper(), limit=10
        )
        assert len(messages) == 1

    @pytest.mark.asyncio
    async def test_resend_non_outgoing_returns_400(self, test_db):
        """Resend of incoming message fails."""
        mc = _make_mc(name="MyNode")
        chan_key = "cc" * 16
        await ChannelRepository.upsert(key=chan_key, name="#incoming")

        now = int(time.time())
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="SomeUser: incoming",
            conversation_key=chan_key.upper(),
            sender_timestamp=now,
            received_at=now,
            outgoing=False,
        )
        assert msg_id is not None

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await resend_channel_message(msg_id, new_timestamp=False)

        assert exc_info.value.status_code == 400
        assert "outgoing" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_resend_dm_returns_400(self, test_db):
        """Resend of DM message fails."""
        mc = _make_mc(name="MyNode")
        pub_key = "dd" * 32

        now = int(time.time())
        msg_id = await MessageRepository.create(
            msg_type="PRIV",
            text="hello dm",
            conversation_key=pub_key,
            sender_timestamp=now,
            received_at=now,
            outgoing=True,
        )
        assert msg_id is not None

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await resend_channel_message(msg_id, new_timestamp=False)

        assert exc_info.value.status_code == 400
        assert "channel" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_resend_nonexistent_returns_404(self, test_db):
        """Resend of nonexistent message fails."""
        mc = _make_mc(name="MyNode")

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await resend_channel_message(999999, new_timestamp=False)

        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_resend_strips_sender_prefix(self, test_db):
        """Resend strips the sender prefix before sending to radio."""
        mc = _make_mc(name="MyNode")
        chan_key = "ee" * 16
        await ChannelRepository.upsert(key=chan_key, name="#strip")

        now = int(time.time()) - 5
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: hello world",
            conversation_key=chan_key.upper(),
            sender_timestamp=now,
            received_at=now,
            outgoing=True,
        )
        assert msg_id is not None

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
        ):
            await resend_channel_message(msg_id, new_timestamp=False)

        call_kwargs = mc.commands.send_chan_msg.await_args.kwargs
        assert call_kwargs["msg"] == "hello world"

    @pytest.mark.asyncio
    async def test_resend_new_timestamp_skips_window(self, test_db):
        """new_timestamp=True succeeds even when the 30s window has expired."""
        mc = _make_mc(name="MyNode")
        chan_key = "dd" * 16
        await ChannelRepository.upsert(key=chan_key, name="#old")

        old_ts = int(time.time()) - 60  # 60 seconds ago — outside byte-perfect window
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: old message",
            conversation_key=chan_key.upper(),
            sender_timestamp=old_ts,
            received_at=old_ts,
            outgoing=True,
        )
        assert msg_id is not None

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            result = await resend_channel_message(msg_id, new_timestamp=True)

        assert result.status == "ok"
        # Should return a NEW message id, not the original
        assert result.message_id != msg_id

    @pytest.mark.asyncio
    @pytest.mark.parametrize("same", [True, False])
    async def test_resend_as_new_only_from_the_radio_that_sent_it(self, test_db, same):
        """Othex: with one radio too. Its successor would say it under its own name."""
        mc = _make_mc(name="MyNode")
        mc.self_info["public_key"] = ("aa" if same else "bb") * 32
        chan_key = "dd" * 16
        await ChannelRepository.upsert(key=chan_key, name="#old")
        old_ts = int(time.time()) - 60
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: old message",
            conversation_key=chan_key.upper(),
            sender_timestamp=old_ts,
            received_at=old_ts,
            outgoing=True,
            sender_key="aa" * 32,
        )
        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            if same:
                result = await resend_channel_message(msg_id, new_timestamp=True)
                assert result.message_id != msg_id
                return
            with pytest.raises(HTTPException) as exc:
                await resend_channel_message(msg_id, new_timestamp=True)
        assert exc.value.status_code == 409
        mc.commands.send_chan_msg.assert_not_called()

    @pytest.mark.asyncio
    async def test_resend_new_timestamp_creates_new_message(self, test_db):
        """new_timestamp=True creates a new DB row with a different sender_timestamp."""
        mc = _make_mc(name="MyNode")
        chan_key = "dd" * 16
        await ChannelRepository.upsert(key=chan_key, name="#new")

        old_ts = int(time.time()) - 10
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: test",
            conversation_key=chan_key.upper(),
            sender_timestamp=old_ts,
            received_at=old_ts,
            outgoing=True,
        )
        assert msg_id is not None

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            result = await resend_channel_message(msg_id, new_timestamp=True)

        new_msg_id = result.message_id
        new_msg = await MessageRepository.get_by_id(new_msg_id)
        original_msg = await MessageRepository.get_by_id(msg_id)

        assert new_msg is not None
        assert original_msg is not None
        assert new_msg.sender_timestamp != original_msg.sender_timestamp
        assert new_msg.text == original_msg.text
        assert new_msg.outgoing is True

    @pytest.mark.asyncio
    async def test_resend_new_timestamp_broadcasts_message(self, test_db):
        """new_timestamp=True broadcasts the new message via WebSocket."""
        mc = _make_mc(name="MyNode")
        chan_key = "dd" * 16
        await ChannelRepository.upsert(key=chan_key, name="#broadcast")

        old_ts = int(time.time()) - 5
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: broadcast test",
            conversation_key=chan_key.upper(),
            sender_timestamp=old_ts,
            received_at=old_ts,
            outgoing=True,
        )
        assert msg_id is not None

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event") as mock_broadcast,
        ):
            result = await resend_channel_message(msg_id, new_timestamp=True)

        mock_broadcast.assert_called_once()
        event_type, event_data = mock_broadcast.call_args.args
        assert event_type == "message"
        assert event_data["id"] == result.message_id
        assert event_data["outgoing"] is True
        assert event_data["channel_name"] == "#broadcast"

    @pytest.mark.asyncio
    async def test_resend_byte_perfect_still_enforces_window(self, test_db):
        """Default (byte-perfect) resend still enforces the 30s window."""
        mc = _make_mc(name="MyNode")
        chan_key = "dd" * 16
        await ChannelRepository.upsert(key=chan_key, name="#window")

        old_ts = int(time.time()) - 60
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: expired",
            conversation_key=chan_key.upper(),
            sender_timestamp=old_ts,
            received_at=old_ts,
            outgoing=True,
        )
        assert msg_id is not None

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await resend_channel_message(msg_id, new_timestamp=False)

        assert exc_info.value.status_code == 400
        assert "expired" in exc_info.value.detail.lower()


class TestPathHashModeOverride:
    """Test per-channel path_hash_mode_override apply/restore behavior."""

    @pytest.mark.asyncio
    async def test_send_channel_msg_uses_phm_override(self, test_db):
        """Override is applied before send and baseline restored after."""
        mc = _make_mc(name="MyNode")
        mc.commands.set_path_hash_mode = AsyncMock(return_value=_make_radio_result())
        chan_key = "f1" * 16
        await ChannelRepository.upsert(key=chan_key, name="#phm")
        await ChannelRepository.update_path_hash_mode_override(chan_key, 2)

        radio_manager.path_hash_mode = 0
        radio_manager.path_hash_mode_supported = True

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="hello")
            )

        assert mc.commands.set_path_hash_mode.await_args_list == [call(2), call(0)]
        assert radio_manager.path_hash_mode == 0

    @pytest.mark.asyncio
    async def test_send_channel_msg_skips_phm_when_matching_baseline(self, test_db):
        """No set_path_hash_mode calls when override matches baseline."""
        mc = _make_mc(name="MyNode")
        mc.commands.set_path_hash_mode = AsyncMock()
        chan_key = "f2" * 16
        await ChannelRepository.upsert(key=chan_key, name="#same")
        await ChannelRepository.update_path_hash_mode_override(chan_key, 1)

        radio_manager.path_hash_mode = 1
        radio_manager.path_hash_mode_supported = True

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="hello")
            )

        mc.commands.set_path_hash_mode.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_send_channel_msg_skips_phm_when_unsupported(self, test_db):
        """No set_path_hash_mode calls when radio doesn't support it."""
        mc = _make_mc(name="MyNode")
        mc.commands.set_path_hash_mode = AsyncMock()
        chan_key = "f3" * 16
        await ChannelRepository.upsert(key=chan_key, name="#nosupport")
        await ChannelRepository.update_path_hash_mode_override(chan_key, 2)

        radio_manager.path_hash_mode = 0
        radio_manager.path_hash_mode_supported = False

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="hello")
            )

        mc.commands.set_path_hash_mode.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_send_channel_msg_aborts_on_phm_apply_error(self, test_db):
        """ERROR on apply aborts the send entirely."""
        mc = _make_mc(name="MyNode")
        mc.commands.set_path_hash_mode = AsyncMock(
            return_value=MagicMock(type=EventType.ERROR, payload="unsupported mode")
        )
        chan_key = "f4" * 16
        await ChannelRepository.upsert(key=chan_key, name="#fail")
        await ChannelRepository.update_path_hash_mode_override(chan_key, 2)

        radio_manager.path_hash_mode = 0
        radio_manager.path_hash_mode_supported = True

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            pytest.raises(HTTPException) as exc_info,
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="hello")
            )

        assert exc_info.value.status_code == 422
        assert "path hash mode" in exc_info.value.detail.lower()
        mc.commands.send_chan_msg.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_send_channel_msg_restores_scope_when_phm_apply_fails(self, test_db):
        """A flood-scope override that was applied must still be restored when the
        subsequent path-hash-mode apply fails. Regression: the scope apply and the
        PHM apply used to sit outside the try/finally, so a PHM error left the radio
        stuck on the temporary region scope for all later traffic."""
        mc = _make_mc(name="MyNode")
        # PHM apply (first call) errors -> raises; PHM restore (second call, in the
        # finally) succeeds so this test isolates the scope-restore behavior.
        mc.commands.set_path_hash_mode = AsyncMock(
            side_effect=[
                MagicMock(type=EventType.ERROR, payload="unsupported mode"),
                _make_radio_result(),
            ]
        )
        chan_key = "f6" * 16
        await ChannelRepository.upsert(key=chan_key, name="#both")
        await ChannelRepository.update_flood_scope_override(chan_key, "Esperance")
        await ChannelRepository.update_path_hash_mode_override(chan_key, 2)
        await AppSettingsRepository.update(flood_scope="Baseline")

        radio_manager.path_hash_mode = 0
        radio_manager.path_hash_mode_supported = True

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            pytest.raises(HTTPException) as exc_info,
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="hello")
            )

        assert exc_info.value.status_code == 422
        assert "path hash mode" in exc_info.value.detail.lower()
        # The send never happens...
        mc.commands.send_chan_msg.assert_not_awaited()
        # ...but the applied region scope is restored to the global baseline.
        assert mc.commands.set_flood_scope.await_args_list == [
            call("#Esperance"),
            call("#Baseline"),
        ]

    @pytest.mark.asyncio
    async def test_send_channel_msg_phm_restore_failure_broadcasts_error(self, test_db):
        """Message sends OK but restore failure after 3 attempts broadcasts an error."""
        mc = _make_mc(name="MyNode")
        mc.commands.set_path_hash_mode = AsyncMock(
            side_effect=[
                _make_radio_result(),  # apply succeeds
                MagicMock(type=EventType.ERROR, payload="fail 1"),
                MagicMock(type=EventType.ERROR, payload="fail 2"),
                MagicMock(type=EventType.ERROR, payload="fail 3"),
            ]
        )
        chan_key = "f5" * 16
        await ChannelRepository.upsert(key=chan_key, name="#restorefail")
        await ChannelRepository.update_path_hash_mode_override(chan_key, 2)

        radio_manager.path_hash_mode = 0
        radio_manager.path_hash_mode_supported = True

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch("app.routers.messages.broadcast_error") as mock_err,
        ):
            result = await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="hello")
            )

        assert result is not None  # message sent OK
        mock_err.assert_called_once()
        assert "path hash mode" in mock_err.call_args.args[0].lower()
        # 1 apply + 3 restore attempts = 4 calls total
        assert mc.commands.set_path_hash_mode.await_count == 4

    @pytest.mark.asyncio
    async def test_send_channel_msg_phm_restore_succeeds_on_second_attempt(self, test_db):
        """Restore retries and succeeds on the second attempt — no error broadcast."""
        mc = _make_mc(name="MyNode")
        mc.commands.set_path_hash_mode = AsyncMock(
            side_effect=[
                _make_radio_result(),  # apply succeeds
                MagicMock(type=EventType.ERROR, payload="transient"),  # restore attempt 1
                _make_radio_result(),  # restore attempt 2 succeeds
            ]
        )
        chan_key = "f6" * 16
        await ChannelRepository.upsert(key=chan_key, name="#retry")
        await ChannelRepository.update_path_hash_mode_override(chan_key, 2)

        radio_manager.path_hash_mode = 0
        radio_manager.path_hash_mode_supported = True

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch("app.routers.messages.broadcast_error") as mock_err,
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="hello")
            )

        mock_err.assert_not_called()
        assert radio_manager.path_hash_mode == 0  # restored to baseline
        # 1 apply + 2 restore attempts = 3 calls
        assert mc.commands.set_path_hash_mode.await_count == 3


class TestChannelEchoWatchdog:
    """Test the auto-resend echo watchdog for channel messages."""

    @pytest.fixture(autouse=True)
    def _skip_watchdog_delay(self, monkeypatch):
        monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_DELAY_SECONDS", 0)
        monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_GAP_SECONDS", 0)
        monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_BUSY_SECONDS", 0)

    async def _own_send(self, key_byte: str, age: int = 0) -> int:
        """A channel message we sent, with the auto-resend setting on."""
        await AppSettingsRepository.update(auto_resend_channel=True)
        chan_key = (key_byte * 16).upper()
        await ChannelRepository.upsert(key=chan_key, name="#retry")
        sent = int(time.time()) - age
        return await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: payload",
            conversation_key=chan_key,
            sender_timestamp=sent,
            received_at=sent,
            outgoing=True,
        )

    def _route(self, mc, scope=message_send_service.SCOPE_UNSET, region=None, ago=0):
        """Sent as the radio is now, or with ``region`` set for that one message."""
        now = onair.now(mc)
        on_air = now if region is None else (region, *now[1:])
        sent_at = (time.time() - ago, time.monotonic() - ago)
        return message_send_service._SendRoute(scope, on_air, sent_at=sent_at)

    async def _watch(self, msg_id: int, mc, route=None) -> None:
        with patch.object(radio_manager, "_meshcore", mc):
            await message_send_service._channel_echo_watchdog(
                message_id=msg_id,
                radio_manager=radio_manager,
                broadcast_fn=MagicMock(),
                error_broadcast_fn=MagicMock(),
                route=route or self._route(mc),
            )

    @pytest.mark.asyncio
    async def test_watchdog_sends_nothing_when_switched_off_before_the_first_try(self, test_db):
        msg_id = await self._own_send("c1")
        mc = _make_mc(name="MyNode")
        await AppSettingsRepository.update(auto_resend_channel=False)
        await self._watch(msg_id, mc)
        mc.commands.send_chan_msg.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("what", ["heard", "late", "switched off", "deleted", "off at the end"])
    async def test_watchdog_checks_again_after_the_radio_was_prepared(
        self, test_db, monkeypatch, what
    ):
        """Loading the channel takes time; what happens meanwhile still counts."""
        msg_id = await self._own_send("c2", age=27)
        mc = _make_mc(name="MyNode")
        real_time, loaded = time.time, mc.commands.set_channel.return_value

        async def set_channel(**_kw):
            if what == "heard":
                await MessageRepository.increment_ack_count(msg_id)
            elif what == "late":
                monkeypatch.setattr(message_send_service._time, "time", lambda: real_time() + 5)
            elif what == "switched off":
                await AppSettingsRepository.update(auto_resend_channel=False)
            elif what == "deleted":
                await MessageRepository.delete_by_id(msg_id)
            return loaded

        async def heard_nothing(message_id):
            """The last wait before the send; what is read there is read at one moment."""
            if what == "off at the end":
                await AppSettingsRepository.update(auto_resend_channel=False)

        mc.commands.set_channel = AsyncMock(side_effect=set_channel)
        monkeypatch.setattr(message_send_service, "_othex_refuse_if_heard", heard_nothing)
        route = self._route(mc, ago=27)
        await self._watch(msg_id, mc, route)
        mc.commands.set_channel.assert_awaited_once()
        mc.commands.send_chan_msg.assert_not_called()

    @pytest.mark.asyncio
    async def test_watchdog_stays_off_when_the_setting_was_off_in_between(self, test_db):
        """Switching it off stops the copies that wait, also when it is on again by then."""
        msg_id = await self._own_send("c4")
        mc = _make_mc(name="MyNode")
        before = self._route(mc)
        await AppSettingsRepository.update(auto_resend_channel=False)
        await AppSettingsRepository.update(auto_resend_channel=True)
        await self._watch(msg_id, mc, before)
        mc.commands.send_chan_msg.assert_not_called()
        await self._watch(msg_id, mc)  # a message sent after that has its copies
        assert mc.commands.send_chan_msg.await_count == 3

    @pytest.mark.asyncio
    @pytest.mark.parametrize("picked", ["Region", ""])
    async def test_watchdog_keeps_the_region_picked_for_the_message(self, test_db, picked):
        """A region (or none) picked for one send is used for its copies, and undone after."""
        msg_id = await self._own_send("c3")
        await AppSettingsRepository.update(flood_scope="Baseline")
        mc = _make_mc(name="MyNode")
        region = f"#{picked}" if picked else ""
        await self._watch(msg_id, mc, self._route(mc, picked, region))
        assert mc.commands.send_chan_msg.await_count == 3
        scopes = [c.args[0] for c in mc.commands.set_flood_scope.await_args_list]
        if picked:
            assert scopes == ["#Region", "#Baseline"] * 3
        else:
            assert scopes == ["", "#Baseline"] * 3

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "change",
        [
            "channel region",
            "channel path size",
            "region",
            "region, no answer",
            "path size",
            "path size, no answer",
            "another connection",
            "reconnected, the same values",
        ],
    )
    async def test_watchdog_stops_when_the_radio_would_send_it_differently(
        self, test_db, monkeypatch, change
    ):
        msg_id = await self._own_send("c4")
        key = ("c4" * 16).upper()
        mc = _make_mc(name="MyNode")
        mc.commands.set_path_hash_mode = AsyncMock(return_value=_make_radio_result())
        monkeypatch.setattr(radio_manager, "path_hash_mode", 0)
        monkeypatch.setattr(radio_manager, "path_hash_mode_supported", True)
        onair.note(mc, onair.PATH, 0)
        onair.note(mc, onair.REGION, "")
        route = self._route(mc)
        if change == "channel region":
            await ChannelRepository.update_flood_scope_override(key, "Elsewhere")
        elif change == "channel path size":
            await ChannelRepository.update_path_hash_mode_override(key, 2)
        elif change == "region":
            await set_radio_flood_scope(mc, "Elsewhere")
        elif change == "region, no answer":
            mc.commands.set_flood_scope = AsyncMock(return_value=None)
            await set_radio_flood_scope(mc, "")
        elif change == "path size":
            onair.note(mc, onair.PATH, 1)
        elif change == "path size, no answer":
            onair.writing(mc, onair.PATH)
        else:
            mc = _make_mc(name="MyNode")
            if change == "reconnected, the same values":
                onair.note(mc, onair.PATH, 0)
                onair.note(mc, onair.REGION, "")
        await self._watch(msg_id, mc, route)
        mc.commands.send_chan_msg.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_copy_when_the_first_send_was_not_certain_either(self, test_db):
        """The region was written without an answer before the first send. It may still
        arrive late, so nothing tells whether a copy goes out the same way."""
        msg_id = await self._own_send("c9")
        mc = _make_mc(name="MyNode")
        mc.commands.set_flood_scope = AsyncMock(
            return_value=MagicMock(type=EventType.ERROR, payload={"reason": "timeout"})
        )
        await set_radio_flood_scope(mc, "Region")
        await self._watch(msg_id, mc, self._route(mc))
        mc.commands.send_chan_msg.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("saved", ["", "Region"])
    @pytest.mark.parametrize("answer", ["none", "timeout", "lost", "refused"])
    async def test_a_region_not_confirmed_at_the_connect_does_not_stop_copies_for_good(
        self, test_db, monkeypatch, saved, answer
    ):
        """The next send on a plain channel writes the saved region again. A radio that
        refuses the command holds what it held before: nothing is uncertain then."""
        await AppSettingsRepository.update(auto_resend_channel=True, flood_scope=saved)
        error = MagicMock(type=EventType.ERROR)
        error.payload = {"error_code": 1} if answer == "refused" else {"reason": "timeout"}
        failure = {"none": None, "lost": ConnectionError("gone")}.get(answer, error)
        mc = _make_mc(name="MyNode")
        write = mc.commands.set_flood_scope = AsyncMock(side_effect=[failure])
        monkeypatch.setattr(radio_manager, "firmware_ver_code", None)
        try:
            await set_radio_flood_scope(mc, saved)
        except ConnectionError:
            pass
        assert onair.unsure(mc, onair.REGION) is (answer != "refused")

        write.side_effect = None
        write.return_value = _make_radio_result()
        await self._send_and_wait(mc, "dd")
        assert mc.commands.send_chan_msg.await_count == 4
        again = [c.args[0] for c in write.await_args_list][1:]
        assert again == ([] if answer == "refused" else [normalize_region_scope(saved)])

    @pytest.mark.asyncio
    async def test_a_plain_send_goes_out_when_the_region_is_still_not_confirmed(self, test_db):
        await AppSettingsRepository.update(auto_resend_channel=True, flood_scope="Region")
        mc = _make_mc(name="MyNode")
        mc.commands.set_flood_scope = AsyncMock(side_effect=ConnectionError("gone"))
        onair.writing(mc, onair.REGION)
        await self._send_and_wait(mc, "de")
        mc.commands.send_chan_msg.assert_awaited_once()  # and no copy: they may differ

        mc.commands.set_flood_scope = AsyncMock(return_value=_make_radio_result())
        await self._send_and_wait(mc, "df")  # the next message is not held back by it
        assert mc.commands.send_chan_msg.await_count == 5

    @pytest.mark.asyncio
    async def test_a_hopeless_copy_writes_nothing_to_the_radio(self, test_db):
        """Another connection, the same name and key: not even the region is set there."""
        msg_id = await self._own_send("e1")
        await AppSettingsRepository.update(flood_scope="Baseline")
        old, mc = _make_mc(name="MyNode"), _make_mc(name="MyNode")
        await self._watch(msg_id, mc, self._route(old, "Region", "#Region"))
        onair.writing(mc, onair.REGION)
        unsure = self._route(mc, "Region")
        await self._watch(msg_id, mc, unsure)
        for command in ("set_flood_scope", "set_channel", "send", "send_chan_msg"):
            getattr(mc.commands, command).assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("holds", ["no answer", "the old name", "the new name"])
    async def test_a_rename_without_an_answer(self, test_db, holds):
        """The radio may have the new name: no copy goes out under a name nobody is sure of."""
        msg_id = await self._own_send("e2")
        mc = _make_mc(name="MyNode")
        route = self._route(mc)
        onair.settings_written(mc)

        async def appstart():
            if holds == "no answer":
                return MagicMock(type=EventType.ERROR, payload={"reason": "timeout"})
            name = "Renamed" if holds == "the new name" else "MyNode"
            mc.self_info = {**mc.self_info, "name": name}
            return _make_radio_result()

        mc.commands.send_appstart = AsyncMock(side_effect=appstart)
        await self._watch(msg_id, mc, route)
        sent = 3 if holds == "the old name" else 0
        assert mc.commands.send_chan_msg.await_count == sent
        assert mc.commands.send_appstart.await_count == 1

    @pytest.mark.asyncio
    async def test_a_send_after_an_unsure_rename_is_stored_under_the_radios_name(self, test_db):
        await AppSettingsRepository.update(auto_resend_channel=False)
        mc = _make_mc(name="MyNode")
        onair.settings_written(mc)

        async def appstart():
            mc.self_info = {**mc.self_info, "name": "Renamed"}
            return _make_radio_result()

        mc.commands.send_appstart = AsyncMock(side_effect=appstart)
        await self._send_and_wait(mc, "e3")
        rows = await MessageRepository.get_all(conversation_key=("e3" * 16).upper())
        assert [m.text for m in rows] == ["Renamed: hello"]

    @pytest.mark.asyncio
    async def test_a_bot_switched_off_while_it_sends_still_puts_the_region_back(
        self, test_db, monkeypatch
    ):
        from app.othex.bot.engine import GatedRadio, SendBlocked
        from app.services.flood_scope import FORCE_UNSCOPED_FRAME

        key = ("e4" * 16).upper()
        await ChannelRepository.upsert(key=key, name="#bot")
        await ChannelRepository.update_flood_scope_override(key, "Region")
        monkeypatch.setattr(radio_manager, "firmware_ver_code", 12)
        mc, blocked, told = _make_mc(name="MyNode"), [], MagicMock()

        async def set_flood_scope(_scope):
            blocked.append(("disabled", "off"))
            return _make_radio_result()

        mc.commands.set_flood_scope = AsyncMock(side_effect=set_flood_scope)
        mc.commands.send = AsyncMock(return_value=_make_radio_result())
        with patch.object(radio_manager, "_meshcore", mc), pytest.raises(SendBlocked):
            await message_send_service.send_channel_message_to_channel(
                channel=await ChannelRepository.get_by_key(key),
                channel_key_upper=key,
                key_bytes=bytes.fromhex(key),
                text="pong",
                radio_manager=GatedRadio(radio_manager, lambda: blocked[0] if blocked else None),
                broadcast_fn=MagicMock(),
                error_broadcast_fn=told,
                now_fn=time.time,
                temp_radio_slot=0,
            )
        mc.commands.send_chan_msg.assert_not_called()
        assert mc.commands.send.await_args.args[0] == FORCE_UNSCOPED_FRAME
        told.assert_not_called()

    async def _bot_send(self, mc, key, check):
        from app.othex.bot.engine import GatedRadio

        radio = GatedRadio(radio_manager, check)
        with patch.object(radio_manager, "_meshcore", mc):
            try:
                await message_send_service.send_channel_message_to_channel(
                    channel=await ChannelRepository.get_by_key(key),
                    channel_key_upper=key,
                    key_bytes=bytes.fromhex(key),
                    text="pong",
                    radio_manager=radio,
                    broadcast_fn=MagicMock(),
                    error_broadcast_fn=MagicMock(),
                    now_fn=time.time,
                    temp_radio_slot=0,
                )
            except Exception as exc:  # noqa: BLE001 - what the bot gets to see
                return radio, exc
        return radio, None

    @pytest.mark.asyncio
    async def test_a_bot_switched_off_while_it_sends_puts_the_path_size_back(
        self, test_db, monkeypatch
    ):
        from app.othex.bot.engine import SendBlocked

        key = ("e7" * 16).upper()
        await ChannelRepository.upsert(key=key, name="#bot")
        await ChannelRepository.update_path_hash_mode_override(key, 2)
        monkeypatch.setattr(radio_manager, "path_hash_mode", 0)
        monkeypatch.setattr(radio_manager, "path_hash_mode_supported", True)
        mc, blocked = _make_mc(name="MyNode"), []

        async def set_path_hash_mode(_mode):
            blocked.append(("disabled", "off"))
            return _make_radio_result()

        mc.commands.set_path_hash_mode = AsyncMock(side_effect=set_path_hash_mode)
        _, exc = await self._bot_send(mc, key, lambda: blocked[0] if blocked else None)
        assert isinstance(exc, SendBlocked)
        assert [c.args[0] for c in mc.commands.set_path_hash_mode.await_args_list] == [2, 0]
        mc.commands.set_channel.assert_not_called()  # nothing else is written once it is off
        mc.commands.send_chan_msg.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["set_channel", "set_flood_scope", "add_contact"])
    async def test_a_blocked_bot_writes_nothing_to_the_radio(self, name):
        from app.othex.bot.engine import GatedRadio, SendBlocked

        mc = _make_mc(name="MyNode")
        with patch.object(radio_manager, "_meshcore", mc):
            async with GatedRadio(radio_manager, lambda: None).radio_operation("t") as handle:
                object.__setattr__(handle, "_check", lambda: ("disabled", "off"))
                with pytest.raises(SendBlocked):
                    await getattr(handle.commands, name)("x")
        getattr(mc.commands, name).assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("fails", ["name", "region", "message"])
    async def test_a_bot_send_was_tried_only_once_the_message_went_to_the_radio(
        self, test_db, monkeypatch, fails
    ):
        """Asking the radio for its name or setting its region sends nothing on air."""
        key = ("e8" * 16).upper()
        await ChannelRepository.upsert(key=key, name="#bot")
        monkeypatch.setattr(radio_manager, "firmware_ver_code", 12)
        mc = _make_mc(name="MyNode")
        no = MagicMock(type=EventType.ERROR, payload={"error_code": 2})
        if fails == "name":
            onair.settings_written(mc)
            mc.commands.send_appstart = AsyncMock(return_value=no)
        elif fails == "region":
            await AppSettingsRepository.update(flood_scope="West")
            await ChannelRepository.update_flood_scope_override(key, "*")
            mc.commands.set_flood_scope = AsyncMock(return_value=no)
            mc.commands.send = AsyncMock(return_value=no)
        else:
            mc.commands.send_chan_msg = AsyncMock(side_effect=ConnectionError("lost"))
        radio, exc = await self._bot_send(mc, key, lambda: None)
        assert exc is not None
        assert radio.tried is (fails == "message")

    @pytest.mark.asyncio
    async def test_a_send_waits_until_the_radio_says_its_name(self, test_db):
        mc = _make_mc(name="MyNode")
        onair.settings_written(mc)
        mc.commands.send_appstart = AsyncMock(
            return_value=MagicMock(type=EventType.ERROR, payload={"reason": "timeout"})
        )
        with pytest.raises(HTTPException) as refused:
            await self._send_and_wait(mc, "e5")
        assert refused.value.status_code == 502 and "was not sent" in refused.value.detail
        mc.commands.send_chan_msg.assert_not_called()
        assert await MessageRepository.get_all(conversation_key=("e5" * 16).upper()) == []

        msg_id = await self._own_send("e6")
        with patch.object(radio_manager, "_meshcore", mc), pytest.raises(HTTPException) as refused:
            await message_send_service.resend_channel_message_record(
                message=await MessageRepository.get_by_id(msg_id),
                channel=await ChannelRepository.get_by_key(("e6" * 16).upper()),
                new_timestamp=True,
                radio_manager=radio_manager,
                broadcast_fn=MagicMock(),
                error_broadcast_fn=MagicMock(),
                now_fn=time.time,
                temp_radio_slot=0,
            )
        assert refused.value.status_code == 502
        mc.commands.send_chan_msg.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bot", [False, True])
    @pytest.mark.parametrize("then", ["another radio", "the same radio, connected anew"])
    async def test_a_dm_retry_stays_with_the_radio_that_sent_it(self, test_db, bot, then):
        from app.othex.bot.engine import GatedRadio

        peer = "fa" * 32
        await _insert_contact(peer, "Alice")
        first, second = _make_mc(name="MyNode"), _make_mc(name="MyNode")
        first.self_info["public_key"] = "aa" * 32
        second.self_info["public_key"] = "bb" * 32 if then == "another radio" else "aa" * 32
        for mc in (first, second):
            mc.commands.send_msg.return_value = _make_radio_result(
                {"expected_ack": b"\x01\x02\x03\x04", "suggested_timeout": 10}
            )
        started = []

        async def swapped(_seconds):
            radio_manager._meshcore = second

        with (
            patch.object(message_send_service, "DM_SEND_MAX_ATTEMPTS", 3),
            patch.object(radio_manager, "_meshcore", first),
        ):
            await message_send_service.send_direct_message_to_contact(
                contact=await ContactRepository.get_by_key(peer),
                text="hello",
                radio_manager=GatedRadio(radio_manager, lambda: None) if bot else radio_manager,
                broadcast_fn=MagicMock(),
                track_pending_ack_fn=MagicMock(return_value=False),
                now_fn=time.time,
                retry_task_scheduler=started.append,
                retry_sleep_fn=swapped,
            )
            await started[0]
        first.commands.send_msg.assert_awaited_once()
        if then == "another radio":
            second.commands.add_contact.assert_not_called()
            second.commands.reset_path.assert_not_called()
            second.commands.send_msg.assert_not_called()
        else:
            assert second.commands.send_msg.await_count == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("waits", [3, 1000])
    async def test_a_dm_retry_waits_for_a_radio_that_starts_again(
        self, test_db, monkeypatch, waits
    ):
        """No try is lost to the start-up, but it does not wait forever."""
        peer = "fa" * 32
        await _insert_contact(peer, "Alice")
        mc = _make_mc(name="MyNode")
        mc.commands.send_msg.return_value = _make_radio_result(
            {"expected_ack": b"\x01\x02\x03\x04", "suggested_timeout": 10}
        )
        started, slept = [], []

        async def asleep(_seconds):
            slept.append(1)
            monkeypatch.setattr(radio_manager, "_setup_complete", len(slept) > waits)

        with (
            patch.object(message_send_service, "DM_SEND_MAX_ATTEMPTS", 3),
            patch.object(radio_manager, "_meshcore", mc),
        ):
            await message_send_service.send_direct_message_to_contact(
                contact=await ContactRepository.get_by_key(peer),
                text="hello",
                radio_manager=radio_runtime,
                broadcast_fn=MagicMock(),
                track_pending_ack_fn=MagicMock(return_value=False),
                now_fn=time.time,
                retry_task_scheduler=started.append,
                retry_sleep_fn=asleep,
            )
            await started[0]
        if waits == 3:
            assert mc.commands.send_msg.await_count == 3  # the first and both repeats
        else:
            assert mc.commands.send_msg.await_count == 1
            assert len(slept) == message_send_service.DM_RETRY_STARTING_WAITS + 1

    @pytest.mark.asyncio
    async def test_a_blocked_bot_writes_a_plain_region_only_to_put_it_back(self, monkeypatch):
        from app.othex.bot.engine import GatedRadio, SendBlocked

        monkeypatch.setattr(radio_manager, "firmware_ver_code", 12)
        mc, blocked = _make_mc(name="MyNode"), []
        gated = GatedRadio(radio_manager, lambda: blocked[0] if blocked else None)
        with patch.object(radio_manager, "_meshcore", mc):
            async with gated.radio_operation("t") as handle:
                blocked.append(("disabled", "off"))
                with pytest.raises(SendBlocked):
                    await handle.commands.send(FORCE_UNSCOPED_FRAME, [EventType.OK])
                mc.commands.send.assert_not_called()
                with onair.putting_back(handle):
                    await handle.commands.send(FORCE_UNSCOPED_FRAME, [EventType.OK])
                mc.commands.send.assert_awaited_once()
                with pytest.raises(SendBlocked):
                    await handle.commands.send(FORCE_UNSCOPED_FRAME, [EventType.OK])

    @pytest.mark.asyncio
    async def test_a_region_refused_after_a_plain_one_leaves_the_plain_one(self):
        mc = _make_mc()
        await set_radio_flood_scope(mc, "")
        plain = onair.now(mc)[0]
        mc.commands.set_flood_scope.return_value = MagicMock(
            type=EventType.ERROR, payload={"error_code": 2}
        )
        await set_radio_flood_scope(mc, "West")
        assert not onair.unsure(mc, onair.REGION)
        assert onair.now(mc)[0] == plain == ""

    async def _send_and_wait(self, mc, key):
        """The real send of a message on a plain channel, with its whole watchdog."""
        key = (key * 16).upper()
        await ChannelRepository.upsert(key=key, name="#plain")
        started = []
        real_create_task = asyncio.create_task

        def create_task(coro, **kw):
            started.append(real_create_task(coro, **kw))
            return started[-1]

        with (
            patch.object(radio_manager, "_meshcore", mc),
            patch.object(message_send_service.asyncio, "create_task", create_task),
        ):
            await message_send_service.send_channel_message_to_channel(
                channel=await ChannelRepository.get_by_key(key),
                channel_key_upper=key,
                key_bytes=bytes.fromhex(key),
                text="hello",
                radio_manager=radio_manager,
                broadcast_fn=MagicMock(),
                error_broadcast_fn=MagicMock(),
                now_fn=time.time,
                temp_radio_slot=0,
            )
            await asyncio.gather(*started)

    @pytest.mark.asyncio
    async def test_no_copy_once_the_analyzer_saw_the_message(self, test_db):
        """Its record can arrive while the radio is being prepared, after the last look."""
        from app.othex import meshheard

        msg_id = await self._own_send("ca")
        await meshheard.set_lookups_enabled(True)
        mc = _make_mc(name="MyNode")
        loaded = mc.commands.set_channel.return_value

        async def seen_meanwhile(_message_id):
            async with test_db.tx() as conn:
                await conn.execute(
                    "INSERT INTO othex_mesh_heard (message_id, packet_hash, sent_at, observers) "
                    "VALUES (?, 'aa', 1, 4)",
                    (msg_id,),
                )

        mc.commands.set_channel = AsyncMock(return_value=loaded)
        with patch.object(message_send_service, "_othex_refuse_if_heard", seen_meanwhile):
            await self._watch(msg_id, mc)
        mc.commands.set_channel.assert_awaited_once()
        mc.commands.send_chan_msg.assert_not_called()
        facts = await MessageRepository.echo_resend_facts(msg_id, analyzer=False)
        assert facts is not None and facts["analyzer"] == 0  # lookups off: they do not count

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answers", [True, False])
    async def test_a_bot_reply_gets_its_copies_through_the_bots_own_radio_handle(
        self, test_db, answers
    ):
        """The real send and the real watchdog, through the wrapper every bot send uses:
        each radio operation gets a new handle, the connection behind it is the same."""
        from app.othex.bot.engine import GatedRadio

        key = ("cb" * 16).upper()
        await ChannelRepository.upsert(key=key, name="#bot")
        await ChannelRepository.update_flood_scope_override(key, "Region")
        await AppSettingsRepository.update(auto_resend_channel=True)
        mc = _make_mc(name="MyNode")
        if not answers:
            error = MagicMock(type=EventType.ERROR, payload={"reason": "timeout"})
            ok = _make_radio_result()
            # the first restore fails three times, then the radio answers again
            mc.commands.set_flood_scope = AsyncMock(
                side_effect=[ok, error, error, error] + [ok] * 9
            )
        started = []
        real_create_task = asyncio.create_task

        def create_task(coro, **kw):
            started.append(real_create_task(coro, **kw))
            return started[-1]

        with (
            patch.object(radio_manager, "_meshcore", mc),
            patch.object(message_send_service.asyncio, "create_task", create_task),
        ):
            await message_send_service.send_channel_message_to_channel(
                channel=await ChannelRepository.get_by_key(key),
                channel_key_upper=key,
                key_bytes=bytes.fromhex(key),
                text="pong",
                radio_manager=GatedRadio(radio_manager, lambda: None),
                broadcast_fn=MagicMock(),
                error_broadcast_fn=MagicMock(),
                now_fn=time.time,
                temp_radio_slot=0,
            )
            await asyncio.gather(*started)
        calls = [c.kwargs for c in mc.commands.send_chan_msg.await_args_list]
        assert len(calls) == 4  # each copy sets and confirms the region of the channel again
        assert len({(c["msg"], c["timestamp"]) for c in calls}) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("what", ["region", "path size"])
    async def test_a_temporary_setting_without_an_answer_stops_the_send(
        self, test_db, monkeypatch, what
    ):
        key = ("cc" * 16).upper()
        await ChannelRepository.upsert(key=key, name="#retry")
        monkeypatch.setattr(radio_manager, "path_hash_mode", 0)
        monkeypatch.setattr(radio_manager, "path_hash_mode_supported", True)
        mc = _make_mc(name="MyNode")
        if what == "region":
            await ChannelRepository.update_flood_scope_override(key, "Region")
            command = mc.commands.set_flood_scope = AsyncMock(return_value=None)
        else:
            await ChannelRepository.update_path_hash_mode_override(key, 1)
            command = mc.commands.set_path_hash_mode = AsyncMock(return_value=None)
        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch("app.routers.messages.broadcast_error") as told,
        ):
            with pytest.raises(HTTPException) as err:
                await send_channel_message(SendChannelMessageRequest(channel_key=key, text="hello"))
        assert err.value.status_code == 422 and "no answer" in err.value.detail
        mc.commands.send_chan_msg.assert_not_called()
        assert command.await_count == 4  # the write, then three tries to undo it
        told.assert_called_once()
        assert "Sent to" not in str(told.call_args)  # nothing was

    async def _send_now(self, mc, monkeypatch, key, **more):
        """One real send; returns what the watchdog would be started with."""
        await ChannelRepository.upsert(key=key, name="#retry")
        await AppSettingsRepository.update(auto_resend_channel=True)
        watch = AsyncMock()
        with (
            patch.object(message_send_service, "_channel_echo_watchdog", watch),
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=key, text="hello", **more)
            )
        return watch.call_args.kwargs

    @pytest.mark.asyncio
    @pytest.mark.parametrize("before", [False, True])
    async def test_the_resend_is_decided_when_the_message_goes_out(self, test_db, before):
        """Switched on (or off) while the radio still answers: on is for the next message."""
        key = ("c7" * 16).upper()
        await ChannelRepository.upsert(key=key, name="#retry")
        await AppSettingsRepository.update(auto_resend_channel=before)
        mc = _make_mc(name="MyNode")

        async def switched_meanwhile(**_kw):
            await AppSettingsRepository.update(auto_resend_channel=not before)
            return _make_radio_result()

        mc.commands.send_chan_msg = AsyncMock(side_effect=switched_meanwhile)
        watch = AsyncMock()
        with (
            patch.object(message_send_service, "_channel_echo_watchdog", watch),
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            await send_channel_message(SendChannelMessageRequest(channel_key=key, text="hello"))
        assert watch.call_count == before  # when it was on, the watchdog sees it is off now
        if before:
            route = watch.call_args.kwargs["route"]
            assert route.switch_offs != AppSettingsRepository.auto_resend_switch_offs

    @pytest.mark.asyncio
    @pytest.mark.parametrize("before", [False, True])
    async def test_a_switch_while_the_radio_is_prepared_counts(self, test_db, before):
        """The channel is still being loaded: the message has not gone out yet."""
        key = ("c6" * 16).upper()
        await ChannelRepository.upsert(key=key, name="#retry")
        await AppSettingsRepository.update(auto_resend_channel=before)
        mc = _make_mc(name="MyNode")

        async def switched_meanwhile(*_a, **_kw):
            await AppSettingsRepository.update(auto_resend_channel=not before)
            return _make_radio_result()

        mc.commands.set_channel = AsyncMock(side_effect=switched_meanwhile)
        watch = AsyncMock()
        with (
            patch.object(message_send_service, "_channel_echo_watchdog", watch),
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            await send_channel_message(SendChannelMessageRequest(channel_key=key, text="hello"))
        mc.commands.set_channel.assert_awaited()
        assert watch.call_count == (not before)
        if not before:
            route = watch.call_args.kwargs["route"]
            assert route.switch_offs == AppSettingsRepository.auto_resend_switch_offs

    @pytest.mark.asyncio
    async def test_a_message_goes_out_when_the_resend_setting_is_not_read(
        self, test_db, monkeypatch
    ):
        key = ("c8" * 16).upper()
        await ChannelRepository.upsert(key=key, name="#retry")
        mc = _make_mc(name="MyNode")
        real_get = AppSettingsRepository.get
        looks = []

        async def get():
            import inspect

            if any(f.function == "_othex_auto_resend_on" for f in inspect.stack()):
                looks.append(1)
                raise RuntimeError("database is locked")
            return await real_get()

        monkeypatch.setattr(AppSettingsRepository, "get", get)
        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            sent = await send_channel_message(
                SendChannelMessageRequest(channel_key=key, text="hello")
            )
        assert looks and sent.text == "MyNode: hello"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("another_region_between", [False, True])
    async def test_copies_follow_the_region_the_radio_really_holds(
        self, test_db, monkeypatch, another_region_between
    ):
        """The radio still holds the region it got when it connected; the setting changed
        since. A send with a region of its own ends with the new one on the radio."""
        key = ("c6" * 16).upper()
        mc = _make_mc(name="MyNode")
        await set_radio_flood_scope(mc, "Old")
        await AppSettingsRepository.update(flood_scope="New")
        sent = await self._send_now(mc, monkeypatch, key)
        assert sent["route"].on_air[0] == "#Old"
        if another_region_between:
            await self._send_now(mc, monkeypatch, key, flood_scope_override="Region")
            assert onair.now(mc)[0] == "#New"
        mc.commands.send_chan_msg.reset_mock()
        await self._watch(sent["message_id"], mc, sent["route"])
        assert mc.commands.send_chan_msg.await_count == (0 if another_region_between else 3)

    @pytest.mark.asyncio
    async def test_a_picked_region_is_written_when_the_radio_holds_another(
        self, test_db, monkeypatch
    ):
        """The same as the setting, but not what this radio has."""
        mc = _make_mc(name="MyNode")
        await set_radio_flood_scope(mc, "Old")
        await AppSettingsRepository.update(flood_scope="New")
        key = ("c7" * 16).upper()
        sent = await self._send_now(mc, monkeypatch, key, flood_scope_override="New")
        assert sent["route"].on_air[0] == "#New"
        assert [c.args[0] for c in mc.commands.set_flood_scope.await_args_list][1:] == ["#New"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reported", [2, None])
    async def test_an_unconfirmed_path_size_is_asked_for_before_the_next_send(
        self, test_db, monkeypatch, reported
    ):
        monkeypatch.setattr(radio_manager, "path_hash_mode", 0)
        monkeypatch.setattr(radio_manager, "path_hash_mode_supported", True)
        mc = _make_mc(name="MyNode")
        mc.commands.set_path_hash_mode = AsyncMock(return_value=_make_radio_result())
        answer = MagicMock(type=EventType.DEVICE_INFO, payload={"path_hash_mode": reported})
        mc.commands.send_device_query = AsyncMock(return_value=answer)
        onair.writing(mc, onair.PATH)
        key = ("c8" * 16).upper()
        await ChannelRepository.upsert(key=key, name="#retry")
        await ChannelRepository.update_path_hash_mode_override(key, 0)
        if reported is None:  # nothing sure to put back afterwards: no size of its own
            with pytest.raises(HTTPException) as refused:
                await self._send_now(mc, monkeypatch, key)
            assert refused.value.status_code == 502
            mc.commands.set_path_hash_mode.assert_not_called()
            mc.commands.send_chan_msg.assert_not_called()
            await ChannelRepository.update_path_hash_mode_override(key, None)
            await self._send_now(mc, monkeypatch, key)  # without one it goes out
            mc.commands.send_chan_msg.assert_awaited_once()
            mc.commands.set_path_hash_mode.assert_not_called()
            return
        sent = await self._send_now(mc, monkeypatch, key)
        modes = [c.args[0] for c in mc.commands.set_path_hash_mode.await_args_list]
        assert sent["route"].on_air[1] == 0  # the channel's own size, whatever it was
        assert modes == [0, 2]
        assert radio_manager.path_hash_mode == 2

    @pytest.mark.asyncio
    async def test_a_send_hands_its_region_to_the_watchdog(self, test_db, monkeypatch):
        mc = _make_mc(name="MyNode")
        key = ("c5" * 16).upper()
        await ChannelRepository.upsert(key=key, name="#retry")
        await AppSettingsRepository.update(auto_resend_channel=True)
        watch = AsyncMock()
        monkeypatch.setattr(message_send_service, "_channel_echo_watchdog", watch)
        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            await send_channel_message(
                SendChannelMessageRequest(
                    channel_key=key, text="hello", flood_scope_override="Region"
                )
            )
        assert watch.call_args.kwargs["route"].scope_override == "Region"

    @pytest.mark.asyncio
    async def test_watchdog_tries_three_times_with_the_same_packet(self, test_db):
        msg_id = await self._own_send("d1")
        mc = _make_mc(name="MyNode")
        await self._watch(msg_id, mc)
        calls = [c.kwargs for c in mc.commands.send_chan_msg.await_args_list]
        assert len(calls) == 3
        assert len({(c["msg"], c["timestamp"]) for c in calls}) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("heard_after", [1, 2])
    async def test_watchdog_stops_once_a_copy_is_heard(self, test_db, heard_after):
        msg_id = await self._own_send("d2")
        mc = _make_mc(name="MyNode")
        ok = mc.commands.send_chan_msg.return_value

        async def send(**_kw):
            if mc.commands.send_chan_msg.await_count == heard_after:
                await MessageRepository.increment_ack_count(msg_id)
            return ok

        mc.commands.send_chan_msg.side_effect = send
        await self._watch(msg_id, mc)
        assert mc.commands.send_chan_msg.await_count == heard_after

    @pytest.mark.asyncio
    async def test_watchdog_stops_when_the_setting_is_switched_off(self, test_db):
        msg_id = await self._own_send("d3")
        mc = _make_mc(name="MyNode")
        ok = mc.commands.send_chan_msg.return_value

        async def send(**_kw):
            await AppSettingsRepository.update(auto_resend_channel=False)
            return ok

        mc.commands.send_chan_msg.side_effect = send
        await self._watch(msg_id, mc)
        assert mc.commands.send_chan_msg.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("clock", ["time", "monotonic"])
    async def test_watchdog_stops_when_the_resend_window_ends(self, test_db, monkeypatch, clock):
        msg_id = await self._own_send("d4")
        mc = _make_mc(name="MyNode")
        gaps = []
        real_time = getattr(time, clock)

        async def sleep(seconds):
            gaps.append(seconds)
            if len(gaps) == 3:  # the start delay, then the gaps after try 1 and try 2
                monkeypatch.setattr(message_send_service._time, clock, lambda: real_time() + 31)

        monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_GAP_SECONDS", 4.0)
        monkeypatch.setattr(message_send_service.asyncio, "sleep", sleep)
        await self._watch(msg_id, mc)
        assert gaps == [0, 4.0, 8.0]
        assert mc.commands.send_chan_msg.await_count == 2

    @pytest.mark.asyncio
    async def test_watchdog_waits_for_a_busy_radio(self, test_db, monkeypatch):
        """A radio in use does not cost a try: all three still go out afterwards."""
        msg_id = await self._own_send("d5")
        mc = _make_mc(name="MyNode")
        if radio_manager._operation_lock is None:
            radio_manager._operation_lock = asyncio.Lock()
        lock = radio_manager._operation_lock
        await lock.acquire()
        waits = []

        async def sleep(seconds):
            waits.append(seconds)
            if waits.count(1.0) == 4 and lock.locked():
                lock.release()

        monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_BUSY_SECONDS", 1.0)
        monkeypatch.setattr(message_send_service.asyncio, "sleep", sleep)
        try:
            await self._watch(msg_id, mc)
        finally:
            if lock.locked():
                lock.release()
        assert waits.count(1.0) == 4
        assert mc.commands.send_chan_msg.await_count == 3

    @pytest.mark.asyncio
    async def test_watchdog_skips_when_echo_already_received(self, test_db):
        """Watchdog sees acked > 0 and returns without resending."""
        chan_key = "e1" * 16
        await AppSettingsRepository.update(auto_resend_channel=True)
        await ChannelRepository.upsert(key=chan_key, name="#echo")

        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: hello",
            conversation_key=chan_key.upper(),
            sender_timestamp=int(time.time()),
            received_at=int(time.time()),
            outgoing=True,
        )
        await MessageRepository.increment_ack_count(msg_id)

        mc = _make_mc(name="MyNode")

        await self._watch(msg_id, mc)

        # No radio operation attempted
        mc.commands.send_chan_msg.assert_not_called()

    @pytest.mark.asyncio
    async def test_watchdog_skips_when_outside_resend_window(self, test_db):
        """Watchdog skips resend when message went out more than 30 seconds ago, also when
        its own time is later (another one with the same text had that second)."""
        chan_key = "e2" * 16
        await AppSettingsRepository.update(auto_resend_channel=True)
        await ChannelRepository.upsert(key=chan_key, name="#stale")

        old_ts = int(time.time()) - 31
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: old",
            conversation_key=chan_key.upper(),
            sender_timestamp=old_ts + 9,
            received_at=old_ts,
            outgoing=True,
        )

        mc = _make_mc(name="MyNode")

        await self._watch(msg_id, mc, self._route(mc, ago=31))

        mc.commands.send_chan_msg.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_resend_window_starts_when_the_message_goes_out(self, test_db):
        """The radio took 40 s to get ready: there are still 30 s for the copies."""
        msg_id = await self._own_send("d6", age=40)
        mc = _make_mc(name="MyNode")
        with patch.object(message_send_service.logger, "info") as said:
            await self._watch(msg_id, mc, self._route(mc, ago=2))
        assert mc.commands.send_chan_msg.await_count == 3
        waited = [c.args[2] for c in said.call_args_list if "byte-perfect" in c.args[0]]
        assert len(waited) == 3 and set(waited) <= {2, 3}  # not the 40 s of its own time

    @pytest.mark.asyncio
    async def test_watchdog_resends_when_no_echo(self, test_db):
        """Watchdog resends byte-perfect when no echo has arrived."""
        chan_key = "e3" * 16
        await AppSettingsRepository.update(auto_resend_channel=True)
        await ChannelRepository.upsert(key=chan_key, name="#resend")

        now = int(time.time())
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: payload",
            conversation_key=chan_key.upper(),
            sender_timestamp=now,
            received_at=now,
            outgoing=True,
        )

        mc = _make_mc(name="MyNode")

        await self._watch(msg_id, mc)

        assert mc.commands.send_chan_msg.await_count == 3
        call_kwargs = mc.commands.send_chan_msg.await_args.kwargs
        assert call_kwargs["msg"] == "payload"  # sender prefix stripped
        assert call_kwargs["timestamp"] == now.to_bytes(4, "little")

    @pytest.mark.asyncio
    async def test_watchdog_handles_radio_busy_gracefully(self, test_db):
        """RadioOperationBusyError is caught — no exception propagates."""

        chan_key = "e4" * 16
        await AppSettingsRepository.update(auto_resend_channel=True)
        await ChannelRepository.upsert(key=chan_key, name="#busy")

        now = int(time.time())
        msg_id = await MessageRepository.create(
            msg_type="CHAN",
            text="MyNode: busy test",
            conversation_key=chan_key.upper(),
            sender_timestamp=now,
            received_at=now,
            outgoing=True,
        )

        mc = _make_mc(name="MyNode")
        radio_manager._meshcore = mc
        # Lock the radio so the non-blocking acquire raises RadioOperationBusyError
        if radio_manager._operation_lock is None:
            radio_manager._operation_lock = asyncio.Lock()
        await radio_manager._operation_lock.acquire()

        try:
            # Should not raise — RadioOperationBusyError is caught internally
            await self._watch(msg_id, mc)
        finally:
            radio_manager._operation_lock.release()

        mc.commands.send_chan_msg.assert_not_called()

    @pytest.mark.asyncio
    async def test_watchdog_skips_deleted_message(self, test_db):
        """Watchdog exits cleanly if the message was deleted before it wakes."""
        # Use a message_id that doesn't exist
        mc = _make_mc(name="MyNode")
        await AppSettingsRepository.update(auto_resend_channel=True)
        await self._watch(999999, mc)

        mc.commands.send_chan_msg.assert_not_called()


class TestRadioExceptionMidSend:
    """Test that radio exceptions during send don't leave orphaned DB state."""

    @pytest.mark.asyncio
    async def test_dm_send_radio_exception_no_orphan_message(self, test_db):
        """When mc.commands.send_msg() raises, no message should be stored in DB."""
        mc = _make_mc()
        pub_key = "ab" * 32
        await _insert_contact(pub_key, "Alice")

        # Make the radio command raise (simulates serial timeout / connection drop)
        mc.commands.send_msg = AsyncMock(side_effect=ConnectionError("Serial port disconnected"))

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
        ):
            with pytest.raises(ConnectionError):
                await send_direct_message(
                    SendDirectMessageRequest(destination=pub_key, text="This will fail")
                )

        # No message should be stored — the exception prevented reaching MessageRepository.create
        messages = await MessageRepository.get_all(
            msg_type="PRIV", conversation_key=pub_key, limit=10
        )
        assert len(messages) == 0

    @pytest.mark.asyncio
    async def test_dm_send_no_radio_response_returns_408_without_storing_message(self, test_db):
        """When mc.commands.send_msg() returns None, report unknown outcome and store nothing."""
        mc = _make_mc()
        pub_key = "ac" * 32
        await _insert_contact(pub_key, "Alice")

        mc.commands.send_msg = AsyncMock(return_value=None)

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await send_direct_message(
                SendDirectMessageRequest(destination=pub_key, text="Did this send?")
            )

        assert exc_info.value.status_code == 408
        assert exc_info.value.detail == NO_RADIO_RESPONSE_AFTER_SEND_DETAIL

        messages = await MessageRepository.get_all(
            msg_type="PRIV", conversation_key=pub_key, limit=10
        )
        assert len(messages) == 0

    @pytest.mark.asyncio
    async def test_channel_send_no_radio_response_returns_408_without_storing_message(
        self, test_db
    ):
        """When mc.commands.send_chan_msg() returns None, report unknown outcome and store nothing."""
        mc = _make_mc(name="TestNode")
        chan_key = "ad" * 16
        await ChannelRepository.upsert(key=chan_key, name="#unknown-outcome")

        mc.commands.send_chan_msg = AsyncMock(return_value=None)

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="Did this send?")
            )

        assert exc_info.value.status_code == 408
        assert exc_info.value.detail == NO_RADIO_RESPONSE_AFTER_SEND_DETAIL

        messages = await MessageRepository.get_all(
            msg_type="CHAN", conversation_key=chan_key.upper(), limit=10
        )
        assert len(messages) == 0

    @pytest.mark.asyncio
    async def test_channel_send_radio_exception_no_orphan_message(self, test_db):
        """When mc.commands.send_chan_msg() raises, no message should be stored in DB."""
        from app.repository import ChannelRepository

        mc = _make_mc(name="TestNode")
        chan_key = "ab" * 16
        await ChannelRepository.upsert(key=chan_key, name="#test")

        mc.commands.send_chan_msg = AsyncMock(
            side_effect=ConnectionError("Serial port disconnected")
        )

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
        ):
            with pytest.raises(ConnectionError):
                await send_channel_message(
                    SendChannelMessageRequest(channel_key=chan_key, text="This will fail")
                )

        messages = await MessageRepository.get_all(
            msg_type="CHAN", conversation_key=chan_key.upper(), limit=10
        )
        assert len(messages) == 0

    @pytest.mark.asyncio
    async def test_channel_send_set_channel_exception_no_orphan(self, test_db):
        """When mc.commands.set_channel() raises, send is not attempted and no message stored."""
        from app.repository import ChannelRepository

        mc = _make_mc(name="TestNode")
        chan_key = "cd" * 16
        await ChannelRepository.upsert(key=chan_key, name="#broken")

        mc.commands.set_channel = AsyncMock(side_effect=TimeoutError("Radio not responding"))

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
        ):
            with pytest.raises(TimeoutError):
                await send_channel_message(
                    SendChannelMessageRequest(channel_key=chan_key, text="Never sent")
                )

        # send_chan_msg should never have been called
        mc.commands.send_chan_msg.assert_not_called()

        messages = await MessageRepository.get_all(
            msg_type="CHAN", conversation_key=chan_key.upper(), limit=10
        )
        assert len(messages) == 0

    @pytest.mark.asyncio
    async def test_channel_send_set_channel_exception_invalidates_evicted_cached_slot(
        self, test_db
    ):
        """Eviction-path configure exceptions drop the stale cached slot owner."""
        from app.repository import ChannelRepository

        mc = _make_mc(name="TestNode")
        chan_key_a = "de" * 16
        chan_key_b = "ef" * 16
        await ChannelRepository.upsert(key=chan_key_a, name="#alpha")
        await ChannelRepository.upsert(key=chan_key_b, name="#bravo")

        radio_manager.max_channels = 1
        radio_manager._connection_info = "Serial: /dev/ttyUSB0"
        radio_manager.note_channel_slot_loaded(chan_key_a, 0)

        mc.commands.set_channel = AsyncMock(side_effect=TimeoutError("Radio not responding"))

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
        ):
            with pytest.raises(TimeoutError):
                await send_channel_message(
                    SendChannelMessageRequest(channel_key=chan_key_b, text="Never sent")
                )

        assert radio_manager.get_cached_channel_slot(chan_key_a) is None
        assert radio_manager.get_cached_channel_slot(chan_key_b) is None
        mc.commands.send_chan_msg.assert_not_called()

    @pytest.mark.asyncio
    async def test_channel_send_set_channel_error_invalidates_evicted_cached_slot(self, test_db):
        """Eviction-path configure error results also drop the stale cached slot owner."""
        mc = _make_mc(name="TestNode")
        chan_key_a = "fa" * 16
        chan_key_b = "fb" * 16
        await ChannelRepository.upsert(key=chan_key_a, name="#alpha")
        await ChannelRepository.upsert(key=chan_key_b, name="#bravo")

        radio_manager.max_channels = 1
        radio_manager._connection_info = "Serial: /dev/ttyUSB0"
        radio_manager.note_channel_slot_loaded(chan_key_a, 0)

        mc.commands.set_channel = AsyncMock(
            return_value=MagicMock(type=EventType.ERROR, payload="radio busy")
        )

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key_b, text="Never sent")
            )

        assert exc_info.value.status_code == 422
        assert radio_manager.get_cached_channel_slot(chan_key_a) is None
        assert radio_manager.get_cached_channel_slot(chan_key_b) is None
        mc.commands.send_chan_msg.assert_not_called()


class TestConcurrentChannelSends:
    """Test that concurrent channel sends are serialized by the radio operation lock.

    The send_channel_message endpoint uses set_channel (slot 0) then send_chan_msg.
    Concurrent sends must be serialized so two messages don't clobber the same
    temporary radio slot.
    """

    @pytest.mark.asyncio
    async def test_concurrent_sends_to_different_channels_both_succeed(self, test_db):
        """Two concurrent send_channel_message calls to different channels
        should both succeed — the radio_operation lock serializes them."""
        mc = _make_mc(name="TestNode")
        chan_key_a = "aa" * 16
        chan_key_b = "bb" * 16
        await ChannelRepository.upsert(key=chan_key_a, name="#alpha")
        await ChannelRepository.upsert(key=chan_key_b, name="#bravo")

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            results = await asyncio.gather(
                send_channel_message(
                    SendChannelMessageRequest(channel_key=chan_key_a, text="Hello alpha")
                ),
                send_channel_message(
                    SendChannelMessageRequest(channel_key=chan_key_b, text="Hello bravo")
                ),
            )

        # Both should have returned Message objects with distinct IDs
        assert results[0].id != results[1].id
        assert results[0].conversation_key == chan_key_a.upper()
        assert results[1].conversation_key == chan_key_b.upper()

        # set_channel should have been called twice (once per send, serialized)
        assert mc.commands.set_channel.await_count == 2

        # send_chan_msg should have been called twice
        assert mc.commands.send_chan_msg.await_count == 2

        # Both messages should be in DB
        msgs_a = await MessageRepository.get_all(
            msg_type="CHAN", conversation_key=chan_key_a.upper(), limit=10
        )
        msgs_b = await MessageRepository.get_all(
            msg_type="CHAN", conversation_key=chan_key_b.upper(), limit=10
        )
        assert len(msgs_a) == 1
        assert len(msgs_b) == 1

    @pytest.mark.asyncio
    async def test_concurrent_sends_to_same_channel_both_succeed(self, test_db):
        """Two concurrent sends to the same channel should both succeed
        with distinct timestamps (serialized, no slot clobber)."""
        mc = _make_mc(name="TestNode")
        chan_key = "cc" * 16
        await ChannelRepository.upsert(key=chan_key, name="#charlie")

        call_count = 0

        # Mock time to return incrementing seconds so the two messages
        # get distinct sender_timestamps (avoiding same-second collision).
        original_time = time.time

        def advancing_time():
            nonlocal call_count
            call_count += 1
            return original_time() + call_count

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch("app.routers.messages.time") as mock_time,
        ):
            mock_time.time = advancing_time
            results = await asyncio.gather(
                send_channel_message(
                    SendChannelMessageRequest(channel_key=chan_key, text="Message one")
                ),
                send_channel_message(
                    SendChannelMessageRequest(channel_key=chan_key, text="Message two")
                ),
            )

        assert results[0].id != results[1].id
        texts = {results[0].text, results[1].text}
        assert "TestNode: Message one" in texts
        assert "TestNode: Message two" in texts

        msgs = await MessageRepository.get_all(
            msg_type="CHAN", conversation_key=chan_key.upper(), limit=10
        )
        assert len(msgs) == 2


class TestChannelSendLockScope:
    """Channel send should persist the outgoing row while the radio lock is held."""

    @pytest.mark.asyncio
    async def test_channel_message_row_created_inside_radio_lock(self, test_db):
        mc = _make_mc(name="TestNode")
        chan_key = "de" * 16
        await ChannelRepository.upsert(key=chan_key, name="#lockscope")

        observed_lock_states: list[bool] = []
        original_create = MessageRepository.create

        async def _assert_lock_then_create(*args, **kwargs):
            observed_lock_states.append(bool(radio_manager._operation_lock.locked()))
            return await original_create(*args, **kwargs)

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch(
                "app.services.message_send.MessageRepository.create",
                side_effect=_assert_lock_then_create,
            ),
        ):
            await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="Lock scope test")
            )

        assert observed_lock_states == [True]

    @pytest.mark.asyncio
    async def test_channel_self_observation_during_send_reconciles_to_reserved_outgoing_row(
        self, test_db
    ):
        """A self-observation that arrives during send should update the reserved outgoing row."""
        from app.services.messages import create_fallback_channel_message

        mc = _make_mc(name="TestNode")
        chan_key = "ef" * 16
        await ChannelRepository.upsert(key=chan_key, name="#race")

        broadcasts = []

        def capture_broadcast(event_type, data, *args, **kwargs):
            broadcasts.append({"type": event_type, "data": data})

        async def send_with_self_observation(*args, **kwargs):
            timestamp_bytes = kwargs["timestamp"]
            sender_timestamp = int.from_bytes(timestamp_bytes, "little")
            await create_fallback_channel_message(
                conversation_key=chan_key.upper(),
                message_text="Hello race",
                sender_timestamp=sender_timestamp,
                received_at=int(time.time()),
                path="a1b2",
                path_len=2,
                txt_type=0,
                sender_name="TestNode",
                channel_name="#race",
                broadcast_fn=capture_broadcast,
            )
            return _make_radio_result()

        mc.commands.send_chan_msg = AsyncMock(side_effect=send_with_self_observation)

        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event", side_effect=capture_broadcast),
        ):
            message = await send_channel_message(
                SendChannelMessageRequest(channel_key=chan_key, text="Hello race")
            )

        assert message.outgoing is True
        assert message.acked == 1
        assert message.paths is not None
        assert len(message.paths) == 1
        assert message.paths[0].path == "a1b2"

        stored = await MessageRepository.get_all(
            msg_type="CHAN", conversation_key=chan_key.upper(), limit=10
        )
        assert len(stored) == 1
        assert stored[0].outgoing is True
        assert stored[0].acked == 1

        message_events = [entry for entry in broadcasts if entry["type"] == "message"]
        ack_events = [entry for entry in broadcasts if entry["type"] == "message_acked"]
        assert len(message_events) == 1
        assert len(ack_events) == 1


class TestOthexDmRouteSentOn:
    """Othex 1.2.0: the stats record the route the radio sent the DM on."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("add_ok", "on_radio", "hops"),
        [
            (True, {"out_path": "cc", "out_path_len": 1}, 2),  # took ours: our 2 hops
            (False, {"out_path": "cc", "out_path_len": 1}, 1),  # kept its own 1-hop route
            (False, None, None),  # its route is not known
        ],
    )
    async def test_route_is_the_one_the_radio_used(self, test_db, add_ok, on_radio, hops):
        from app.path_utils import normalize_contact_route

        mc = _make_mc()
        pub_key = "d4" * 32
        await _insert_contact(
            pub_key, "Harbor Hill", direct_path="aabb", direct_path_len=2, direct_path_hash_mode=0
        )
        if not add_ok:
            mc.commands.add_contact = AsyncMock(
                return_value=MagicMock(type=EventType.ERROR, payload={"error": "table full"})
            )
        if on_radio is not None:
            mc.get_contact_by_key_prefix = MagicMock(
                return_value={"public_key": pub_key, "out_path_hash_mode": 0, **on_radio}
            )
        mc.commands.send_msg = AsyncMock(
            return_value=_make_radio_result(
                {"type": 0, "expected_ack": bytes.fromhex("a1b2c3d4"), "suggested_timeout": 1000}
            )
        )
        seen: list[dict | None] = []
        with (
            patch("app.routers.messages.radio_manager.require_connected", return_value=mc),
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
            patch.object(
                message_send_service,
                "_othex_note_dm_route",
                side_effect=lambda _mid, sent_to, _result: seen.append(sent_to),
            ),
        ):
            await send_direct_message(SendDirectMessageRequest(destination=pub_key, text="Hello"))

        (sent_to,) = seen
        assert sent_to is not None and sent_to["public_key"] == pub_key
        _, got, _ = normalize_contact_route(
            sent_to.get("out_path"), sent_to.get("out_path_len"), sent_to.get("out_path_hash_mode")
        )
        assert (got if got >= 0 else None) == hops


class TestTooLongForTheRadio:
    """The radio puts its name in front and cuts what does not fit without a word."""

    @pytest.fixture(autouse=True)
    def _started(self, monkeypatch):
        monkeypatch.setattr(radio_manager, "_setup_complete", True)

    @pytest.mark.asyncio
    async def test_a_direct_message_that_would_be_cut_is_refused(self, test_db):
        peer = "fa" * 32
        await _insert_contact(peer, "Alice")
        mc = _make_mc(name="Node")
        fits, longer = "é" * 78, "é" * 78 + "s"  # 156 and 157 bytes
        with patch.object(radio_manager, "_meshcore", mc):
            with pytest.raises(HTTPException) as exc:
                await send_direct_message(SendDirectMessageRequest(destination=peer, text=longer))
            assert exc.value.status_code == 422 and "1 byte too long" in exc.value.detail
            mc.commands.send_msg.assert_not_called()
            assert await MessageRepository.get_all(limit=5) == []

            await send_direct_message(SendDirectMessageRequest(destination=peer, text=fits))
            assert mc.commands.send_msg.await_count == 1

            from_a_bot = SendDirectMessageRequest(destination=peer, text=longer)
            from_a_bot._may_be_cut = True  # as before: the radio cuts it
            await send_direct_message(from_a_bot)
            assert mc.commands.send_msg.await_count == 2

    @pytest.mark.asyncio
    async def test_a_message_that_would_be_cut_is_refused(self, test_db):
        key = "D1" * 16
        await ChannelRepository.upsert(key=key, name="#long")
        text = "é" * 76  # 152 bytes: with "Node: " 158, with a longer name too much
        request = SendChannelMessageRequest(channel_key=key, text=text)
        fits, longer = _make_mc(name="Node"), _make_mc(name="Node on the hill")
        with patch.object(radio_manager, "_meshcore", longer):
            with pytest.raises(HTTPException) as exc:
                await send_channel_message(request)
        assert exc.value.status_code == 422 and "10 bytes too long" in exc.value.detail
        longer.commands.send_chan_msg.assert_not_called()
        assert await MessageRepository.get_all(limit=5) == []

        with patch.object(radio_manager, "_meshcore", fits):
            sent = await send_channel_message(request)
        fits.commands.send_chan_msg.assert_awaited_once()

        with patch.object(radio_manager, "_meshcore", longer):  # renamed since
            with pytest.raises(HTTPException) as exc:
                await resend_channel_message(sent.id, new_timestamp=True)
        assert exc.value.status_code == 422
        longer.commands.send_chan_msg.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_python_code_bot_is_cut_as_before(self, test_db):
        from app.fanout.bot_exec import process_bot_response

        key = "D2" * 16
        await ChannelRepository.upsert(key=key, name="#long")
        mc = _make_mc(name="Node")
        with patch.object(radio_manager, "_meshcore", mc):
            await process_bot_response("x" * 300, False, "", key)
        mc.commands.send_chan_msg.assert_awaited_once()
        (stored,) = await MessageRepository.get_all(limit=5)
        with patch.object(radio_manager, "_meshcore", mc):  # cut again, as before
            await resend_channel_message(stored.id, new_timestamp=True)
        assert mc.commands.send_chan_msg.await_count == 2

    @pytest.mark.asyncio
    async def test_a_cut_message_of_a_nameless_radio_can_be_sent_again(self, test_db):
        """Such a radio still puts ": " in front: 159 bytes were cut the first time too."""
        key = "D2" * 16
        await ChannelRepository.upsert(key=key, name="#long")
        now = int(time.time())
        first = await MessageRepository.create(
            msg_type="CHAN",
            text="x" * 159,
            conversation_key=key,
            sender_timestamp=now - 5,
            received_at=now - 5,
            outgoing=True,
        )
        mc = _make_mc(name="")
        mc.commands.send_chan_msg = AsyncMock(return_value=_make_radio_result())
        with (
            patch.object(radio_manager, "_meshcore", mc),
            patch("app.routers.messages.broadcast_event"),
        ):
            await resend_channel_message(first, new_timestamp=True)
        mc.commands.send_chan_msg.assert_awaited_once()
