"""Othex alerts: per-device Web Push rules for DMs, mentions and channels."""

from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI

from app.othex import push_alerts
from app.push import manager as push_manager_module
from app.push.manager import PushManager
from app.repository import push_subscriptions as push_subs_repo

MY_NAME = "⚡️Rowan"
CHANNEL_KEY = "a" * 32
DM_KEY = "b" * 64
ROOM_KEY = "c" * 64


def chan(text="Alice: hello", sender="Alice", **extra):
    data = {
        "type": "CHAN",
        "conversation_key": CHANNEL_KEY,
        "text": text,
        "sender_name": sender,
        "channel_name": "#test",
        "outgoing": False,
    }
    data.update(extra)
    return data


def dm(text="hi there", key=DM_KEY, **extra):
    data = {
        "type": "PRIV",
        "conversation_key": key,
        "text": text,
        "sender_name": "Bob",
        "outgoing": False,
    }
    data.update(extra)
    return data


# ------------------------------------------------------------------ pure rules


def test_mentions_match_full_name_and_name_without_emoji():
    assert push_alerts.mentions_me("Alice: @[⚡️Rowan] ping", MY_NAME)
    assert push_alerts.mentions_me("Alice: @[rowan] ping", MY_NAME)
    assert not push_alerts.mentions_me("Alice: @[Rowan Two] ping", MY_NAME)
    assert not push_alerts.mentions_me("Alice: Rowan ping", MY_NAME)
    assert not push_alerts.mentions_me("@[Rowan]", None)
    # the bracket must close the mention: "@[Rowan]West]" names someone else
    assert not push_alerts.mentions_me("Alice: @[Rowan]West] hi", MY_NAME)
    assert push_alerts.mentions_me("Alice: @[Rowan], hi", MY_NAME)
    assert push_alerts.mentions_me("Alice: hi @[Rowan]", MY_NAME)
    assert not push_alerts.mentions_me(None, MY_NAME)


def test_classify_kinds():
    assert push_alerts.classify(chan(), MY_NAME) == "channel"
    assert push_alerts.classify(chan("Alice: @[Rowan] hi"), MY_NAME) == "mention"
    assert push_alerts.classify(dm(), MY_NAME) == "dm"
    assert push_alerts.classify(dm(), MY_NAME, is_room=True) == "room"
    assert push_alerts.classify(dm("@[⚡️Rowan] look"), MY_NAME, is_room=True) == "mention"


def test_classify_skips_our_own_messages():
    assert push_alerts.classify(chan(outgoing=True), MY_NAME) is None
    assert push_alerts.classify(dm(outgoing=True), MY_NAME) is None
    # another of our radios heard our own channel send
    assert push_alerts.classify(chan("⚡️Rowan: hi", sender="⚡️rowan"), MY_NAME) is None


def test_device_rules():
    key = "channel-" + CHANNEL_KEY
    # a device that has not saved rules yet: DMs and mentions only
    assert not push_alerts.device_wants("channel", key, None)
    assert push_alerts.device_wants("dm", key, None)
    assert push_alerts.device_wants("channel", key, {"mode": "all", "muted": []})
    assert not push_alerts.device_wants("channel", key, {"mode": "important", "muted": []})
    assert not push_alerts.device_wants("room", key, {"mode": "important", "muted": []})
    assert push_alerts.device_wants("dm", key, {"mode": "important", "muted": []})
    assert push_alerts.device_wants("mention", key, {"mode": "important", "muted": []})
    assert not push_alerts.device_wants("dm", key, {"mode": "all", "muted": [key]})
    assert not push_alerts.device_wants(None, key, None)


def test_payload_names_a_channel_by_its_ref_not_its_key():
    from app.push.manager import _build_payload

    data = chan()
    payload = json.loads(push_alerts.build_payload(data, _build_payload(data), "channel"))
    ref = "ref-" + hashlib.sha256(CHANNEL_KEY.upper().encode()).hexdigest()[:8]
    assert push_alerts.channel_ref(CHANNEL_KEY.lower()) == ref
    assert payload["tag"] == f"meshcore-channel-{ref}"
    assert payload["url_hash"] == f"#channel/{ref}"
    assert CHANNEL_KEY.lower() not in json.dumps(payload).lower()
    # Direct messages keep the contact's public key (not a secret).
    d = dm()
    payload = json.loads(push_alerts.build_payload(d, _build_payload(d), "dm"))
    assert payload["url_hash"] == f"#contact/{DM_KEY}"


def test_payload_and_send_options():
    payload = json.loads(
        push_alerts.build_payload(chan("Alice: @[Rowan] hi"), '{"title": "#test"}', "mention")
    )
    assert payload["kind"] == "mention"
    assert payload["title"] == "Alice mentioned you in #test"
    opts = push_alerts.send_options(dm(), "dm")
    assert opts["ttl"] == push_alerts.DM_TTL
    assert opts["headers"] == {"Urgency": "high"}
    opts = push_alerts.send_options(chan(), "channel", "server-secret")
    assert opts["ttl"] == push_alerts.CHANNEL_TTL
    topic = opts["headers"]["Topic"]
    # push services see the Topic in clear text: it must not carry the channel key
    assert len(topic) == 22 and CHANNEL_KEY[:8] not in topic.lower()
    assert topic == push_alerts.send_options(chan(), "channel", "server-secret")["headers"]["Topic"]
    assert topic != push_alerts.send_options(chan(), "channel", "other")["headers"]["Topic"]
    assert "Topic" not in push_alerts.send_options(chan(), "channel")["headers"]


# ------------------------------------------------------------------ dispatch


@pytest.fixture
async def alert_db(test_db):
    original_subs_db, original_alerts_db = push_subs_repo.db, push_alerts.db
    push_subs_repo.db = test_db
    push_alerts.db = test_db
    try:
        yield test_db
    finally:
        push_subs_repo.db = original_subs_db
        push_alerts.db = original_alerts_db


async def add_device(endpoint: str) -> dict:
    return await push_subs_repo.PushSubscriptionRepository.create(
        endpoint=endpoint, p256dh="p", auth="a", label=endpoint
    )


async def run_dispatch(data: dict) -> list[dict]:
    calls: list[dict] = []

    async def fake_send_push(**kwargs):
        calls.append(kwargs)
        return 201

    with (
        patch.object(push_manager_module, "send_push", side_effect=fake_send_push),
        patch.object(push_manager_module, "get_vapid_private_key", return_value="key"),
        patch.object(push_alerts, "radio_name", return_value=MY_NAME),
    ):
        await PushManager().dispatch_message(data)
    return calls


async def set_rules(endpoint: str, mode: str, muted: list[str]) -> None:
    await push_alerts.put_device_rules(
        push_alerts.DeviceRules(endpoint=endpoint, mode=mode, muted=muted)
    )


@pytest.mark.asyncio
async def test_dm_reaches_every_device_channel_only_all_mode(alert_db):
    await add_device("https://push.example.test/phone")
    await add_device("https://push.example.test/laptop")
    await add_device("https://push.example.test/tablet")  # no rules saved yet
    await set_rules("https://push.example.test/phone", "important", [])
    await set_rules("https://push.example.test/laptop", "all", [])

    calls = await run_dispatch(dm())
    assert sorted(c["subscription_info"]["endpoint"] for c in calls) == [
        "https://push.example.test/laptop",
        "https://push.example.test/phone",
        "https://push.example.test/tablet",
    ]
    assert all(json.loads(c["payload"])["kind"] == "dm" for c in calls)
    assert all(c["ttl"] == push_alerts.DM_TTL for c in calls)
    assert all(c["headers"]["Urgency"] == "high" for c in calls)

    calls = await run_dispatch(chan())
    assert [c["subscription_info"]["endpoint"] for c in calls] == [
        "https://push.example.test/laptop"
    ]

    calls = await run_dispatch(chan("Alice: @[Rowan] are you there"))
    assert len(calls) == 3
    assert {json.loads(c["payload"])["kind"] for c in calls} == {"mention"}


@pytest.mark.asyncio
async def test_no_push_for_own_or_muted(alert_db):
    from app.repository.channels import ChannelRepository

    await add_device("https://push.example.test/phone")
    await set_rules("https://push.example.test/phone", "all", ["contact-" + DM_KEY])

    assert await run_dispatch(dm(outgoing=True)) == []
    assert await run_dispatch(chan("⚡️Rowan: hi", sender="⚡️Rowan")) == []
    assert await run_dispatch(dm()) == []  # muted on this device

    await ChannelRepository.upsert(key=CHANNEL_KEY, name="#test", is_hashtag=True)
    await ChannelRepository.set_muted(CHANNEL_KEY, True)
    assert await run_dispatch(chan("Alice: @[Rowan] hi")) == []  # core channel mute


@pytest.mark.asyncio
async def test_room_posts_follow_channel_rules(alert_db):
    from app.repository.contacts import ContactRepository

    await ContactRepository.upsert({"public_key": ROOM_KEY, "name": "Room", "type": 3})
    await add_device("https://push.example.test/phone")
    await set_rules("https://push.example.test/phone", "important", [])
    assert await run_dispatch(dm(key=ROOM_KEY)) == []
    assert len(await run_dispatch(dm("@[Rowan] see this", key=ROOM_KEY))) == 1


@pytest.mark.asyncio
async def test_core_push_list_still_works(alert_db):
    from app.repository.settings import AppSettingsRepository

    await add_device("https://push.example.test/phone")
    await add_device("https://push.example.test/laptop")
    await set_rules("https://push.example.test/phone", "important", [])
    await AppSettingsRepository.toggle_push_conversation("channel-" + CHANNEL_KEY)
    assert len(await run_dispatch(chan())) == 2
    # our own send heard back never alerts, even on the list
    assert await run_dispatch(chan("⚡️Rowan: hi", sender="⚡️Rowan")) == []
    # a device that made the channel quiet stays quiet, even on the list
    await set_rules("https://push.example.test/phone", "all", ["channel-" + CHANNEL_KEY])
    calls = await run_dispatch(chan())
    assert [c["subscription_info"]["endpoint"] for c in calls] == [
        "https://push.example.test/laptop"
    ]


@pytest.mark.asyncio
async def test_unreadable_rules_never_widen_alerts(alert_db):
    await add_device("https://push.example.test/phone")
    with patch.object(push_alerts, "load_device_prefs", new=AsyncMock(return_value=None)):
        assert await run_dispatch(dm()) == []


@pytest.mark.asyncio
async def test_blocked_senders_never_alert(alert_db):
    from app.repository.contacts import ContactRepository
    from app.repository.settings import AppSettingsRepository

    await add_device("https://push.example.test/phone")
    await set_rules("https://push.example.test/phone", "all", [])
    await AppSettingsRepository.toggle_blocked_key(DM_KEY.upper())
    assert await run_dispatch(dm()) == []
    assert await run_dispatch(chan(sender_key=DM_KEY)) == []
    await ContactRepository.upsert({"public_key": ROOM_KEY, "name": "Room", "type": 3})
    assert await run_dispatch(dm("hi", key=ROOM_KEY, sender_key=DM_KEY)) == []  # room post
    await AppSettingsRepository.toggle_blocked_name("Mallory")
    assert await run_dispatch(chan("Mallory: hi", sender="Mallory")) == []
    assert len(await run_dispatch(chan())) == 1


@pytest.mark.asyncio
async def test_radio_queue_backlog_pushes_personal_messages_only(alert_db):
    await add_device("https://push.example.test/phone")
    await set_rules("https://push.example.test/phone", "all", [])
    assert await run_dispatch(chan(othex_backfill=True)) == []
    assert len(await run_dispatch(chan("Alice: @[Rowan] hi", othex_backfill=True))) == 1
    assert len(await run_dispatch(dm(othex_backfill=True))) == 1


# ------------------------------------------------------------------ API


@pytest.fixture
async def api(alert_db):
    # Mount the real Othex router the way app/othex/hooks.py does, so the URLs match the app's.
    from app.othex.router import router as othex_router

    app = FastAPI()
    app.include_router(othex_router, prefix="/api")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_device_rules_api(api):
    url = "/api/othex/alerts/device"
    r = await api.put(url, json={"endpoint": "https://push.example.test/x", "mode": "all"})
    assert r.status_code == 404

    await add_device("https://push.example.test/phone")
    r = await api.put(
        url,
        json={
            "endpoint": "https://push.example.test/phone",
            "mode": "important",
            "muted": ["channel-" + CHANNEL_KEY, "nonsense"],
        },
    )
    assert r.status_code == 422  # never report a rule as saved when it was dropped
    for bad in ("contact-zz", "channel-abc", "contact-" + "b" * 65):
        r = await api.put(url, json={"endpoint": "https://push.example.test/phone", "muted": [bad]})
        assert r.status_code == 422, bad
    r = await api.put(
        url,
        json={
            "endpoint": "https://push.example.test/phone",
            "mode": "important",
            "muted": ["channel-" + CHANNEL_KEY],
        },
    )
    assert r.status_code == 200
    assert r.json() == {"mode": "important", "muted": 1, "nodes": False}
    prefs = await push_alerts.load_device_prefs()
    assert prefs["https://push.example.test/phone"] == {
        "mode": "important",
        "muted": ["channel-" + CHANNEL_KEY],
    }

    r = await api.put(url, json={"endpoint": "https://push.example.test/phone", "mode": "loud"})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_rules_of_removed_devices_are_dropped(api):
    phone = await add_device("https://push.example.test/phone")
    await add_device("https://push.example.test/laptop")
    await set_rules("https://push.example.test/phone", "important", [])
    await push_subs_repo.PushSubscriptionRepository.delete(phone["id"])
    await set_rules("https://push.example.test/laptop", "all", [])
    assert set(await push_alerts.load_device_prefs()) == {"https://push.example.test/laptop"}


@pytest.mark.asyncio
async def test_test_alert_goes_to_this_device_only(api):
    await add_device("https://push.example.test/phone")
    await add_device("https://push.example.test/laptop")
    sent: list[dict] = []

    async def fake_send_push(**kwargs):
        sent.append(kwargs)
        return 201

    with (
        patch("app.push.send.send_push", side_effect=fake_send_push),
        patch("app.push.vapid.get_vapid_private_key", return_value="key"),
    ):
        r = await api.post(
            "/api/othex/alerts/test", json={"endpoint": "https://push.example.test/phone"}
        )
    assert r.status_code == 200
    assert [s["subscription_info"]["endpoint"] for s in sent] == ["https://push.example.test/phone"]
    assert json.loads(sent[0]["payload"])["kind"] == "test"

    r = await api.post(
        "/api/othex/alerts/test", json={"endpoint": "https://push.example.test/none"}
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_failed_test_alert_keeps_the_endpoint_out_of_the_log(api, caplog):
    await add_device("https://push.example.test/phone/SECRET-TOKEN")

    async def failing_send_push(**kwargs):
        raise ConnectionError("Max retries exceeded with url: /phone/SECRET-TOKEN")

    with (
        patch("app.push.send.send_push", side_effect=failing_send_push),
        patch("app.push.vapid.get_vapid_private_key", return_value="key"),
        caplog.at_level("DEBUG"),
    ):
        r = await api.post(
            "/api/othex/alerts/test",
            json={"endpoint": "https://push.example.test/phone/SECRET-TOKEN"},
        )
    assert r.status_code == 502
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("app.")]
    assert ours and not any("SECRET-TOKEN" in m for m in ours)


# ------------------------------------------------------------------ transport hooks


@pytest.mark.asyncio
async def test_send_push_forwards_ttl_and_headers():
    from app.push.send import send_push

    captured: dict = {}

    def fake_webpush(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(status_code=201)

    with patch("app.push.send.webpush", side_effect=fake_webpush):
        await send_push(
            subscription_info={"endpoint": "https://push.example.test", "keys": {}},
            payload="{}",
            vapid_private_key="k",
            vapid_claims={"sub": "mailto:a@example.test"},
            ttl=600,
            headers={"Urgency": "high"},
        )
    assert captured["ttl"] == 600
    assert captured["headers"] == {"Urgency": "high"}


@pytest.mark.asyncio
async def test_history_messages_are_marked_backfill_on_the_socket():
    from app import websocket

    sent: list[tuple[str, dict]] = []

    async def fake_broadcast(event_type, data):
        sent.append((event_type, data))

    with (
        patch.object(websocket.ws_manager, "broadcast", side_effect=fake_broadcast),
        patch("app.fanout.manager.fanout_manager.broadcast_message", new=AsyncMock()),
        patch("app.push.manager.push_manager.dispatch_message", new=AsyncMock()) as dispatch,
    ):
        websocket.broadcast_event("message", {"id": 1}, realtime=False)
        websocket.broadcast_event("message", {"id": 2})
        await asyncio.sleep(0.01)

    assert sent == [("message", {"id": 1, "othex_backfill": True}), ("message", {"id": 2})]
    assert dispatch.await_count == 1


@pytest.mark.asyncio
async def test_radio_queue_drain_is_marked_backfill_but_still_reaches_fanout():
    from app import websocket

    sent: list[tuple[str, dict]] = []

    async def fake_broadcast(event_type, data):
        sent.append((event_type, data))

    with (
        patch.object(websocket.ws_manager, "broadcast", side_effect=fake_broadcast),
        patch("app.fanout.manager.fanout_manager.broadcast_message", new=AsyncMock()) as fanout,
        patch("app.push.manager.push_manager.dispatch_message", new=AsyncMock()) as dispatch,
    ):
        with push_alerts.queued_on_radio():
            websocket.broadcast_event("message", {"id": 3})
        websocket.broadcast_event("message", {"id": 4})
        await asyncio.sleep(0.01)

    assert sent == [("message", {"id": 3, "othex_backfill": True}), ("message", {"id": 4})]
    # MQTT and bots get the core app's payload unchanged; push learns it was queued
    assert [c.args[0] for c in fanout.await_args_list] == [{"id": 3}, {"id": 4}]
    assert [c.args[0] for c in dispatch.await_args_list] == [
        {"id": 3, "othex_backfill": True},
        {"id": 4},
    ]
