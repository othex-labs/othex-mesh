"""Othex 1.2.0 mesh stats: capture, backfill, DM delivery, rollup and retention.

Packets here are built by hand and fed in as the raw_packet broadcast would;
nothing goes on air. Nodes are fictional, placed in open ocean.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections import deque

import httpx
import pytest
from fastapi import FastAPI
from nacl.signing import SigningKey

from app.othex import channel_slots, dbmaint, meshobs, paths
from app.services import dm_ack_tracker


def key(prefix: str) -> str:
    return (prefix + "0" * 64)[:64]


SENDER_SEED = bytes.fromhex("004f") * 16  # a made-up test key, prefix 5e
SENDER = SigningKey(SENDER_SEED).verify_key.encode().hex()
R1 = key("aa11")
R2 = key("bb22")
ME = {"public_key": key("4d"), "name": "Deck Radio", "type": 1, "lat": -40.30, "lon": -130.40}

CONTACTS = [
    (SENDER, "Buoy Seven", 1, -40.00, -130.10, -1),
    (R1, "Swell Relay", 2, -40.10, -130.20, None),
    (R2, "Kelp Relay", 2, -40.20, -130.30, None),
    (key("cc33"), "Buoy Seven", 1, -40.05, -130.15, None),  # same name: not unique
    (key("dd44"), "Tide Gauge", 1, -40.06, -130.16, 2),
]

NOW = 1_900_000_000


def advert_body(stamp: int = 0, name: str = "Buoy Seven", seed: bytes = SENDER_SEED) -> str:
    """A signed advert payload: key, time, signature, then a chat node's name."""
    signer = SigningKey(seed)
    pub = signer.verify_key.encode()
    when = stamp.to_bytes(4, "little")
    app = bytes([0x81]) + name.encode()
    sig = signer.sign(pub + when + app[:32]).signature
    return (pub + when + sig + app).hex()


def advert(path_hex: str = "", hash_size: int = 1, route: int = 1, body: str = "") -> str:
    """A flood (or direct) advert: header, path byte, path, then the signed payload."""
    hops = len(path_hex) // (2 * hash_size)
    header = (4 << 2) | route
    path_byte = ((hash_size - 1) << 6) | hops
    return bytes([header, path_byte]).hex() + path_hex + (body or advert_body())


def grp_text(path_hex: str = "", hash_size: int = 1, salt: int = 0) -> str:
    hops = len(path_hex) // (2 * hash_size)
    return (
        bytes([(5 << 2) | 1, ((hash_size - 1) << 6) | hops]).hex()
        + path_hex
        + (bytes([salt]) * 24).hex()
    )


def broadcast(data_hex: str, at: int = NOW, snr=5.5, rssi=-90, **info) -> dict:
    return {
        "id": 1,
        "observation_id": 1,
        "timestamp": at,
        "data": data_hex,
        "payload_type": "X",
        "snr": snr,
        "rssi": rssi,
        "decrypted": bool(info),
        "decrypted_info": info or None,
    }


@pytest.fixture
async def sdb(test_db, monkeypatch):
    meshobs.reset_cache()
    monkeypatch.setattr(meshobs, "db", test_db)
    monkeypatch.setattr(paths, "db", test_db)
    monkeypatch.setattr(meshobs, "_self_node", lambda: dict(ME))
    monkeypatch.setattr(meshobs, "_now", lambda: float(NOW))
    async with test_db.tx() as conn:
        for k, name, typ, lat, lon, dpl in CONTACTS:
            await conn.execute(
                "INSERT INTO contacts (public_key, name, type, lat, lon, last_seen,"
                " direct_path_len) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (k, name, typ, lat, lon, NOW - 60, dpl),
            )
    yield test_db
    meshobs.reset_cache()


async def rows(test_db, where: str = "1") -> list[dict]:
    async with test_db.readonly() as conn:
        async with conn.execute(f"SELECT * FROM othex_obs WHERE {where} ORDER BY id") as cur:
            return [dict(r) for r in await cur.fetchall()]


# ------------------------------------------------------------------ parsing


def test_parse_obs_reads_the_envelope():
    row = meshobs.parse_obs(NOW, advert("aa11bb22", hash_size=2), 4.25, -101, None)
    assert row is not None
    assert row["ptype"] == "ADVERT" and row["route"] == "flood"
    assert row["hash_size"] == 2 and row["hops"] == 2 and row["path_hex"] == "aa11bb22"
    assert row["src_key"] == SENDER
    assert len(row["payload_hash"]) == 16 and row["payload_hash"] == row["payload_hash"].lower()
    assert (row["snr"], row["rssi"], row["radio_id"]) == (4.25, -101, None)


def test_parse_obs_direct_has_no_hop_count_and_bad_input_is_skipped():
    row = meshobs.parse_obs(NOW, advert("aa", route=2))
    assert row["route"] == "direct" and row["hops"] is None
    dm = meshobs.parse_obs(NOW, grp_text(), contact_key=SENDER.upper())
    assert dm["src_key"] == SENDER and dm["ptype"] == "GROUP_TEXT"
    assert meshobs.parse_obs(NOW, "zz") is None
    assert meshobs.parse_obs(NOW, "15") is None  # too short for a packet


def test_a_broken_or_forged_advert_has_no_sender():
    good = advert_body()
    flipped = good[:80] + ("0" if good[80] != "0" else "1") + good[81:]  # signature bit
    for body in (good[:150], flipped, good[:64] + "00" * 70):  # cut short, forged, unsigned
        row = meshobs.parse_obs(NOW, advert(body=body))
        assert row["ptype"] == "ADVERT" and row["src_key"] is None
    assert meshobs.parse_obs(NOW, advert())["src_key"] == SENDER
    assert meshobs.parse_obs(NOW, advert(body=flipped))["src_key"] is None  # remembered


# ------------------------------------------------------------------ capture


def test_offer_is_a_no_op_until_capture_starts():
    meshobs.reset_cache()
    meshobs.offer(broadcast(advert()))
    assert meshobs.capture_counts()["queued"] == 0


def test_full_queue_drops_the_oldest_and_counts_it(monkeypatch):
    meshobs.reset_cache()
    monkeypatch.setattr(meshobs, "_queue", deque(maxlen=3))
    monkeypatch.setattr(meshobs, "QUEUE_MAX", 3)
    monkeypatch.setattr(meshobs, "_capturing", True)
    for i in range(5):
        meshobs.offer(broadcast(advert(), at=NOW + i))
    counts = meshobs.capture_counts()
    assert counts["queued"] == 3 and counts["dropped"] == 2 and counts["offered"] == 5
    assert [q[0] for q in meshobs._queue] == [NOW + 2, NOW + 3, NOW + 4]
    meshobs.offer(None)  # type: ignore[arg-type]  # a broken event never raises
    assert meshobs.capture_counts()["failed"] == 1


async def test_flush_writes_resolved_rows(sdb, monkeypatch):
    monkeypatch.setattr(meshobs, "_capturing", True)
    meshobs.offer(broadcast(advert("aa11bb22", hash_size=2)))
    meshobs.offer(broadcast(advert(), at=NOW + 1, snr=9.0))
    token = meshobs.current_radio.set(3)
    try:
        meshobs.offer(broadcast(advert("aa11", hash_size=2), at=NOW + 2))
    finally:
        meshobs.current_radio.reset(token)
    meshobs.offer(broadcast("nonsense"))
    assert await meshobs.flush() == 3
    two, zero, extra = await rows(sdb)
    assert json.loads(two["repeaters_json"]) == [R1, R2]
    assert two["last_hop_key"] == R2 and two["ambiguous"] == 0 and two["hops"] == 2
    assert zero["last_hop_key"] == SENDER and zero["repeaters_json"] is None  # heard direct
    assert zero["hops"] == 0 and zero["snr"] == 9.0
    assert extra["radio_id"] == 3 and extra["last_hop_key"] == R1
    assert meshobs.capture_counts()["written"] == 3


async def test_channel_sender_is_known_by_a_unique_name(sdb, monkeypatch):
    monkeypatch.setattr(meshobs, "_capturing", True)
    meshobs.offer(broadcast(grp_text(salt=1), sender="Tide Gauge", message="hi"))
    meshobs.offer(broadcast(grp_text(salt=2), sender="Buoy Seven", message="hi"))
    await meshobs.flush()
    known, unsure = await rows(sdb)
    assert known["src_key"] == key("dd44") and known["last_hop_key"] == key("dd44")
    assert unsure["src_key"] is None  # two contacts share that name


def dm(to: str, sent_by: str) -> str:
    """A direct text message: header, path byte, then to and from hashes and filler."""
    return bytes([(2 << 2) | 1, 0]).hex() + to[:2] + sent_by[:2] + "00" * 20


def test_our_own_dm_heard_back_names_no_sender():
    theirs = meshobs.parse_obs(NOW, dm(ME["public_key"], key("dd44")), contact_key=key("dd44"))
    ours = meshobs.parse_obs(NOW, dm(key("dd44"), ME["public_key"]), contact_key=key("dd44"))
    same = meshobs.parse_obs(NOW, dm(key("dd44"), key("dd99")), contact_key=key("dd44"))
    assert theirs["src_key"] == key("dd44") and theirs["ptype"] == "TEXT_MESSAGE"
    assert ours["src_key"] is None
    assert same["src_key"] is None  # both hashes alike: cannot tell


async def test_our_own_dm_heard_back_is_not_counted_for_its_recipient(sdb, monkeypatch):
    monkeypatch.setattr(meshobs, "_capturing", True)
    echo = dm(key("dd44"), ME["public_key"])
    meshobs.offer(broadcast(echo, contact_key=key("dd44"), sender="Tide Gauge", message="hi"))
    await meshobs.flush()
    (row,) = await rows(sdb)
    assert row["src_key"] is None and row["last_hop_key"] is None


async def test_unknown_prefix_marks_the_row_ambiguous(sdb, monkeypatch):
    monkeypatch.setattr(meshobs, "_capturing", True)
    meshobs.offer(broadcast(advert("ee")))
    await meshobs.flush()
    (row,) = await rows(sdb)
    assert row["ambiguous"] == 1 and json.loads(row["repeaters_json"]) == [None]
    assert row["last_hop_key"] is None


async def test_raw_packet_broadcast_feeds_the_queue(monkeypatch):
    from app import websocket

    seen = []
    monkeypatch.setattr(meshobs, "offer", seen.append)

    async def nothing(*_a, **_k):
        return None

    from app.fanout.manager import fanout_manager

    monkeypatch.setattr(websocket.ws_manager, "broadcast", nothing)
    monkeypatch.setattr(fanout_manager, "broadcast_raw", nothing)
    data = broadcast(advert())
    websocket.broadcast_event("raw_packet", data)
    websocket.broadcast_event("raw_packet", data, realtime=False)  # history: not heard now
    assert seen == [data]


# ----------------------------------------------------------------- backfill


async def test_backfill_once_from_stored_message_paths(sdb):
    await meshobs.start_capture()
    async with sdb.tx() as conn:
        for text, mtype, conv, sender, plist, at, out in [
            ("a", "CHAN", "00" * 16, SENDER, [{"path": "aa11bb22", "path_len": 2}], NOW - 50, 0),
            (
                "b",
                "PRIV",
                SENDER,
                None,
                [{"path": "", "received_at": NOW - 40, "snr": 2.0}],
                NOW - 40,
                0,
            ),
            ("c", "CHAN", "00" * 16, SENDER, [{"path": "aa"}], NOW - 30, 1),  # our own send
            ("d", "CHAN", "00" * 16, SENDER, [{"path": "aa"}], NOW + 5, 0),  # heard live
        ]:
            await conn.execute(
                "INSERT INTO messages (type, conversation_key, text, received_at, paths,"
                " outgoing, sender_key) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (mtype, conv, text, at, json.dumps(plist), out, sender),
            )
    assert await meshobs.backfill() == 2
    chan, dm = await rows(sdb)
    assert chan["route"] == "flood" and chan["hops"] == 2 and chan["hash_size"] == 2
    assert chan["last_hop_key"] == R2 and chan["at"] == NOW - 50
    assert dm["src_key"] == SENDER and dm["route"] is None and dm["hops"] is None
    assert dm["snr"] == 2.0
    assert await meshobs.backfill() == 0  # only once


async def _stored_msg(test_db, plist, mtype="CHAN", at=NOW - 50, raw=None) -> int:
    async with test_db.tx() as conn:
        cur = await conn.execute(
            "INSERT INTO messages (type, conversation_key, text, received_at, paths,"
            " outgoing, sender_key) VALUES (?, ?, ?, ?, ?, 0, ?)",
            (
                mtype,
                "00" * 16 if mtype == "CHAN" else SENDER,
                f"m{at}",
                at,
                json.dumps(plist),
                SENDER,
            ),
        )
        mid = int(cur.lastrowid)
        await cur.close()
        if raw:
            await conn.execute(
                "INSERT INTO raw_packets (timestamp, data, message_id) VALUES (?, ?, ?)",
                (at, bytes.fromhex(raw), mid),
            )
    return mid


async def test_backfill_uses_the_packets_hash_size_and_identity(sdb):
    await meshobs.start_capture()
    # two copies of one 2-byte-hop message (path_len not stored), one with no packet kept
    await _stored_msg(
        sdb, [{"path": "aa11bb22"}, {"path": "aa11"}], raw=grp_text("aa11bb22", hash_size=2)
    )
    await _stored_msg(sdb, [{"path": "aa"}, {"path": "aa"}], at=NOW - 40)
    assert await meshobs.backfill() == 4
    two, one, a, b = await rows(sdb)
    assert (two["hops"], two["hash_size"], one["hops"]) == (2, 2, 1)
    assert two["last_hop_key"] == R2 and one["last_hop_key"] == R1
    assert two["payload_hash"] == one["payload_hash"] and len(two["payload_hash"]) == 16
    assert a["payload_hash"] == b["payload_hash"] != two["payload_hash"]
    stats = {(k, m): n for _d, k, m, n, *_ in meshobs.rollup_rows(await rows(sdb))}
    assert stats[("*", "heard")] == 4 and stats[("*", "packets")] == 2


async def test_interrupted_backfill_resumes_without_duplicates(sdb, monkeypatch):
    await meshobs.start_capture()
    for i in range(3):
        await _stored_msg(sdb, [{"path": "aa", "path_len": 1}], at=NOW - 50 + i)
    monkeypatch.setattr(meshobs, "BACKFILL_CHUNK", 1)
    real, calls = meshobs._insert, []

    async def stop_on_second(rs, progress=None):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("stopped")
        await real(rs, progress)

    monkeypatch.setattr(meshobs, "_insert", stop_on_second)
    with pytest.raises(RuntimeError):
        await meshobs.backfill()
    assert len(await rows(sdb)) == 1
    monkeypatch.setattr(meshobs, "_insert", real)
    assert await meshobs.backfill() == 2
    assert [r["at"] for r in await rows(sdb)] == [NOW - 50, NOW - 49, NOW - 48]


async def test_failed_backfill_is_tried_again_on_a_later_pass(sdb, monkeypatch):
    monkeypatch.setattr(meshobs, "MAINTAIN_EVERY", 0)
    tries, passes = [], []

    async def flaky():
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("busy")
        return 0

    async def upkeep():
        passes.append(1)
        if len(passes) == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(meshobs, "backfill", flaky)
    monkeypatch.setattr(meshobs, "maintain", upkeep)
    with pytest.raises(asyncio.CancelledError):
        await meshobs._maintain_loop()
    assert len(tries) == 2 and len(passes) == 3  # upkeep waited for the backfill


async def test_upkeep_runs_after_a_few_failed_backfills(sdb, monkeypatch):
    monkeypatch.setattr(meshobs, "MAINTAIN_EVERY", 0)
    tries, passes = [], []

    async def broken():
        tries.append(1)
        raise RuntimeError("bad row")

    async def upkeep():
        passes.append(len(tries))
        if len(passes) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(meshobs, "backfill", broken)
    monkeypatch.setattr(meshobs, "maintain", upkeep)
    with pytest.raises(asyncio.CancelledError):
        await meshobs._maintain_loop()
    assert passes == [meshobs.BACKFILL_TRIES, meshobs.BACKFILL_TRIES + 1]


# -------------------------------------------------------------- DM delivery


@pytest.fixture
def tracker(monkeypatch):
    monkeypatch.setattr(dm_ack_tracker, "track_pending_ack", dm_ack_tracker.track_pending_ack)
    monkeypatch.setattr(dm_ack_tracker, "pop_pending_ack", dm_ack_tracker.pop_pending_ack)
    monkeypatch.setattr(dm_ack_tracker, "_pending_acks", {})
    monkeypatch.setattr(dm_ack_tracker, "_buffered_acks", {})
    meshobs.install_ack_tracking()
    meshobs.install_ack_tracking()  # idempotent
    yield


async def _dm(test_db, conv: str = SENDER) -> int:
    async with test_db.tx() as conn:
        cur = await conn.execute(
            "INSERT INTO messages (type, conversation_key, text, received_at, outgoing)"
            " VALUES ('PRIV', ?, 'ping', ?, 1)",
            (conv, NOW),
        )
        mid = cur.lastrowid
        await cur.close()
    return int(mid)


async def dm_rows(test_db) -> list[dict]:
    async with test_db.readonly() as conn:
        async with conn.execute("SELECT * FROM othex_dm_delivery ORDER BY message_id") as cur:
            return [dict(r) for r in await cur.fetchall()]


async def test_dm_send_retry_and_ack_are_recorded(sdb, tracker, monkeypatch):
    from app import event_handlers

    mid = await _dm(sdb, key("dd44"))
    assert event_handlers.track_pending_ack("a1a1a1a1", mid, 5000) is False
    monkeypatch.setattr(meshobs, "_now", lambda: NOW + 4.0)
    dm_ack_tracker.track_pending_ack("b2b2b2b2", mid, 5000)  # the retry
    monkeypatch.setattr(meshobs, "_now", lambda: NOW + 5.5)
    assert dm_ack_tracker.pop_pending_ack("b2b2b2b2") == mid
    assert dm_ack_tracker.pop_pending_ack("ffffffff") is None
    await meshobs.flush()
    (row,) = await dm_rows(sdb)
    assert row["contact_key"] == key("dd44") and row["hops"] == 2
    assert row["attempts"] == 2
    assert row["sent_ms"] == NOW * 1000 and row["last_sent_ms"] == (NOW + 4) * 1000
    assert row["acked_ms"] == int((NOW + 5.5) * 1000) and row["rtt_ms"] == 1500


async def test_dm_ack_before_registration_and_flood_route(sdb, tracker):
    mid = await _dm(sdb)  # this contact's route is flood (-1)
    dm_ack_tracker.buffer_unmatched_ack("c3c3c3c3")
    assert dm_ack_tracker.track_pending_ack("c3c3c3c3", mid, 5000) is True
    lost = await _dm(sdb)
    dm_ack_tracker.track_pending_ack("d4d4d4d4", lost, 5000)
    await meshobs.flush()
    acked, unacked = await dm_rows(sdb)
    assert acked["hops"] is None and acked["rtt_ms"] == 0 and acked["acked_ms"] is not None
    assert unacked["acked_ms"] is None and unacked["attempts"] == 1


async def _settle() -> None:
    """Let the route reads started at send time finish."""
    for _ in range(200):
        if all(t.done() for t in getattr(meshobs, "_dm_routes", {}).values()):
            return
        await asyncio.sleep(0.01)


async def test_dm_route_is_the_one_it_was_sent_on(sdb, tracker):
    mid = await _dm(sdb, key("dd44"))  # sent over its 2-hop route
    dm_ack_tracker.track_pending_ack("f6f6f6f6", mid, 5000)
    await _settle()
    async with sdb.tx() as conn:  # the path is reset before the next flush
        await conn.execute(
            "UPDATE contacts SET direct_path_len = -1 WHERE public_key = ?", (key("dd44"),)
        )
    await meshobs.flush()
    (row,) = await dm_rows(sdb)
    assert row["contact_key"] == key("dd44") and row["hops"] == 2
    assert not meshobs._dm_routes  # written: nothing kept


class _Sent:
    """A radio's reply to a DM send: type 1 = it flooded, 0 = it went direct."""

    def __init__(self, flooded: bool):
        from meshcore import EventType

        self.type = EventType.MSG_SENT
        self.payload = {"type": 1 if flooded else 0, "expected_ack": bytes.fromhex("a7a7a7a7")}


async def test_dm_forced_flood_is_recorded_as_flood(sdb, tracker):
    from app.services import message_send

    mid = await _dm(sdb, key("dd44"))  # its learned route is 2 hops
    sent_to = {"public_key": key("dd44"), "out_path": "", "out_path_len": -1}
    await message_send._apply_direct_message_ack_tracking(
        result=_Sent(flooded=True),
        message_id=mid,
        track_pending_ack_fn=dm_ack_tracker.track_pending_ack,
        broadcast_fn=lambda *a, **k: None,
        sent_to=sent_to,
    )
    await meshobs.flush()
    (row,) = await dm_rows(sdb)
    assert row["contact_key"] == key("dd44") and row["hops"] is None


async def test_dm_route_of_the_radio_that_sent_it(sdb, tracker):
    from app.services import message_send

    mid = await _dm(sdb, key("dd44"))  # the main radio knows 2 hops; this one 1
    sent_to = {"public_key": key("dd44").upper(), "out_path": "aa", "out_path_len": 1}
    await message_send._apply_direct_message_ack_tracking(
        result=_Sent(flooded=False),
        message_id=mid,
        track_pending_ack_fn=dm_ack_tracker.track_pending_ack,
        broadcast_fn=lambda *a, **k: None,
        sent_to=sent_to,
    )
    # the retry goes out after a path reset: the first send's route is kept
    sent_to = {"public_key": key("dd44"), "out_path": "", "out_path_len": -1}
    meshobs.note_dm_route(mid, sent_to, _Sent(flooded=True))
    await meshobs.flush()
    (row,) = await dm_rows(sdb)
    assert row["contact_key"] == key("dd44") and row["hops"] == 1
    assert not meshobs._dm_routes


async def test_dm_route_read_honors_an_override(sdb, tracker):
    async with sdb.tx() as conn:  # forced flood over a learned 2-hop route
        await conn.execute(
            "UPDATE contacts SET route_override_len = -1 WHERE public_key = ?", (key("dd44"),)
        )
    flood = await _dm(sdb, key("dd44"))
    dm_ack_tracker.track_pending_ack("e1e1e1e1", flood, 5000)
    await meshobs.flush()
    async with sdb.tx() as conn:  # now forced over 3 hops
        await conn.execute(
            "UPDATE contacts SET route_override_len = 3, route_override_path = 'aabbcc'"
            " WHERE public_key = ?",
            (key("dd44"),),
        )
    forced = await _dm(sdb, key("dd44"))
    dm_ack_tracker.track_pending_ack("e2e2e2e2", forced, 5000)
    await meshobs.flush()
    first, second = await dm_rows(sdb)
    assert first["hops"] is None and second["hops"] == 3


# ------------------------------------------------------------------- rollup


def _row(at, src=None, last=None, reps=None, hops=None, path="", h=None, snr=None, rssi=None):
    return {
        "at": at,
        "payload_hash": h,
        "ptype": "ADVERT",
        "route": "flood" if hops is not None else "direct",
        "hash_size": 1,
        "hops": hops,
        "path_hex": path,
        "snr": snr,
        "rssi": rssi,
        "radio_id": None,
        "src_key": src,
        "last_hop_key": last,
        "repeaters_json": json.dumps(reps) if reps else None,
        "ambiguous": 0,
    }


def test_rollup_rows_per_node_and_network():
    base = int(time.mktime(time.strptime("2030-03-04 10:00", "%Y-%m-%d %H:%M")))
    data = [
        _row(base, SENDER, R1, [R1], 1, "aa", "h1", 3.0, -95),
        _row(base + 5, SENDER, R2, [R1, R2], 2, "aabb", "h1", 1.0, -105),  # same packet again
        _row(base + 600, SENDER, R2, [R1, R2], 2, "aabb", "h2", 2.0, -100),
        _row(base + 1800, SENDER, SENDER, None, 0, "", "h3", 8.0, -80),
    ]
    out = {
        (k, m): (n, p50, lo, hi, avg) for d, k, m, n, p50, lo, hi, avg in meshobs.rollup_rows(data)
    }
    assert {d for d, *_ in meshobs.rollup_rows(data)} == {"2030-03-04"}
    assert out[(SENDER, "heard")][0] == 4 and out[(SENDER, "packets")][0] == 3
    assert out[(SENDER, "hops")] == (4, 1.5, 0.0, 2.0, 1.25)
    assert out[(SENDER, "heard_by")][0] == 3  # R1, R2 and itself
    assert out[(SENDER, "routes")][0] == 3
    assert out[(SENDER, "route_changes")][0] == 2  # aa -> aabb -> direct
    assert out[(SENDER, "snr")] == (1, 8.0, 8.0, 8.0, 8.0)  # only as the last hop
    assert out[(R2, "last_hop")][0] == 2 and out[(R2, "snr")][1] == 1.5
    assert out[(R1, "carried")][0] == 3 and out[(R2, "carried")][0] == 2
    assert out[(SENDER, "seen")][2:4] == (float(base), float(base + 1800))
    assert out[(SENDER, "gap")] == (3, 595.0, 5.0, 1200.0, 600.0)
    assert out[("*", "heard")][0] == 4 and out[("*", "packets")][0] == 3
    assert out[("*", "hops:2")][0] == 2 and out[("*", "hops:0")][0] == 1
    assert out[("*", "rssi")][2:4] == (-105.0, -80.0)


def test_route_changes_counts_first_copies_only():
    rs = [
        _row(1, hops=1, path="aa", h="x"),
        _row(2, hops=2, path="bbaa", h="x"),  # later copy of the same packet
        _row(3, hops=1, path="aa", h="y"),
        _row(4, hops=1, path="cc", h="z"),
    ]
    assert meshobs.route_changes(rs) == 1


async def _put_obs(test_db, *ats: int) -> None:
    async with test_db.tx() as conn:
        for at in ats:
            await conn.execute(
                "INSERT INTO othex_obs (at, ptype, route, hops, path_hex, src_key, last_hop_key)"
                " VALUES (?, 'ADVERT', 'flood', 0, '', ?, ?)",
                (at, SENDER, SENDER),
            )


async def test_rollup_catches_up_finished_days_once(sdb):
    await meshobs.ensure_schema()
    await _put_obs(sdb, NOW - 3 * 86400, NOW - 2 * 86400, NOW - 2 * 86400 + 60, NOW)
    rolled = await meshobs.rollup_catch_up()
    today = meshobs.day_of(NOW)
    assert today not in rolled and len(rolled) >= 3
    assert rolled[0] == meshobs.day_of(NOW - 3 * 86400)
    assert await meshobs.rollup_catch_up() == []
    two_days = meshobs.day_of(NOW - 2 * 86400)
    daily = {(r["day"], r["metric"]): r for r in await meshobs.daily_rows(SENDER, "2000-01-01")}
    assert daily[(two_days, "heard")]["n"] == 2
    assert (today, "heard") not in daily  # today is rolled live
    assert (await meshobs.rollup_day(two_days)) > 0  # rebuilding a day replaces it
    again = await meshobs.daily_rows(SENDER, two_days)
    assert len([r for r in again if r["day"] == two_days and r["metric"] == "heard"]) == 1


async def test_rows_written_after_a_days_rollup_are_rolled_in(sdb):
    await meshobs.ensure_schema()
    yesterday = meshobs.day_of(NOW - 86400)
    start, _ = meshobs.day_bounds(yesterday)
    await _put_obs(sdb, start + 100, NOW)
    assert await meshobs.rollup_catch_up() == [yesterday]
    await _put_obs(sdb, start + 86399)  # queued before midnight, written after the rollup
    await _put_obs(sdb, NOW - 40 * 86400)  # a clock set back past the keep window
    assert await meshobs.rollup_catch_up() == [yesterday, meshobs.day_of(NOW - 40 * 86400)]
    daily = {r["metric"]: r for r in await meshobs.daily_rows(SENDER, yesterday)}
    assert daily["heard"]["n"] == 2
    assert await meshobs.rollup_catch_up() == []  # nothing new since


# ---------------------------------------------------------------- retention


async def test_prune_keeps_each_table_its_window(sdb, monkeypatch):
    monkeypatch.setattr(meshobs, "PRUNE_CHUNK", 2)
    await meshobs.ensure_schema()
    y_start, _ = meshobs.day_bounds(meshobs.day_of(NOW - 86400))
    await _put_obs(sdb, *(NOW - 40 * 86400 + i for i in range(5)), y_start - 60, y_start + 1)
    async with sdb.tx() as conn:
        for day in (meshobs.day_of(NOW - 401 * 86400), meshobs.day_of(NOW - 10 * 86400)):
            await conn.execute(
                "INSERT INTO othex_stats_daily (day, key, metric, n) VALUES (?, '*', 'heard', 1)",
                (day,),
            )
        for mid, days in ((1, 366), (2, 30)):
            await conn.execute(
                "INSERT INTO othex_dm_delivery (message_id, sent_ms) VALUES (?, ?)",
                (mid, (NOW - days * 86400) * 1000),
            )
    assert (await meshobs.prune())["obs"] == 0  # no rollup has seen them yet
    await meshobs._set_setting(meshobs.ROLLED_ID_SETTING, "1000")  # now one has
    assert await meshobs.prune() == {
        "obs": 5,
        "daily": 0,
        "dm_delivery": 0,
        "kept_aside": 0,
    }
    assert len(await rows(sdb)) == 2
    await meshobs._set_setting(meshobs.KEEP_SETTING, "1")
    assert (await meshobs.prune())["obs"] == 1  # yesterday stays whole, past 24 h or not
    assert [r["at"] for r in await rows(sdb)] == [y_start + 1]


async def test_prune_keeps_the_newest_messages_kept_aside(sdb, monkeypatch):
    monkeypatch.setattr(channel_slots, "UNPLACED_KEEP_MAX", 3)
    monkeypatch.setattr(channel_slots, "_db", lambda: sdb)
    await meshobs.ensure_schema()
    assert (await meshobs.prune())["kept_aside"] == 0  # no table yet
    ages = (91, 89, 60, 30, 0)
    async with sdb.tx() as conn:
        for days in ages:
            await conn.execute(
                "INSERT INTO othex_unplaced (radio, slot, text, received_at) VALUES ('', 1, ?, ?)",
                (str(days), NOW - days * 86400),
            )

    async def left() -> list[str]:
        async with sdb.readonly() as conn:
            async with conn.execute("SELECT text FROM othex_unplaced ORDER BY id") as cur:
                return [r[0] for r in await cur.fetchall()]

    assert (await meshobs.prune())["kept_aside"] == 2  # one too old, one over the limit
    assert await left() == ["60", "30", "0"]
    assert (await meshobs.prune())["kept_aside"] == 0


async def test_a_prune_cut_short_still_marks_its_cutoff(sdb, monkeypatch):
    monkeypatch.setattr(meshobs, "PRUNE_CHUNK", 2)
    await meshobs.ensure_schema()
    await _put_obs(sdb, *(NOW - 40 * 86400 + i for i in range(5)))
    await meshobs._set_setting(meshobs.ROLLED_ID_SETTING, "1000")  # all rolled
    real = meshobs._with_table

    async def cut_short(q):  # the database locks up once the first chunk is gone
        if len(await rows(sdb)) == 3:
            raise RuntimeError("database is locked")
        return await real(q)

    monkeypatch.setattr(meshobs, "_with_table", cut_short)
    with pytest.raises(RuntimeError):
        await meshobs.prune()
    assert len(await rows(sdb)) == 3  # some rows already gone
    monkeypatch.setattr(meshobs, "_with_table", real)
    cutoff = meshobs.obs_cutoff(NOW, await meshobs.obs_keep_days())
    assert await meshobs._get_setting(meshobs.PRUNED_SETTING) == str(cutoff)


async def test_a_late_row_counts_with_one_day_kept(sdb, monkeypatch):
    await meshobs.ensure_schema()
    await meshobs._set_setting(meshobs.KEEP_SETTING, "1")
    today_start, _ = meshobs.day_bounds(meshobs.day_of(NOW))
    yesterday = meshobs.day_of(today_start - 1)
    y_start, _ = meshobs.day_bounds(yesterday)
    await _put_obs(sdb, y_start + 60, today_start - 30)
    monkeypatch.setattr(meshobs, "_now", lambda: float(today_start + 300))
    await meshobs.maintain()  # just after midnight: yesterday rolled, then pruned
    await _put_obs(sdb, today_start - 2)  # queued before midnight, written after
    monkeypatch.setattr(meshobs, "_now", lambda: float(today_start + 3900))
    await meshobs.maintain()  # the next hour: past 24 h for its first rows
    daily = {r["metric"]: r for r in await meshobs.daily_rows(SENDER, yesterday)}
    assert daily["heard"]["n"] == 3


async def test_late_rows_count_after_a_restart_the_next_day_with_one_day_kept(sdb, monkeypatch):
    await meshobs.ensure_schema()
    await meshobs._set_setting(meshobs.KEEP_SETTING, "1")
    today_start, _ = meshobs.day_bounds(meshobs.day_of(NOW))
    yesterday = meshobs.day_of(today_start - 1)
    y_start, _ = meshobs.day_bounds(yesterday)
    await _put_obs(sdb, y_start + 60, today_start - 30)
    monkeypatch.setattr(meshobs, "_now", lambda: float(today_start + 300))
    await meshobs.maintain()  # just after midnight: yesterday rolled
    await _put_obs(sdb, today_start - 2)  # queued before midnight, written after; then stopped
    monkeypatch.setattr(meshobs, "_now", lambda: float(today_start + 86400 + 300))
    await meshobs.maintain()  # started again the next day: rolled again before the prune
    daily = {r["metric"]: r for r in await meshobs.daily_rows(SENDER, yesterday)}
    assert daily["heard"]["n"] == 3
    assert all(r["at"] >= today_start for r in await rows(sdb))  # and then pruned


async def test_a_clock_set_forward_during_upkeep_never_prunes_a_day_not_rolled(sdb, monkeypatch):
    await meshobs.ensure_schema()
    await meshobs._set_setting(meshobs.KEEP_SETTING, "1")
    today_start, _ = meshobs.day_bounds(meshobs.day_of(NOW))
    await _put_obs(sdb, today_start + 60, today_start + 120)
    clock = [float(today_start + 3600)]
    monkeypatch.setattr(meshobs, "_now", lambda: clock[0])
    real = meshobs.rollup_catch_up

    async def then_forward(now=None):
        out = await real(now)
        clock[0] += 2 * 86400  # set forward between the rollup and the prune
        return out

    monkeypatch.setattr(meshobs, "rollup_catch_up", then_forward)
    await meshobs.maintain()
    assert len(await rows(sdb)) == 2  # today was not rolled yet: nothing goes
    monkeypatch.setattr(meshobs, "rollup_catch_up", real)
    await meshobs.maintain()  # rolled, then pruned
    daily = {r["metric"]: r for r in await meshobs.daily_rows(SENDER, meshobs.day_of(NOW))}
    assert daily["heard"]["n"] == 2


async def test_packets_heard_after_a_clock_set_back_past_a_prune_still_count(sdb, monkeypatch):
    await meshobs.ensure_schema()
    await meshobs._set_setting(meshobs.KEEP_SETTING, "1")
    today_start, _ = meshobs.day_bounds(meshobs.day_of(NOW))
    today = meshobs.day_of(NOW)
    await _put_obs(sdb, today_start + 60)
    clock = [float(today_start + 2 * 86400 + 3600)]
    monkeypatch.setattr(meshobs, "_now", lambda: clock[0])
    await meshobs.maintain()  # two days ahead: today rolled and pruned
    assert await rows(sdb) == []
    clock[0] = float(today_start + 3600)  # the clock is put right
    for hour in range(2, 24):
        await _put_obs(sdb, today_start + hour * 3600)
        clock[0] = float(today_start + hour * 3600 + 60)
        await meshobs.maintain()
    clock[0] = float(today_start + 3 * 86400)
    await meshobs.maintain()
    assert await rows(sdb) == []  # all pruned by now, and every one counted first
    daily = {r["metric"]: r for r in await meshobs.daily_rows(SENDER, today)}
    assert daily["heard"]["n"] == 23


async def test_a_packet_written_after_upkeep_across_a_clock_jump_still_counts(sdb, monkeypatch):
    await meshobs.ensure_schema()
    await meshobs._set_setting(meshobs.KEEP_SETTING, "1")
    today_start, _ = meshobs.day_bounds(meshobs.day_of(NOW))
    today = meshobs.day_of(NOW)
    await _put_obs(sdb, today_start + 60)  # written; the next one still queued
    clock = [float(today_start + 2 * 86400 + 3600)]
    monkeypatch.setattr(meshobs, "_now", lambda: clock[0])
    await meshobs.maintain()  # the clock jumped two days: today rolled and pruned
    await _put_obs(sdb, today_start + 120)  # the queued one, written now
    await meshobs.maintain()
    clock[0] += 86400
    await meshobs.maintain()
    daily = {r["metric"]: r for r in await meshobs.daily_rows(SENDER, today)}
    assert daily["heard"]["n"] == 2
    assert await rows(sdb) == []


async def test_a_late_row_of_a_day_partly_pruned_counts(sdb, monkeypatch):
    await meshobs.ensure_schema()
    await meshobs._set_setting(meshobs.KEEP_SETTING, "3")
    day_start, _ = meshobs.day_bounds(meshobs.day_of(NOW - 5 * 86400))
    day = meshobs.day_of(day_start)
    await _put_obs(sdb, day_start + 60, day_start + 80000)
    clock = [float(day_start + 3 * 86400 + 40000)]  # the keep window starts mid-day
    monkeypatch.setattr(meshobs, "_now", lambda: clock[0])
    await meshobs.maintain()
    assert len(await rows(sdb)) == 1  # the day is partly pruned
    await _put_obs(sdb, day_start + 70000)  # a late row of that day, still kept
    await meshobs.maintain()
    daily = {r["metric"]: r for r in await meshobs.daily_rows(SENDER, day)}
    assert daily["heard"]["n"] == 3


async def test_a_packet_written_during_a_rollup_is_counted_once(sdb, monkeypatch):
    await meshobs.ensure_schema()
    await meshobs._set_setting(meshobs.KEEP_SETTING, "1")
    today_start, _ = meshobs.day_bounds(meshobs.day_of(NOW))
    today = meshobs.day_of(NOW)
    await _put_obs(sdb, today_start + 60)
    clock = [float(today_start + 2 * 86400 + 3600)]
    monkeypatch.setattr(meshobs, "_now", lambda: clock[0])
    real = meshobs.obs_between
    written = []

    async def write_first(*a, **kw):
        if not written:  # flushed after upkeep read the top id, before the day is read
            written.append(1)
            await _put_obs(sdb, today_start + 120)
        return await real(*a, **kw)

    monkeypatch.setattr(meshobs, "obs_between", write_first)
    await meshobs.maintain()
    monkeypatch.setattr(meshobs, "obs_between", real)
    await meshobs.maintain()
    clock[0] += 86400
    await meshobs.maintain()
    daily = {r["metric"]: r for r in await meshobs.daily_rows(SENDER, today)}
    assert daily["heard"]["n"] == 2


async def test_a_day_mark_without_an_id_mark_never_counts_a_day_twice(sdb, monkeypatch):
    await meshobs.ensure_schema()
    await meshobs._set_setting(meshobs.KEEP_SETTING, "3")
    day_start, _ = meshobs.day_bounds(meshobs.day_of(NOW - 5 * 86400))
    day = meshobs.day_of(day_start)
    await _put_obs(sdb, day_start + 60, day_start + 70000, day_start + 80000)
    clock = [float(day_start + 3 * 86400 + 40000)]  # the keep window starts mid-day
    monkeypatch.setattr(meshobs, "_now", lambda: clock[0])
    await meshobs.maintain()
    await meshobs._set_setting(meshobs.ROLLED_ID_SETTING, "")  # a database from before the id mark
    await meshobs.maintain()
    daily = {r["metric"]: r for r in await meshobs.daily_rows(SENDER, day)}
    assert daily["heard"]["n"] == 3


def test_two_parts_of_a_day_merge():
    assert meshobs._merged((2, 5.0, 1.0, 9.0, 4.0), (1, 7.0, 0.5, 7.0, 7.0)) == (
        3,
        5.0,
        0.5,
        9.0,
        5.0,
    )
    assert meshobs._merged((1, None, None, None, None), (2, None, None, None, None))[0] == 3


async def test_late_rows_count_when_stopped_before_the_first_prune(sdb, monkeypatch):
    await meshobs.ensure_schema()
    await meshobs._set_setting(meshobs.KEEP_SETTING, "1")
    today_start, _ = meshobs.day_bounds(meshobs.day_of(NOW))
    yesterday = meshobs.day_of(today_start - 1)
    y_start, _ = meshobs.day_bounds(yesterday)
    await _put_obs(sdb, y_start + 60)
    monkeypatch.setattr(meshobs, "_now", lambda: float(today_start + 300))
    await meshobs.rollup_catch_up()  # the first upkeep rolls yesterday...
    await _put_obs(sdb, today_start - 2)  # ...a late row lands, and it stops before pruning
    monkeypatch.setattr(meshobs, "_now", lambda: float(today_start + 86400 + 300))
    await meshobs.maintain()  # started again the next day
    daily = {r["metric"]: r for r in await meshobs.daily_rows(SENDER, yesterday)}
    assert daily["heard"]["n"] == 2
    assert all(r["at"] >= today_start for r in await rows(sdb))


async def test_a_first_rollup_cut_short_between_its_marks_keeps_late_rows(sdb):
    await meshobs.ensure_schema()
    yesterday = meshobs.day_of(NOW - 86400)
    start, _ = meshobs.day_bounds(yesterday)
    await _put_obs(sdb, start + 100, NOW)
    await meshobs.rollup_day(yesterday)
    await meshobs._set_setting(meshobs.ROLLED_SETTING, yesterday)  # stopped before the id mark
    await _put_obs(sdb, start + 86399)  # written after
    assert yesterday in await meshobs.rollup_catch_up()
    daily = {r["metric"]: r for r in await meshobs.daily_rows(SENDER, yesterday)}
    assert daily["heard"]["n"] == 2
    assert await meshobs.rollup_catch_up() == []


async def test_rollup_reads_use_the_index_ends(sdb):
    await meshobs.ensure_schema()
    async with sdb.readonly() as conn:
        for sql in ("SELECT MIN(at) FROM othex_obs", "SELECT MAX(id) FROM othex_obs"):
            async with conn.execute("EXPLAIN QUERY PLAN " + sql) as cur:
                plan = " ".join(str(r[-1]) for r in await cur.fetchall())
            assert "SCAN" not in plan, (sql, plan)
        late = (
            "SELECT MIN(at), MAX(at) FROM othex_obs"
            " WHERE id > ? AND id <= ? AND +at < ? AND +at >= ?"
        )
        async with conn.execute("EXPLAIN QUERY PLAN " + late, (1, 2, 3, 4)) as cur:
            plan = " ".join(str(r[-1]) for r in await cur.fetchall())
        assert "rowid>? AND rowid<?" in plan and "idx_othex_obs_at" not in plan


def _client() -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(meshobs.router, prefix="/api/othex")
    app.include_router(dbmaint.router, prefix="/api/othex")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_keep_setting_route_validates(sdb):
    async with _client() as c:
        body = (await c.get("/api/othex/stats/settings")).json()
        assert body["obs_keep_days"] == 30 and body["daily_keep_days"] == 400
        assert body["dm_keep_days"] == 365 and body["capture"]["dropped"] == 0
        r = await c.put("/api/othex/stats/settings", json={"obs_keep_days": 7})
        assert r.status_code == 200 and r.json()["obs_keep_days"] == 7
        for bad in (
            {"obs_keep_days": 0},
            {"obs_keep_days": 999},
            {"obs_keep_days": True},
            {"obs_keep_days": 7, "extra": 1},
            {},
        ):
            assert (await c.put("/api/othex/stats/settings", json=bad)).status_code == 422
    assert await meshobs.obs_keep_days() == 7


async def test_database_preview_lists_the_stats_tables(sdb, monkeypatch):
    monkeypatch.setattr(dbmaint, "db", sdb)
    async with _client() as c:
        assert (await c.get("/api/othex/maintenance/preview")).json()["stats"] is None
        await meshobs.ensure_schema()
        await _put_obs(sdb, NOW - 31 * 86400, NOW)
        await meshobs._set_setting(meshobs.KEEP_SETTING, "30")
        stats = (await c.get("/api/othex/maintenance/preview")).json()["stats"]
    obs = stats["observations"]
    assert obs["count"] == 2 and obs["keep_days"] == 30 and obs["past_keep"] == 1
    assert stats["daily"]["keep_days"] == 400 and stats["daily"]["count"] == 0
    assert stats["dm_delivery"]["keep_days"] == 365


# ------------------------------------------------------------------ install


async def test_install_runs_capture_inside_the_lifespan(sdb, tracker, monkeypatch):
    monkeypatch.setattr(meshobs, "MAINTAIN_EVERY", 3600)
    app = FastAPI()
    meshobs.install(app)
    async with app.router.lifespan_context(app):
        assert meshobs.capture_counts()["capturing"] is True
        meshobs.offer(broadcast(advert()))
    assert meshobs.capture_counts()["capturing"] is False
    assert len(await rows(sdb)) == 1  # written on the way out
    assert await meshobs._get_setting(meshobs.STARTED_SETTING) == str(NOW)


async def test_prune_walks_the_time_index(sdb):
    await meshobs.ensure_schema()
    async with sdb.readonly() as conn:
        async with conn.execute(
            "EXPLAIN QUERY PLAN " + meshobs.PRUNE_OBS_SQL, (NOW, 10**9, 10)
        ) as cur:
            plan = " ".join(str(r[-1]) for r in await cur.fetchall())
    assert "idx_othex_obs_at" in plan and "TEMP B-TREE" not in plan


# ------------------------------------------------------ failed writes, stops


async def test_a_failed_write_puts_packets_and_dm_events_back(sdb, tracker, monkeypatch):
    monkeypatch.setattr(meshobs, "_capturing", True)
    for i in range(3):
        meshobs.offer(broadcast(advert(), at=NOW + i))
    mid = await _dm(sdb)
    dm_ack_tracker.track_pending_ack("e5e5e5e5", mid, 5000)
    real_insert, real_dm = meshobs._insert, meshobs._write_dm

    async def broken(*_a):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(meshobs, "_write_dm", broken)
    with pytest.raises(sqlite3.OperationalError):
        await meshobs.flush()
    assert len(meshobs._dm_events) == 1 and len(meshobs._queue) == 3
    monkeypatch.setattr(meshobs, "_write_dm", real_dm)
    monkeypatch.setattr(meshobs, "_insert", broken)
    with pytest.raises(sqlite3.OperationalError):
        await meshobs.flush()
    assert [q[0] for q in meshobs._queue] == [NOW, NOW + 1, NOW + 2]  # same order
    assert meshobs.capture_counts()["written"] == 0
    monkeypatch.setattr(meshobs, "_insert", real_insert)
    assert await meshobs.flush() == 3
    assert len(await rows(sdb)) == 3 and len(await dm_rows(sdb)) == 1


def test_requeue_keeps_the_newest_when_the_queue_is_full(monkeypatch):
    meshobs.reset_cache()
    q: deque = deque([3, 4], maxlen=3)
    meshobs._requeue(q, [1, 2])
    assert list(q) == [2, 3, 4] and meshobs.capture_counts()["dropped"] == 1


async def test_stop_during_a_write_loses_nothing(sdb, tracker, monkeypatch):
    monkeypatch.setattr(meshobs, "FLUSH_SECONDS", 0.01)
    started = asyncio.Event()
    real = meshobs._insert

    async def slow(rs):
        started.set()
        await asyncio.sleep(0.05)
        await real(rs)

    monkeypatch.setattr(meshobs, "_insert", slow)
    app = FastAPI()
    meshobs.install(app)
    async with app.router.lifespan_context(app):
        meshobs.offer(broadcast(advert()))
        await asyncio.wait_for(started.wait(), 5)
        meshobs.offer(broadcast(advert(), at=NOW + 1))  # heard while that write runs
    assert [r["at"] for r in await rows(sdb)] == [NOW, NOW + 1]
