"""Othex 1.1.7: analyzer lookups after our own channel sends ("mesh heard")."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from Crypto.Cipher import AES
from fastapi import FastAPI, HTTPException
from meshcore import EventType

import app.services.message_send as message_send_service
import app.websocket as websocket
from app.decoder import decrypt_group_text
from app.othex import analyzer, hooks, meshheard, msgdelete, onair, paths, radio_store
from app.path_utils import calculate_packet_hash
from app.repository import (
    AppSettingsRepository,
    ChannelRepository,
    MessageRepository,
    RawPacketRepository,
)

# The well-known public channel key, so the vector below can be checked anywhere.
PUBLIC_KEY = "8b3387e9c5cdea6ac9e5edbaa115cd72"
CHAN = PUBLIC_KEY.upper()
TS = 1797766164
TEXT = "MyNode: hello mesh"


def _raw_flood_packet(payload: bytes) -> bytes:
    # header: route type flood (1), payload type GRP_TXT (5); no path
    return bytes([(5 << 2) | 1, 0]) + payload


def _hand_payload(key: bytes, ts: int, name: str, text: str) -> bytes:
    """GRP_TXT built by hand from bytes, as BaseChatMesh::sendGroupMessage does:
    timestamp (LE), flags 0, "name: " then the text, the whole of it cut to
    MAX_TEXT_LEN (160) bytes; zero padding to the AES block; AES-128-ECB; a
    2-byte HMAC-SHA256 over the cipher text (key + 16 zero bytes); the channel
    hash (first byte of sha256(key)) in front."""
    prefix = name.encode() + b": "
    body = text.encode()[: 160 - len(prefix)]
    plain = struct_le(ts) + b"\x00" + prefix + body
    plain += b"\x00" * (-len(plain) % 16)
    cipher = AES.new(key, AES.MODE_ECB).encrypt(plain)
    mac = hmac.new(key + bytes(16), cipher, hashlib.sha256).digest()[:2]
    return hashlib.sha256(key).digest()[:1] + mac + cipher


def struct_le(ts: int) -> bytes:
    return bytes([ts & 0xFF, (ts >> 8) & 0xFF, (ts >> 16) & 0xFF, (ts >> 24) & 0xFF])


# ------------------------------------------------------------------ the hash


def test_rebuilt_hash_matches_the_packet_the_radio_sends():
    key = bytes.fromhex(PUBLIC_KEY)
    payload = meshheard.channel_payload(key, TS, TEXT)
    decoded = decrypt_group_text(payload, key)  # MAC and layout checked by the app's decoder
    assert decoded is not None
    assert decoded.timestamp == TS and decoded.message == "hello mesh"
    assert decoded.sender == "MyNode"
    raw_hash = calculate_packet_hash(_raw_flood_packet(payload))
    rebuilt = meshheard.rebuild_channel_hash(PUBLIC_KEY, TS, TEXT)
    assert rebuilt == raw_hash.lower()
    assert rebuilt == "63afe935a1459022"  # fixed vector: catches any change in the rebuild


# A whole made-up packet on the Public channel (well-known key), built outside the
# app from the packet format. The name starts with an emoji of more than one code point.
WHOLE_TS = 1700000321
WHOLE_TEXT = "⚡️Rowan: hello"
WHOLE_PAYLOAD = bytes.fromhex(
    "11d1fde4c6ce05a1a0fbff803b364b62bfee352c6470de1c744b2c8633bb97c448126f"
)
WHOLE_HASH = "d06e8192545ddf74"


def test_rebuild_matches_a_whole_packet_byte_for_byte():
    key = bytes.fromhex(PUBLIC_KEY)
    assert calculate_packet_hash(_raw_flood_packet(WHOLE_PAYLOAD)).lower() == WHOLE_HASH
    assert meshheard.channel_payload(key, WHOLE_TS, WHOLE_TEXT) == WHOLE_PAYLOAD
    assert _hand_payload(key, WHOLE_TS, "⚡️Rowan", "hello") == WHOLE_PAYLOAD
    assert meshheard.rebuild_channel_hash(PUBLIC_KEY, WHOLE_TS, WHOLE_TEXT) == WHOLE_HASH


def test_rebuild_matches_a_hand_built_packet():
    key = bytes.fromhex(PUBLIC_KEY)
    hand = _hand_payload(key, TS, "MyNode", "hello mesh")
    assert meshheard.channel_payload(key, TS, TEXT) == hand
    assert calculate_packet_hash(_raw_flood_packet(hand)).lower() == "63afe935a1459022"


def test_firmware_text_always_has_the_name_prefix():
    assert meshheard.firmware_text("MyNode", "hi") == "MyNode: hi"
    assert meshheard.firmware_text("", "hi") == ": hi"  # sprintf("%s: ", "")
    assert meshheard.firmware_text(None, "hi") == ": hi"
    assert meshheard.stored_firmware_text("MyNode: hi", "MyNode") == "MyNode: hi"
    assert meshheard.stored_firmware_text("hi", None) == ": hi"


def test_rebuild_cuts_name_and_text_at_160_bytes_like_the_firmware():
    # sendGroupMessage: if (text_len + prefix_len > MAX_TEXT_LEN)
    #     text_len = MAX_TEXT_LEN - prefix_len;   -> "name: text" in all <= 160
    key = bytes.fromhex(PUBLIC_KEY)
    long_text = "x" * 200
    payload = meshheard.channel_payload(key, TS, "MyNode: " + long_text)
    assert payload == _hand_payload(key, TS, "MyNode", long_text)
    plain = AES.new(key, AES.MODE_ECB).decrypt(payload[3:])
    assert plain[5:].rstrip(b"\x00") == ("MyNode: " + "x" * (160 - 8)).encode()
    cut = ("MyNode: " + long_text).encode()[:160].decode()
    assert meshheard.rebuild_channel_hash(PUBLIC_KEY, TS, "MyNode: " + long_text) == (
        meshheard.rebuild_channel_hash(PUBLIC_KEY, TS, cut)
    )
    assert meshheard.rebuild_channel_hash(PUBLIC_KEY, TS, "MyNode: " + long_text) != (
        meshheard.rebuild_channel_hash(PUBLIC_KEY, TS, cut[:-1])
    )


@pytest.mark.parametrize("shift", range(4))
def test_rebuild_cuts_inside_a_multibyte_character_like_the_firmware(shift):
    # The firmware cuts bytes, not characters: the 160-byte limit can fall
    # inside a 4-byte emoji (or the 3-byte parts of a name like "⚡️Nova").
    key = bytes.fromhex(PUBLIC_KEY)
    name = "⚡️Nova"
    text = "a" * shift + "🛰" * 60
    on_air = f"{name}: {text}"
    assert len(on_air.encode()) > 160
    hand = _hand_payload(key, TS, name, text)
    assert meshheard.channel_payload(key, TS, on_air) == hand
    want = hashlib.sha256(bytes([5]) + hand).hexdigest()[:16]
    assert meshheard.rebuild_channel_hash(PUBLIC_KEY, TS, on_air) == want


@pytest.mark.parametrize(
    "key, ts, text",
    [
        ("zz" * 16, TS, TEXT),
        ("ab" * 32, TS, TEXT),  # not a 16-byte channel key
        ("", TS, TEXT),
        (PUBLIC_KEY, -1, TEXT),
        (PUBLIC_KEY, 2**32, TEXT),
        (PUBLIC_KEY, TS, ""),
    ],
)
def test_no_hash_for_bad_input(key, ts, text):
    assert meshheard.rebuild_channel_hash(key, ts, text) is None


def test_own_send_hash_only_for_our_channel_sends():
    row = {
        "type": "CHAN",
        "outgoing": 1,
        "conversation_key": CHAN,
        "sender_timestamp": TS,
        "text": TEXT,
        "sender_name": "MyNode",
    }
    assert meshheard.own_send_hash(row) == meshheard.rebuild_channel_hash(PUBLIC_KEY, TS, TEXT)
    # a radio with no name: stored bare, on air ": text"
    nameless = {**row, "text": "hello mesh", "sender_name": None}
    assert meshheard.own_send_hash(nameless) == meshheard.rebuild_channel_hash(
        PUBLIC_KEY, TS, ": hello mesh"
    )
    assert meshheard.own_send_hash({**row, "outgoing": 0}) is None
    assert meshheard.own_send_hash({**row, "type": "PRIV"}) is None
    assert meshheard.own_send_hash({**row, "sender_timestamp": None}) is None


# ---------------------------------------------------------------- fixtures


@pytest.fixture
async def mh(test_db, monkeypatch):
    """Test DB for the Othex tables, captured broadcasts, instant sleeps."""
    monkeypatch.setattr(meshheard, "db", test_db)
    monkeypatch.setattr(msgdelete, "db", test_db)
    monkeypatch.setattr(radio_store, "db", test_db)
    meshheard.reset_cache()
    msgdelete._reset_for_tests()
    await radio_store.ensure_schema()
    await msgdelete.ensure_schema()
    events: list[dict] = []
    switches: list[bool] = []
    switch_revs: list[int] = []

    def fake_broadcast(event_type, data, **_kw):
        if event_type == meshheard.EVENT:
            events.append(data)
        elif event_type == meshheard.SWITCH_EVENT:
            switches.append(data["enabled"])
            switch_revs.append(data["rev"])

    monkeypatch.setattr(websocket, "broadcast_event", fake_broadcast)
    sleeps: list[float] = []
    clock = [1000.0]  # the monotonic clock; fake sleeps move it on

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds
        await asyncio.sleep(0)

    monkeypatch.setattr(meshheard, "_sleep", fake_sleep)
    monkeypatch.setattr(meshheard, "_monotonic", lambda: clock[0])
    test_db.events = events
    test_db.switches = switches
    test_db.switch_revs = switch_revs
    test_db.sleeps = sleeps
    test_db.clock = clock
    yield test_db
    meshheard.reset_cache()
    msgdelete._reset_for_tests()


@pytest.fixture
def mesh(monkeypatch):
    """The analyzer: answers with state["count"] observations (None: 404, "down": 500)."""
    state: dict = {"count": 33, "calls": []}

    async def handler(request: httpx.Request) -> httpx.Response:
        state["calls"].append(request)
        count = state["count"]
        if count == "down":
            return httpx.Response(500)
        if count is None:
            return httpx.Response(404, json={"error": "Not found"})
        h = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(
            200,
            json={
                "packet": {"hash": h, "first_seen": "2026-12-21T10:00:00Z"},
                "observation_count": count,
                "observations": [],
            },
        )

    analyzer.clear_cache()
    monkeypatch.setattr(analyzer, "_transport", httpx.MockTransport(handler))
    yield state
    analyzer.clear_cache()


OUR_KEY = "ee" * 32


async def _chan(text=TEXT, ts=None, outgoing=True) -> int:
    now = ts or int(time.time())
    await ChannelRepository.upsert(key=CHAN, name="Public")
    return await MessageRepository.create(
        msg_type="CHAN",
        text=text,
        conversation_key=CHAN,
        sender_timestamp=now,
        received_at=now,
        outgoing=outgoing,
        sender_name=text.split(": ", 1)[0] if ": " in text else None,
        sender_key=OUR_KEY if outgoing else None,
    )


async def _plan(mid: int) -> bool:
    msg = await MessageRepository.get_by_id(mid)
    return await meshheard.schedule(
        message_id=mid,
        conversation_key=msg.conversation_key,
        sender_timestamp=msg.sender_timestamp,
        text=msg.text,
    )


async def _drain() -> None:
    while meshheard._tasks:
        await asyncio.gather(*list(meshheard._tasks), return_exceptions=True)


def _api() -> httpx.AsyncClient:
    app = FastAPI()
    app.middleware("http")(hooks.othex_radio_gate)
    app.include_router(meshheard.router, prefix="/api/othex")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


# ---------------------------------------------------------------- the switch


async def test_switch_ships_off_and_plans_nothing(mh, mesh):
    assert meshheard.DEFAULT_ENABLED is False
    assert await meshheard.lookups_enabled() is False
    mid = await _chan()
    assert await _plan(mid) is False
    await _drain()
    assert mesh["calls"] == [] and mh.events == []
    assert await meshheard.get_many([mid]) == []
    assert await meshheard.wait_first_check(mid) is None


async def test_switch_api_round_trip(mh):
    async with _api() as c:
        boot = meshheard._boot
        assert (await c.get("/api/othex/analyzer/lookups")).json() == {
            "enabled": False,
            "rev": 0,
            "boot": boot,
        }
        r = await c.put("/api/othex/analyzer/lookups", json={"enabled": True})
        assert r.status_code == 200 and r.json()["enabled"] is True
        rev = r.json()["rev"]
        assert rev > 0
        got = (await c.get("/api/othex/analyzer/lookups")).json()
        assert got == {"enabled": True, "rev": rev, "boot": boot}
        assert (
            await c.put("/api/othex/analyzer/lookups", json={"enabled": "yes"})
        ).status_code == 422
        assert (await c.put("/api/othex/analyzer/lookups", json={})).status_code == 422
    meshheard.reset_cache()  # read back from the table, not the memory copy
    assert await meshheard.lookups_enabled() is True


# ---------------------------------------------------------------- the checks


async def test_checks_at_10_and_60_seconds_get_only_and_stored(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    msg = await MessageRepository.get_by_id(mid)
    want = meshheard.rebuild_channel_hash(PUBLIC_KEY, msg.sender_timestamp, TEXT)
    assert await _plan(mid) is True
    await _drain()
    assert mh.sleeps == [10.0, 50.0]  # about 10 s, then about 60 s after the send
    assert [(r.method, r.url.path) for r in mesh["calls"]] == [("GET", f"/api/packets/{want}")] * 2
    assert all(r.content == b"" for r in mesh["calls"])  # nothing sent along
    (item,) = await meshheard.get_many([mid])
    assert item["hash"] == want and item["checks"] == 2 and item["observers"] == 33
    assert item["done"] is True and item["url"].endswith(f"#/packets/{want}")
    assert [e["observers"] for e in mh.events] == [33, 33]
    assert await meshheard.wait_first_check(mid) is True  # stored answer after the run


async def test_second_check_is_fresh_not_cached(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    counts = iter([4, 21])

    async def bump(_seconds):
        mesh["count"] = next(counts)
        await asyncio.sleep(0)

    meshheard._sleep = bump
    await _plan(mid)
    await _drain()
    assert len(mesh["calls"]) == 2
    assert [e["observers"] for e in mh.events] == [4, 21]


async def test_not_found_is_zero_and_failures_are_quiet(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mesh["count"] = None  # the analyzer answers 404 for a packet it has not seen
    mid = await _chan()
    await _plan(mid)
    await _drain()
    (item,) = await meshheard.get_many([mid])
    assert item["observers"] == 0 and item["checks"] == 2 and item["done"] is True

    mesh["count"] = "down"
    other = await _chan(text="MyNode: second")
    await _plan(other)
    await _drain()
    (item,) = await meshheard.get_many([other])
    assert item["observers"] is None and item["checks"] == 2 and item["done"] is True


async def test_first_check_wakes_the_waiter(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    gate = asyncio.Event()

    async def held(_seconds):
        await gate.wait()

    meshheard._sleep = held
    mid = await _chan()
    await _plan(mid)
    waiter = asyncio.create_task(meshheard.wait_first_check(mid, timeout=5))
    await asyncio.sleep(0)
    assert not waiter.done()
    gate.set()
    assert await waiter is True
    await _drain()


async def test_waiter_gives_up_after_the_timeout(mh, mesh):
    await meshheard.set_lookups_enabled(True)

    async def never(_seconds):
        await asyncio.Event().wait()

    meshheard._sleep = never
    mid = await _chan()
    await _plan(mid)
    assert await meshheard.wait_first_check(mid, timeout=0.01) is False
    meshheard.reset_cache()


async def test_deleted_or_switched_off_stops_the_lookups(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    await msgdelete.delete_message(mid)
    await _plan(mid)
    await _drain()
    assert mesh["calls"] == []
    assert (await meshheard.get_many([mid]))[0]["done"] is True

    other = await _chan(text="MyNode: then off")

    async def switch_off(_seconds):
        await meshheard.set_lookups_enabled(False)

    meshheard._sleep = switch_off
    await _plan(other)
    await _drain()
    assert mesh["calls"] == []


async def test_lookup_prefers_the_echo_packet_hash(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    raw = _raw_flood_packet(meshheard.channel_payload(bytes.fromhex(PUBLIC_KEY), 1, "Other: x"))
    packet_id, _ = await RawPacketRepository.create(raw, int(time.time()))
    await RawPacketRepository.mark_decrypted(packet_id, mid)
    await _plan(mid)
    await _drain()
    echo_hash = calculate_packet_hash(raw).lower()
    assert mesh["calls"][0].url.path == f"/api/packets/{echo_hash}"


# ------------------------------------------------------------------ the API


async def test_mesh_heard_endpoint(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    await _plan(mid)
    await _drain()
    old = await _chan(text="MyNode: old one", ts=int(time.time()) - 600)
    async with mh.tx() as conn:  # a row left open by a restart
        await conn.execute(
            "INSERT INTO othex_mesh_heard (message_id, packet_hash, sent_at) VALUES (?, ?, ?)",
            (old, "00" * 8, int(time.time()) - 600),
        )
    async with _api() as c:
        r = await c.get(f"/api/othex/mesh-heard?ids={mid},{old},x,999999")
    body = r.json()
    assert body["enabled"] is True
    by_id = {i["message_id"]: i for i in body["items"]}
    assert set(by_id) == {mid, old}
    assert by_id[mid]["observers"] == 33 and by_id[mid]["done"] is True
    assert by_id[old]["observers"] is None and by_id[old]["done"] is True  # stale counts as done
    assert by_id[mid]["ask_again_in"] is None and by_id[old]["ask_again_in"] is None

    await meshheard.set_lookups_enabled(False)
    async with _api() as c:
        body = (await c.get(f"/api/othex/mesh-heard?ids={mid}")).json()
    assert body["enabled"] is False and body["items"] == []  # off: no chip


@pytest.mark.parametrize(
    ("age", "checks", "wait"),
    [
        (0, 0, 13),  # first check due at 10 s
        (12, 1, 51),  # second check due at 60 s
        (30, 0, 63),  # first check overdue (a restart): ask when the row goes stale
        (61, 2, 32),
    ],
)
def test_ask_again_in_is_a_delay_on_the_server_clock(age, checks, wait):
    now = 1_000_000
    row = {"sent_at": now - age, "checks": checks}
    assert meshheard._ask_again_in(row, now, False) == wait
    assert meshheard._ask_again_in(row, now, True) is None


# ------------------------------------------------------- sends and the watchdog


def _radio_manager(mc):
    rm = MagicMock()

    @asynccontextmanager
    async def op(*_a, **_k):
        yield mc

    rm.radio_operation = op
    rm.path_hash_mode = None
    rm.path_hash_mode_supported = False
    rm.plan_channel_send_slot = MagicMock(return_value=(0, True, None))
    rm.othex_note_filled = AsyncMock()
    return rm


def _mc():
    mc = MagicMock()
    mc.self_info = {"name": "MyNode", "public_key": "ee" * 32}
    ok = MagicMock(type=EventType.OK, payload={})
    mc.commands.send_chan_msg = AsyncMock(return_value=ok)
    mc.commands.set_channel = AsyncMock(return_value=ok)
    mc.commands.set_flood_scope = AsyncMock(return_value=ok)
    mc.get_contact_by_key_prefix = MagicMock(return_value=None)
    return mc


async def _send(mc, text="hello mesh"):
    await ChannelRepository.upsert(key=CHAN, name="Public")
    channel = await ChannelRepository.get_by_key(CHAN)
    return await message_send_service.send_channel_message_to_channel(
        channel=channel,
        channel_key_upper=CHAN,
        key_bytes=bytes.fromhex(PUBLIC_KEY),
        text=text,
        radio_manager=_radio_manager(mc),
        broadcast_fn=MagicMock(),
        error_broadcast_fn=MagicMock(),
        now_fn=time.time,
        temp_radio_slot=0,
    )


@pytest.mark.parametrize("on", [True, False])
async def test_own_send_plans_lookups_only_when_on(mh, mesh, on):
    await meshheard.set_lookups_enabled(on)
    msg = await _send(_mc())
    await _drain()
    items = await meshheard.get_many([msg.id])
    if on:
        assert items[0]["hash"] == meshheard.rebuild_channel_hash(
            PUBLIC_KEY, msg.sender_timestamp, "MyNode: hello mesh"
        )
        assert items[0]["observers"] == 33
    else:
        assert items == [] and mesh["calls"] == []


async def _watchdog(mid, mc):
    await AppSettingsRepository.update(auto_resend_channel=True)
    radio = _radio_manager(mc)
    await message_send_service._channel_echo_watchdog(
        message_id=mid,
        radio_manager=radio,
        broadcast_fn=MagicMock(),
        error_broadcast_fn=MagicMock(),
        route=message_send_service._SendRoute(message_send_service.SCOPE_UNSET, onair.now(mc)),
    )


async def test_watchdog_skips_the_resend_when_the_mesh_heard_it(mh, mesh, monkeypatch):
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_DELAY_SECONDS", 0)
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_GAP_SECONDS", 0)
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    await _plan(mid)
    mc = _mc()
    await _watchdog(mid, mc)
    mc.commands.send_chan_msg.assert_not_called()
    await _drain()


async def test_watchdog_resends_when_the_mesh_did_not_hear_it(mh, mesh, monkeypatch):
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_DELAY_SECONDS", 0)
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_GAP_SECONDS", 0)
    await meshheard.set_lookups_enabled(True)
    mesh["count"] = None
    mid = await _chan()
    await _plan(mid)
    mc = _mc()
    await _watchdog(mid, mc)
    assert mc.commands.send_chan_msg.await_count == 3
    await _drain()


async def test_watchdog_unchanged_with_the_switch_off(mh, mesh, monkeypatch):
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_DELAY_SECONDS", 0)
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_GAP_SECONDS", 0)
    mid = await _chan()
    assert await _plan(mid) is False
    mc = _mc()
    await _watchdog(mid, mc)
    assert mc.commands.send_chan_msg.await_count == 3
    assert mesh["calls"] == []


def _other_radio_infos():
    return [
        {"name": "MyNode", "public_key": "dd" * 32},  # another radio, same name
        {"name": "Renamed", "public_key": OUR_KEY},  # our radio, renamed
    ]


@pytest.mark.parametrize("info", _other_radio_infos())
async def test_watchdog_skips_the_resend_on_another_radio(mh, mesh, monkeypatch, info):
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_DELAY_SECONDS", 0)
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_GAP_SECONDS", 0)
    mid = await _chan()
    mc = _mc()
    mc.self_info = info
    await _watchdog(mid, mc)
    mc.commands.send_chan_msg.assert_not_called()


async def test_watchdog_resends_the_bare_text_on_the_same_radio(mh, mesh, monkeypatch):
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_DELAY_SECONDS", 0)
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_GAP_SECONDS", 0)
    mid = await _chan()
    mc = _mc()
    await _watchdog(mid, mc)
    assert mc.commands.send_chan_msg.await_args.kwargs["msg"] == "hello mesh"


async def _resend(mid, mc, new_timestamp):
    msg = await MessageRepository.get_by_id(mid)
    channel = await ChannelRepository.get_by_key(CHAN)
    return await message_send_service.resend_channel_message_record(
        message=msg,
        channel=channel,
        new_timestamp=new_timestamp,
        radio_manager=_radio_manager(mc),
        broadcast_fn=MagicMock(),
        error_broadcast_fn=MagicMock(),
        now_fn=time.time,
        temp_radio_slot=0,
    )


@pytest.mark.parametrize("info", _other_radio_infos())
async def test_byte_perfect_resend_is_refused_on_another_radio(mh, mesh, info):
    mid = await _chan()
    mc = _mc()
    mc.self_info = info
    with pytest.raises(HTTPException) as err:
        await _resend(mid, mc, False)
    assert err.value.status_code == 409
    mc.commands.send_chan_msg.assert_not_called()


async def test_byte_perfect_resend_on_the_same_radio(mh, mesh):
    mid = await _chan()
    mc = _mc()
    await _resend(mid, mc, False)
    assert mc.commands.send_chan_msg.await_args.kwargs["msg"] == "hello mesh"


@pytest.mark.parametrize(
    ("name", "stored", "on_air"),
    [
        ("Renamed", "Renamed: hello mesh", "Renamed: hello mesh"),
        ("", "hello mesh", ": hello mesh"),  # a radio with no name still sends ": "
    ],
)
async def test_resend_as_new_stores_and_hashes_what_goes_on_air(mh, mesh, name, stored, on_air):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    mc = _mc()
    mc.self_info = {"name": name, "public_key": OUR_KEY}
    result = await _resend(mid, mc, True)
    await _drain()
    assert mc.commands.send_chan_msg.await_args.kwargs["msg"] == "hello mesh"
    new = await MessageRepository.get_by_id(result.message_id)
    assert new.text == stored and new.sender_name == (name or None)
    (item,) = await meshheard.get_many([new.id])
    assert item["hash"] == meshheard.rebuild_channel_hash(PUBLIC_KEY, new.sender_timestamp, on_air)


# ------------------------------------- the switch and the message, at the GET


def _after_last_check(monkeypatch, then):
    """Run ``then`` while the last read before the GET (inside the slot) is
    pending, as a switch-off or delete landing at that moment would."""
    real = meshheard._message_exists
    calls = [0]

    async def hooked(mid):
        calls[0] += 1
        if calls[0] == 2:
            await then(mid)
        return await real(mid)

    monkeypatch.setattr(meshheard, "_message_exists", hooked)


async def _switch_off(_mid):
    await meshheard.set_lookups_enabled(False)


async def _delete(mid):
    await msgdelete.delete_message(mid)


@pytest.mark.parametrize("then", [_switch_off, _delete], ids=["switched-off", "deleted"])
async def test_late_switch_off_or_delete_sends_no_request(mh, mesh, monkeypatch, then):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    _after_last_check(monkeypatch, then)
    await _plan(mid)
    await _drain()
    assert mesh["calls"] == []
    rows = await meshheard.get_many([mid])
    assert all(r["observers"] is None and r["done"] for r in rows)


@pytest.mark.parametrize("then", [_switch_off, _delete], ids=["switched-off", "deleted"])
async def test_switch_off_or_delete_during_the_hash_read(mh, mesh, monkeypatch, then):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    real = meshheard.stored_packet_hash

    async def slow_read(message_id):
        await then(message_id)
        return await real(message_id)

    monkeypatch.setattr(meshheard, "stored_packet_hash", slow_read)
    await _plan(mid)
    await _drain()
    assert mesh["calls"] == []


async def test_switch_off_while_waiting_for_a_slot(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    slots = meshheard._slots()
    for _ in range(meshheard.LOOKUP_SLOTS):
        await slots.acquire()
    mid = await _chan()
    await _plan(mid)
    for _ in range(20):
        await asyncio.sleep(0)
    assert meshheard._tasks  # parked at the slot
    await meshheard.set_lookups_enabled(False)
    for _ in range(meshheard.LOOKUP_SLOTS):
        slots.release()
    await _drain()
    assert mesh["calls"] == []


async def test_message_gone_from_the_table_sends_no_request(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    await _plan(mid)
    await MessageRepository.delete_by_id(mid)
    await _drain()
    assert mesh["calls"] == []


async def test_closed_gate_sends_nothing(mesh):
    result = await analyzer.lookup_packet("c0ffee00c0ffee01", fresh=True, gate=lambda: False)
    assert result["skipped"] is True and mesh["calls"] == []


# ------------------------------------------------- counts, timing, slots


@pytest.mark.parametrize("later", [None, "down", 5])
async def test_a_heard_count_never_goes_down(mh, mesh, later):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    counts = iter([33, later])

    async def bump(_seconds):
        mesh["count"] = next(counts)
        await asyncio.sleep(0)

    meshheard._sleep = bump
    await _plan(mid)
    await _drain()
    assert len(mesh["calls"]) == 2
    (item,) = await meshheard.get_many([mid])
    assert item["observers"] == 33
    assert [e["observers"] for e in mh.events] == [33, 33]


@pytest.mark.parametrize(("took", "second_wait"), [(25.0, 25.0), (70.0, 0.0)])
async def test_a_slow_first_lookup_does_not_push_the_second(
    mh, mesh, monkeypatch, took, second_wait
):
    await meshheard.set_lookups_enabled(True)
    real = analyzer.lookup_packet

    async def slow(*a, **k):
        if len(mesh["calls"]) == 0:
            mh.clock[0] += took
        return await real(*a, **k)

    monkeypatch.setattr(analyzer, "lookup_packet", slow)
    mid = await _chan()
    await _plan(mid)
    await _drain()
    assert mh.sleeps == [10.0, second_wait]  # both deadlines count from the send


async def test_at_most_three_lookups_at_once(mh, monkeypatch):
    await meshheard.set_lookups_enabled(True)
    release = asyncio.Event()
    state = {"now": 0, "peak": 0, "calls": 0}

    async def handler(_request: httpx.Request) -> httpx.Response:
        state["now"] += 1
        state["calls"] += 1
        state["peak"] = max(state["peak"], state["now"])
        await release.wait()
        state["now"] -= 1
        return httpx.Response(404, json={"error": "Not found"})

    analyzer.clear_cache()
    monkeypatch.setattr(analyzer, "_transport", httpx.MockTransport(handler))
    for i in range(8):  # a chatty bot: every reply is an own send
        await _plan(await _chan(text=f"MyNode: reply {i}"))
    for _ in range(200):
        await asyncio.sleep(0)
    assert meshheard.LOOKUP_SLOTS == 3
    assert state["peak"] == 3 and state["calls"] == 3
    release.set()
    await _drain()
    assert state["peak"] == 3 and state["calls"] == 16
    analyzer.clear_cache()


# ------------------------------------------------------------- other places


async def test_purge_drops_mesh_rows(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    await _plan(mid)
    await _drain()
    deleted = await msgdelete.delete_message(mid)
    await msgdelete.purge(now=deleted["deleted_at"] + msgdelete.PURGE_AFTER)
    assert await meshheard.get_many([mid]) == []


async def test_path_report_rebuilds_the_hash_without_an_echo(mh, monkeypatch):
    monkeypatch.setattr(paths, "db", mh)
    mid = await _chan()
    msg = await MessageRepository.get_by_id(mid)
    assert await paths._packet_hash_for(mid) == meshheard.rebuild_channel_hash(
        PUBLIC_KEY, msg.sender_timestamp, TEXT
    )
    theirs = await _chan(text="Other: hi", outgoing=False)
    assert await paths._packet_hash_for(theirs) is None


async def test_analyzer_404_is_not_found_but_available(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mesh["count"] = None
    result = await analyzer.lookup_packet("c0ffee00c0ffee00")
    assert result["available"] is True and result["found"] is False
    assert result["observation_count"] == 0


async def test_switch_off_leaves_hop_panel_lookups_unasked(mh, mesh):
    """1.2.0: the hop panel's packet lookup follows the same switch (it ships off)."""
    result = await analyzer.lookup_packet("c0ffee00c0ffee00")
    assert result["lookups_off"] is True and result["skipped"] is True
    assert mesh["calls"] == []
    await meshheard.set_lookups_enabled(True)
    assert (await analyzer.lookup_packet("c0ffee00c0ffee00"))["available"] is True
    assert len(mesh["calls"]) == 1


# --------------------------------------- the switch, Resend and the sender name


async def test_switch_off_cancels_planned_lookups_for_good(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    deadline = asyncio.Event()

    async def parked(_seconds):  # the first deadline has not come yet
        await deadline.wait()

    meshheard._sleep = parked
    await _plan(mid)
    for _ in range(5):
        await asyncio.sleep(0)
    await meshheard.set_lookups_enabled(False)
    await meshheard.set_lookups_enabled(True)  # on again before the first deadline
    deadline.set()
    await _drain()
    assert mesh["calls"] == []
    (item,) = await meshheard.get_many([mid])
    assert item["done"] is True and item["observers"] is None
    assert mh.switches == [True, False, True]  # every page hears the switch
    assert await meshheard.wait_first_check(mid) is False


async def test_no_mesh_event_once_the_switch_is_off(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    waits = [0]

    async def off_before_the_second_check(_seconds):
        waits[0] += 1
        if waits[0] == 2:
            await meshheard.set_lookups_enabled(False)
        await asyncio.sleep(0)

    meshheard._sleep = off_before_the_second_check
    await _plan(mid)
    await _drain()
    assert len(mesh["calls"]) == 1
    # the first check only: the stopped second one does not bring "mesh 33" back
    assert [e["observers"] for e in mh.events] == [33]


async def test_byte_perfect_resend_is_refused_once_the_mesh_heard_it(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    await _plan(mid)
    await _drain()
    mc = _mc()
    with pytest.raises(HTTPException) as err:
        await _resend(mid, mc, False)
    assert err.value.status_code == 409 and "33 times" in err.value.detail
    mc.commands.send_chan_msg.assert_not_called()
    await _resend(mid, mc, True)  # Resend as new stays
    mc.commands.send_chan_msg.assert_awaited_once()
    await _drain()
    # lookups off: Resend works as before, whatever was stored
    await meshheard.set_lookups_enabled(False)
    off = _mc()
    await _resend(mid, off, False)
    off.commands.send_chan_msg.assert_awaited_once()


async def test_an_unnamed_radio_text_is_never_taken_for_a_name(mh, mesh, monkeypatch):
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_DELAY_SECONDS", 0)
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_GAP_SECONDS", 0)
    await ChannelRepository.upsert(key=CHAN, name="Public")
    now = int(time.time())
    mid = await MessageRepository.create(
        msg_type="CHAN",
        text="Harbor: meeting at 9",  # written by hand on a radio with no name
        conversation_key=CHAN,
        sender_timestamp=now,
        received_at=now,
        outgoing=True,
        sender_name=None,
        sender_key=OUR_KEY,
    )
    renamed = _mc()
    renamed.self_info = {"name": "Harbor", "public_key": OUR_KEY}
    await _watchdog(mid, renamed)
    renamed.commands.send_chan_msg.assert_not_called()
    with pytest.raises(HTTPException) as err:
        await _resend(mid, renamed, False)
    assert err.value.status_code == 409
    result = await _resend(mid, renamed, True)
    assert renamed.commands.send_chan_msg.await_args.kwargs["msg"] == "Harbor: meeting at 9"
    new = await MessageRepository.get_by_id(result.message_id)
    assert new.text == "Harbor: Harbor: meeting at 9" and new.sender_name == "Harbor"
    unnamed = _mc()
    unnamed.self_info = {"name": "", "public_key": OUR_KEY}
    await _resend(mid, unnamed, False)  # still unnamed: the very same packet
    assert unnamed.commands.send_chan_msg.await_args.kwargs["msg"] == "Harbor: meeting at 9"


async def test_switch_off_while_the_record_is_written_plans_nothing(mh, mesh, monkeypatch):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    writing, go_on = asyncio.Event(), asyncio.Event()
    store = meshheard._store

    async def slow_store(*args):
        writing.set()
        await go_on.wait()
        await store(*args)

    monkeypatch.setattr(meshheard, "_store", slow_store)
    planned = asyncio.create_task(_plan(mid))
    await writing.wait()
    await meshheard.set_lookups_enabled(False)
    await meshheard.set_lookups_enabled(True)  # on again before the write is done
    go_on.set()
    assert await planned is False
    await _drain()
    assert mesh["calls"] == []
    (item,) = await meshheard.get_many([mid])
    assert item["done"] is True
    assert await meshheard.wait_first_check(mid) is False


async def test_exact_copy_is_refused_when_the_mesh_heard_it_while_waiting_for_the_radio(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    first_check = asyncio.Event()

    async def parked(_seconds):
        await first_check.wait()

    meshheard._sleep = parked
    await _plan(mid)
    mc = _mc()
    rm = _radio_manager(mc)
    radio_free = asyncio.Event()

    @asynccontextmanager
    async def busy_radio(*_a, **_k):
        await radio_free.wait()  # another send holds the radio
        yield mc

    rm.radio_operation = busy_radio
    msg = await MessageRepository.get_by_id(mid)
    channel = await ChannelRepository.get_by_key(CHAN)
    resend = asyncio.create_task(
        message_send_service.resend_channel_message_record(
            message=msg,
            channel=channel,
            new_timestamp=False,
            radio_manager=rm,
            broadcast_fn=MagicMock(),
            error_broadcast_fn=MagicMock(),
            now_fn=time.time,
            temp_radio_slot=0,
        )
    )
    for _ in range(5):
        await asyncio.sleep(0)
    first_check.set()  # the analyzer's first answer comes in meanwhile
    for _ in range(50):
        await asyncio.sleep(0)
        if (await meshheard.get_one(mid))["observers"]:
            break
    radio_free.set()
    with pytest.raises(HTTPException) as err:
        await resend
    assert err.value.status_code == 409 and "33 times" in err.value.detail
    mc.commands.send_chan_msg.assert_not_called()
    meshheard.reset_cache()  # the parked second check


async def test_exact_copy_is_refused_when_the_mesh_heard_it_while_the_radio_was_prepared(mh, mesh):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    first_check = asyncio.Event()

    async def parked(_seconds):
        await first_check.wait()

    meshheard._sleep = parked
    await _plan(mid)
    mc = _mc()
    loading, loaded = asyncio.Event(), asyncio.Event()
    ok = MagicMock(type=EventType.OK, payload={})

    async def slow_set_channel(**_kw):  # the channel goes into a radio slot first
        loading.set()
        await loaded.wait()
        return ok

    mc.commands.set_channel = slow_set_channel
    resend = asyncio.create_task(_resend(mid, mc, False))
    await loading.wait()
    first_check.set()  # the analyzer's first answer comes in meanwhile
    for _ in range(50):
        await asyncio.sleep(0)
        if (await meshheard.get_one(mid))["observers"]:
            break
    loaded.set()
    with pytest.raises(HTTPException) as err:
        await resend
    assert err.value.status_code == 409 and "33 times" in err.value.detail
    mc.commands.send_chan_msg.assert_not_called()
    meshheard.reset_cache()  # the parked second check


async def test_a_message_deleted_during_the_last_heard_check_is_not_sent(mh, mesh, monkeypatch):
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()
    calls = []

    async def deleting_heard_count(message_id):
        calls.append(message_id)
        if len(calls) == 2:  # the last check, right before the send
            await msgdelete.delete_message(message_id)
        return 0

    monkeypatch.setattr(meshheard, "heard_count", deleting_heard_count)
    mc = _mc()
    with pytest.raises(HTTPException) as err:
        await _resend(mid, mc, False)
    assert err.value.status_code == 404 and len(calls) == 2
    mc.commands.send_chan_msg.assert_not_called()


async def test_watchdog_skips_the_resend_when_the_mesh_heard_it_during_radio_prep(
    mh, mesh, monkeypatch
):
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_DELAY_SECONDS", 0)
    monkeypatch.setattr(message_send_service, "ECHO_WATCHDOG_GAP_SECONDS", 0)
    await meshheard.set_lookups_enabled(True)
    mid = await _chan()

    async def first_check_not_heard(_message_id):
        return False  # the first check saw nothing (or timed out)

    monkeypatch.setattr(message_send_service, "_othex_mesh_heard_first", first_check_not_heard)
    heard = [0]

    async def heard_count(_message_id):
        return heard[0]

    monkeypatch.setattr(meshheard, "heard_count", heard_count)
    mc = _mc()
    ok = MagicMock(type=EventType.OK, payload={})

    async def set_channel(**_kw):
        heard[0] = 33  # the analyzer's answer lands while the channel loads
        return ok

    mc.commands.set_channel = set_channel
    await _watchdog(mid, mc)
    mc.commands.send_chan_msg.assert_not_called()


async def test_switch_off_hands_out_no_analyzer_link(mh, mesh):
    """1.2.0: a kept record carries the analyzer page link only while lookups are on."""
    await meshheard.set_lookups_enabled(True)
    async with meshheard._db().tx() as conn:
        await conn.execute(
            "INSERT INTO othex_mesh_heard (message_id, packet_hash, sent_at) VALUES (?, ?, ?)",
            (4242, "c0ffee00c0ffee00", int(meshheard._now())),
        )
    assert (await meshheard.get_one(4242))["url"] == analyzer.packet_page_url("c0ffee00c0ffee00")
    await meshheard.set_lookups_enabled(False)
    assert (await meshheard.get_one(4242))["url"] is None
    assert mesh["calls"] == []


async def test_every_switch_answer_carries_a_revision_that_only_goes_up(mh, monkeypatch):
    """1.2.0: a page drops a switch answer older than one it has (a slow read, a PUT
    whose answer comes late), so every answer and event carries the revision."""
    monkeypatch.setattr(meshheard.time, "time", lambda: 1000.0)  # a clock that stands still
    assert await meshheard.lookups_state() == (False, 0)
    on, first = await meshheard.set_lookups_state(True)
    off, second = await meshheard.set_lookups_state(False)
    assert on is True and off is False and second > first > 0
    assert mh.switch_revs == [first, second]  # the events carry it too
    async with _api() as c:
        assert (await c.get("/api/othex/analyzer/lookups")).json()["rev"] == second
        assert (await c.get("/api/othex/mesh-heard?ids=1")).json()["rev"] == second
        r = await c.put("/api/othex/analyzer/lookups", json={"enabled": True})
        assert r.json()["rev"] > second
    third = r.json()["rev"]
    # A restart reads it back, and the clock going back never lowers it.
    meshheard.reset_cache()
    monkeypatch.setattr(meshheard.time, "time", lambda: 10.0)
    assert await meshheard.lookups_state() == (True, third)
    assert (await meshheard.set_lookups_state(False))[1] == third + 1


async def test_two_changes_at_once_store_the_switch_and_revision_together(mh):
    results = await asyncio.gather(
        meshheard.set_lookups_state(True), meshheard.set_lookups_state(False)
    )
    assert results[0][1] != results[1][1]
    newest = max(results, key=lambda r: r[1])
    meshheard.reset_cache()
    assert await meshheard.lookups_state() == newest  # memory and table agree


async def test_off_at_once_holds_for_the_whole_write(mh):
    """Off goes into effect before the write; a first read of the table (the switch
    not read yet) must not turn it back on at any moment while the change runs."""
    await meshheard.set_lookups_state(True)
    meshheard.reset_cache()  # cold: this change is the first read of the table
    task = asyncio.create_task(meshheard.set_lookups_state(False))
    seen: list[tuple[bool, int]] = []
    await asyncio.sleep(0)
    while not task.done():
        assert meshheard._enabled is False
        seen.append(await meshheard.lookups_state())
        await asyncio.sleep(0)
    final = await task
    assert seen and all(on is False for on, _ in seen)
    assert await meshheard.lookups_state() == final == (False, mh.switch_revs[-1])


async def test_two_first_uses_at_once_keep_a_switch_off(mh, monkeypatch):
    """Two first uses of the table at once (a read just after the server started and a
    switch-off): the one finishing its setup second is not "another database", so the
    off that took effect at once stays, and no lookup checking meanwhile sees "on"."""
    await meshheard.set_lookups_state(True)
    meshheard.reset_cache()  # a restart: nobody has used the table yet
    real, gates = meshheard.ensure_schema, []

    async def held():
        if len(gates) < 2:  # the first two setups wait; later ones run
            gate = asyncio.Event()
            gates.append(gate)
            await gate.wait()
        await real()

    async def nothing(conn_db):
        return None

    monkeypatch.setattr(meshheard, "ensure_schema", held)
    first = asyncio.create_task(meshheard._with_table(nothing))
    second = asyncio.create_task(meshheard._with_table(nothing))
    while len(gates) < 2:
        await asyncio.sleep(0)
    meshheard._enabled = False  # the switch-off took effect at once meanwhile
    gates[0].set()
    await first
    gates[1].set()
    await second
    assert meshheard._enabled is False
    assert await meshheard.lookups_enabled() is False


async def test_every_switch_answer_says_which_run_gave_its_revision(mh):
    """A database restored from a backup has lower revisions than were handed out; the
    run id tells a page not to compare them with an answer from before."""
    async with _api() as c:
        boot = (await c.get("/api/othex/analyzer/lookups")).json()["boot"]
        assert boot and (await c.get("/api/othex/mesh-heard?ids=1")).json()["boot"] == boot
        assert (await c.put("/api/othex/analyzer/lookups", json={"enabled": True})).json()[
            "boot"
        ] == boot
    meshheard.reset_cache()  # a restart of the same database keeps going
    assert (await meshheard.lookups_state())[0] is True
    assert meshheard._boot == boot


async def test_an_on_stored_while_an_off_waits_never_lets_a_lookup_out(mh, monkeypatch):
    """An "on" still being stored when a switch-off comes: the off waits for its turn,
    and the "on" finishing first must not turn lookups back on meanwhile."""
    await meshheard.set_lookups_state(False)
    real, gate, held = meshheard._with_table, asyncio.Event(), []

    async def slow(fn):
        if not held and getattr(fn, "__name__", "") == "q" and gate is not None:
            held.append(fn)
            await gate.wait()
        return await real(fn)

    monkeypatch.setattr(meshheard, "_with_table", slow)
    turn_on = asyncio.create_task(meshheard.set_lookups_state(True))
    while not held:
        await asyncio.sleep(0)
    turn_off = asyncio.create_task(meshheard.set_lookups_state(False))
    await asyncio.sleep(0)
    gate.set()
    seen = []
    while not turn_off.done():
        seen.append(meshheard._enabled)
        await asyncio.sleep(0)
    assert (await turn_on)[0] is False
    assert (await turn_off)[0] is False
    assert seen and all(on is False for on in seen)
    assert await meshheard.lookups_state() == (False, mh.switch_revs[-1])


def test_a_later_run_says_so_in_its_id():
    """Pages tell an old run's late answer from the new run's word by when each began."""
    first = meshheard._new_boot()
    later = meshheard._new_boot(first)
    assert int(later.split(".")[0]) > int(first.split(".")[0])


class _Handshake(httpx.AsyncBaseTransport):
    """The analyzer behind a slow handshake: a request counts as sent once connected."""

    def __init__(self) -> None:
        self.connecting = asyncio.Event()
        self.connected = asyncio.Event()
        self.sent: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.connecting.set()
        await self.connected.wait()
        self.sent.append(request)
        return httpx.Response(200, json={"packet": None, "observations": [], "nodes": []})


@pytest.mark.parametrize("which", ["packet", "nodes"])
async def test_a_switch_off_stops_a_lookup_still_connecting(mh, monkeypatch, which):
    """Turned off while a lookup is still connecting: by the time the off answers,
    the lookup is stopped, its request never goes out, and it answers "off"."""
    await meshheard.set_lookups_state(True)
    analyzer.clear_cache()
    net = _Handshake()
    monkeypatch.setattr(analyzer, "_transport", net)
    if which == "packet":
        task = asyncio.create_task(analyzer.lookup_packet("c0ffee00c0ffee00"))
    else:
        task = asyncio.create_task(analyzer.search_nodes("gull"))
    await asyncio.wait_for(net.connecting.wait(), 5)
    on, _rev = await meshheard.set_lookups_state(False)
    assert on is False and task.done()
    net.connected.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert net.sent == []
    assert (await task)["lookups_off"] is True


async def test_a_lookup_whose_caller_goes_away_is_still_cancelled(mh, monkeypatch):
    await meshheard.set_lookups_state(True)
    analyzer.clear_cache()
    net = _Handshake()
    monkeypatch.setattr(analyzer, "_transport", net)
    task = asyncio.create_task(analyzer.lookup_packet("c0ffee00c0ffee00"))
    await asyncio.wait_for(net.connecting.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not analyzer._in_flight and net.sent == []


async def test_a_lookup_started_while_a_switch_off_waits_sends_nothing(mh, monkeypatch):
    """A lookup asked while a switch-off is still stopping the ones on the way sees
    the switch off at once: it never connects."""
    await meshheard.set_lookups_state(True)
    analyzer.clear_cache()
    net = _Handshake()
    monkeypatch.setattr(analyzer, "_transport", net)
    first = asyncio.create_task(analyzer.lookup_packet("c0ffee00c0ffee00"))
    await asyncio.wait_for(net.connecting.wait(), 5)
    net.connecting.clear()
    off = asyncio.create_task(meshheard.set_lookups_state(False))
    await asyncio.sleep(0)  # the off is stopping the first lookup now
    second = await analyzer.lookup_packet("0ddba11c0ffee000")
    assert second["lookups_off"] is True and not net.connecting.is_set()
    assert (await off)[0] is False and (await first)["lookups_off"] is True
    net.connected.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert net.sent == []
