"""Othex 1.2.0: mesh stats capture, daily rollup and retention.

Capture: every packet our radios hear is offered here from the raw_packet
broadcast (``app.websocket.broadcast_event``). ``offer`` only appends a small
tuple to a bounded queue, so the radio path never waits on the database; when
the queue is full the oldest entry goes and a counter says how many did. A
writer task parses the queue about every ``FLUSH_SECONDS`` and writes one row
per packet heard to ``othex_obs``: type, route, bytes per hop, hop count (flood
only), the path, SNR/RSSI, which radio heard it (NULL = the main radio), the
sender when known (an advert's key, a decrypted DM's contact, a channel
sender's unique name), and the repeaters the path resolves to (the same hop
resolver as the message path view). ``last_hop_key`` is the node our radio
actually heard: the last resolved repeater, or the sender on a 0-hop flood.

Messages stored before capture started are backfilled once from
``messages.paths`` (resumably, chunk by chunk).

DM delivery: ``app.services.dm_ack_tracker`` is wrapped (in memory) so every
tracked DM send and every matched ACK lands in ``othex_dm_delivery``: when it
was sent, when it was acked, the attempts and the route's hop count (NULL =
flood).

Rollup: finished local days are rolled into ``othex_stats_daily`` (day, key,
metric, n, p50, min, max, avg; key ``*`` is the whole network) once an hour,
which also catches up after a restart and rolls again a day that got rows after
its rollup; today is rolled live by the stats API.

Retention: raw rows ``obs_keep_days`` (a setting, default 30), daily rows
``DAILY_KEEP_DAYS``, DM delivery ``DM_KEEP_DAYS``; pruned hourly after the
rollup. Yesterday's raw rows are always kept whole, so a row written late can
still re-roll it. Nothing here sends anything anywhere.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import json
import logging
import sqlite3
import statistics
import time
from collections import deque
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

from fastapi import APIRouter, FastAPI
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app import database as _database
from app.decoder import parse_advertisement, verify_advert_signature
from app.path_utils import calculate_packet_hash, normalize_contact_route, parse_packet_envelope

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/stats", tags=["othex"])

QUEUE_MAX = 5000  # packets waiting for the writer; the oldest go first when full
FLUSH_SECONDS = 2.0
BATCH_MAX = 2000  # rows per write
INDEX_TTL = 60.0  # seconds the contact index for hop resolution is reused
DM_EVENTS_MAX = 2000
ADVERTS_CHECKED_MAX = 1024  # adverts whose signature check is remembered

OBS_KEEP_DEFAULT = 30
OBS_KEEP_MIN, OBS_KEEP_MAX = 1, 180
DAILY_KEEP_DAYS = 400
DM_KEEP_DAYS = 365
MAINTAIN_EVERY = 3600
PRUNE_CHUNK = 5000
BACKFILL_CHUNK = 1000
# oldest first along the time index (ordering by id would sort every old row each chunk)
# Only rows the last rollup saw (id up to its mark): one written since waits to be counted.
PRUNE_OBS_SQL = (
    "DELETE FROM othex_obs WHERE id IN "
    "(SELECT id FROM othex_obs WHERE at < ? AND +id <= ? ORDER BY at LIMIT ?)"
)

KEEP_SETTING = "obs_keep_days"
BACKFILL_TRIES = 3  # failed backfill passes before upkeep runs without it
ROLLED_SETTING = "stats_rolled_through"  # last local day in othex_stats_daily
ROLLED_ID_SETTING = "stats_rolled_id"  # highest othex_obs id the last rollup saw
PRUNED_SETTING = "stats_obs_pruned_before"  # raw rows before this time are gone
BACKFILL_SETTING = "stats_backfill_done"
BACKFILL_LAST_SETTING = "stats_backfill_last_id"  # last message id backfilled so far
STARTED_SETTING = "stats_capture_started"

NETWORK_KEY = "*"
ROUTE_FLOOD, ROUTE_DIRECT = "flood", "direct"
PTYPE_NAMES = {
    0: "REQUEST",
    1: "RESPONSE",
    2: "TEXT_MESSAGE",
    3: "ACK",
    4: "ADVERT",
    5: "GROUP_TEXT",
    6: "GROUP_DATA",
    7: "ANON_REQUEST",
    8: "PATH",
    9: "TRACE",
    10: "MULTIPART",
    11: "CONTROL",
    15: "RAW_CUSTOM",
}
PTYPE_ADVERT, PTYPE_TRACE = 4, 9
# request, response, text message, path: the payload opens with the to and from hashes
PTYPE_ADDRESSED = (0, 1, 2, 8)

SCHEMA = """
CREATE TABLE IF NOT EXISTS othex_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS othex_obs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER NOT NULL,
    payload_hash TEXT,
    ptype TEXT,
    route TEXT,
    hash_size INTEGER,
    hops INTEGER,
    path_hex TEXT,
    snr REAL,
    rssi INTEGER,
    radio_id INTEGER,
    src_key TEXT,
    last_hop_key TEXT,
    repeaters_json TEXT,
    ambiguous INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_othex_obs_at ON othex_obs(at);
CREATE INDEX IF NOT EXISTS idx_othex_obs_src ON othex_obs(src_key, at);
CREATE INDEX IF NOT EXISTS idx_othex_obs_last_hop ON othex_obs(last_hop_key, at);
CREATE TABLE IF NOT EXISTS othex_stats_daily (
    day TEXT NOT NULL,
    key TEXT NOT NULL,
    metric TEXT NOT NULL,
    n INTEGER NOT NULL,
    p50 REAL,
    min REAL,
    max REAL,
    avg REAL,
    PRIMARY KEY (day, key, metric)
);
CREATE INDEX IF NOT EXISTS idx_othex_stats_daily_key ON othex_stats_daily(key, day);
CREATE TABLE IF NOT EXISTS othex_dm_delivery (
    message_id INTEGER PRIMARY KEY,
    contact_key TEXT,
    sent_ms INTEGER NOT NULL,
    last_sent_ms INTEGER,
    acked_ms INTEGER,
    rtt_ms INTEGER,
    attempts INTEGER NOT NULL DEFAULT 1,
    hops INTEGER
);
CREATE INDEX IF NOT EXISTS idx_othex_dm_delivery_sent ON othex_dm_delivery(sent_ms);
CREATE INDEX IF NOT EXISTS idx_othex_dm_delivery_contact ON othex_dm_delivery(contact_key, sent_ms);
"""

OBS_COLUMNS = (
    "at",
    "payload_hash",
    "ptype",
    "route",
    "hash_size",
    "hops",
    "path_hex",
    "snr",
    "rssi",
    "radio_id",
    "src_key",
    "last_hop_key",
    "repeaters_json",
    "ambiguous",
)

# Tests swap this for an in-memory Database.
db = None
_schema_db: object | None = None

# Which extra radio heard the packet being processed (None = the main radio).
current_radio: ContextVar[int | None] = ContextVar("othex_obs_radio", default=None)

_capturing = False  # set while the app runs; offer() is a no-op otherwise
_queue: deque[tuple] = deque(maxlen=QUEUE_MAX)
_dm_events: deque[tuple] = deque(maxlen=DM_EVENTS_MAX)
_ack_sent: dict[str, tuple[int, int]] = {}  # ack code -> (message id, sent ms)
_adverts_checked: dict[bytes, bool] = {}  # advert payload -> signature holds
# message id -> (contact key, hops) noted by the send itself, or a read started as it went out
_dm_routes: dict[int, asyncio.Task | tuple[str | None, int | None]] = {}
_counts = {"offered": 0, "written": 0, "dropped": 0, "failed": 0}
_resolver: _Resolver | None = None

# Tests replace these.
_now = time.time
_self_node = None  # () -> our radio's summary; paths.self_node by default


def _db():
    return db if db is not None else _database.db


async def ensure_schema() -> None:
    async with _db().tx() as conn:
        await conn.executescript(SCHEMA)


async def _with_table(fn):
    global _schema_db
    current = _db()
    if _schema_db is not current:
        await ensure_schema()
        _schema_db = current
    try:
        return await fn(current)
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        await ensure_schema()
        return await fn(current)


def reset_cache() -> None:
    global _schema_db, _resolver, _capturing, _writing
    _schema_db = None
    _resolver = None
    _capturing = False
    _writing = None
    _queue.clear()
    _dm_events.clear()
    _ack_sent.clear()
    _adverts_checked.clear()
    for task in _dm_routes.values():
        if isinstance(task, asyncio.Task):
            task.cancel()
    _dm_routes.clear()
    for k in _counts:
        _counts[k] = 0


def capture_counts() -> dict:
    return {**_counts, "queued": len(_queue), "capturing": _capturing}


# ---------------------------------------------------------------- settings


async def _get_setting(name: str) -> str | None:
    async def q(conn_db):
        async with conn_db.readonly() as conn:
            async with conn.execute(
                "SELECT value FROM othex_settings WHERE key = ?", (name,)
            ) as cur:
                row = await cur.fetchone()
        return None if row is None else str(row["value"])

    return await _with_table(q)


SETTING_SQL = (
    "INSERT INTO othex_settings (key, value, updated_at) VALUES (?, ?, ?) "
    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at"
)


async def _set_setting(name: str, value: str) -> None:
    async def q(conn_db):
        async with conn_db.tx() as conn:
            await conn.execute(SETTING_SQL, (name, value, int(_now())))

    await _with_table(q)


async def obs_keep_days() -> int:
    raw = await _get_setting(KEEP_SETTING)
    try:
        days = int(raw) if raw is not None else OBS_KEEP_DEFAULT
    except ValueError:
        days = OBS_KEEP_DEFAULT
    return min(max(days, OBS_KEEP_MIN), OBS_KEEP_MAX)


# ----------------------------------------------------------------- capture


def offer(data: dict) -> None:
    """One packet heard (a raw_packet broadcast). Never waits, never raises."""
    if not _capturing:
        return
    try:
        info = data.get("decrypted_info") or {}
        if len(_queue) >= QUEUE_MAX:
            _counts["dropped"] += 1  # the deque drops the oldest entry
        _queue.append(
            (
                data.get("timestamp"),
                data.get("data"),
                data.get("snr"),
                data.get("rssi"),
                current_radio.get(),
                info.get("contact_key"),
                info.get("sender"),
            )
        )
        _counts["offered"] += 1
    except Exception:  # noqa: BLE001 - the radio path must never see an error from here
        _counts["failed"] += 1


def parse_obs(
    at: Any,
    data_hex: Any,
    snr: Any = None,
    rssi: Any = None,
    radio_id: Any = None,
    contact_key: Any = None,
) -> dict | None:
    """The stored row for one packet heard, before hop resolution."""
    try:
        raw = bytes.fromhex(str(data_hex or ""))
    except ValueError:
        return None
    env = parse_packet_envelope(raw)
    if env is None:
        return None
    flood = env.route_type in (0, 1)
    h = calculate_packet_hash(raw)
    src = None
    if env.payload_type == PTYPE_ADVERT:
        src = _advert_sender(bytes(env.payload))  # a broken or forged advert has no sender
    elif isinstance(contact_key, str) and len(contact_key) == 64 and _sent_by(env, contact_key):
        src = contact_key.lower()
    return {
        "at": int(at) if isinstance(at, int | float) else int(_now()),
        "payload_hash": None if h == "0" * 16 else h.lower(),
        "ptype": PTYPE_NAMES.get(env.payload_type, str(env.payload_type)),
        "route": ROUTE_FLOOD if flood else ROUTE_DIRECT,
        "hash_size": env.hash_size,
        "hops": env.hop_count if flood else None,
        "path_hex": env.path.hex(),
        "snr": snr if isinstance(snr, int | float) else None,
        "rssi": int(rssi) if isinstance(rssi, int | float) else None,
        "radio_id": radio_id if isinstance(radio_id, int) else None,
        "src_key": src,
        "last_hop_key": None,
        "repeaters_json": None,
        "ambiguous": 0,
    }


def _sent_by(env: Any, contact_key: str) -> bool:
    """Whether a decrypted packet naming ``contact_key`` came from that contact. A direct
    message names its contact either way: our own one to them, heard back from a repeater,
    is from us. Theirs has their hash as sender and not as recipient (when ours and theirs
    share a first byte, it cannot be told apart and counts for no one)."""
    if env.payload_type not in PTYPE_ADDRESSED:
        return True
    payload = bytes(env.payload)
    try:
        theirs = int(contact_key[:2], 16)
    except ValueError:
        return False
    return len(payload) >= 2 and payload[1] == theirs and payload[0] != theirs


def _advert_sender(payload: bytes) -> str | None:
    """The advert's own key, only when the advert is whole and its signature holds
    (the same check the radio code makes before it takes a contact from it)."""
    ok = _adverts_checked.get(payload)
    if ok is None:
        ok = parse_advertisement(payload) is not None and verify_advert_signature(payload)
        if len(_adverts_checked) >= ADVERTS_CHECKED_MAX:
            _adverts_checked.pop(next(iter(_adverts_checked)))
        _adverts_checked[payload] = ok
    return payload[:32].hex() if ok else None


class _Resolver:
    """Contacts indexed for hop resolution, rebuilt every ``INDEX_TTL`` seconds."""

    def __init__(self, contacts: list[dict], me: dict | None, built: float):
        from app.othex import paths

        self.index = paths.PrefixIndex(contacts)
        self.me = me
        self.built = built
        names: dict[str, str | None] = {}
        for c in contacts:
            name, key = c.get("name"), (c.get("public_key") or "").lower()
            if name and key:
                names[name] = None if name in names else key  # unique names only
        self.names = names
        self.cache: dict[tuple, tuple[list[str | None], int]] = {}

    def resolve(self, row: dict, sender_name: Any = None) -> dict:
        from app.othex import paths

        if row["src_key"] is None and isinstance(sender_name, str):
            row["src_key"] = self.names.get(sender_name)
        if row["route"] != ROUTE_FLOOD or row["ptype"] == PTYPE_NAMES[PTYPE_TRACE]:
            return row  # a direct path is what is left to go; a trace path holds SNRs
        hops = row["hops"] or 0
        if hops == 0:
            row["last_hop_key"] = row["src_key"]  # heard straight from the sender
            return row
        ck = (row["src_key"], row["path_hex"], hops, row["radio_id"])
        hit = self.cache.get(ck)
        if hit is None:
            sender = self.index.by_key.get(row["src_key"]) if row["src_key"] else None
            receiver = self.me if row["radio_id"] is None else None
            resolved = paths.resolve_hops(
                paths.split_path(row["path_hex"], hops),
                self.index.lookup,
                paths._node_summary(sender) if sender else None,
                receiver,
            )
            keys = [h["public_key"] for h in resolved]
            unsure = any(h["ambiguous"] or h["public_key"] is None for h in resolved)
            hit = self.cache[ck] = (keys, 1 if unsure or not keys else 0)
        keys, unsure = hit
        row["repeaters_json"] = json.dumps(keys) if keys else None
        row["last_hop_key"] = keys[-1] if keys else None
        row["ambiguous"] = unsure
        return row


async def _contacts() -> list[dict]:
    async with _db().readonly() as conn:
        async with conn.execute(
            "SELECT public_key, name, type, lat, lon, last_seen, last_advert FROM contacts"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


def _me() -> dict | None:
    if _self_node is not None:
        return _self_node()
    from app.othex import paths

    return paths.self_node()


async def _get_resolver() -> _Resolver:
    global _resolver
    now = time.monotonic()
    if _resolver is None or now - _resolver.built > INDEX_TTL:
        _resolver = _Resolver(await _contacts(), _me(), now)
    return _resolver


async def flush() -> int:
    """Write what the queue holds (and the DM delivery events). Returns rows written."""
    written = 0
    if _dm_events:
        await _flush_dm()
    while _queue:
        batch = []
        while _queue and len(batch) < BATCH_MAX:
            batch.append(_queue.popleft())
        try:
            resolver = await _get_resolver()
            rows = []
            for at, data_hex, snr, rssi, radio_id, contact_key, sender in batch:
                row = parse_obs(at, data_hex, snr, rssi, radio_id, contact_key)
                if row is not None:
                    # a contact's name stands for no sender when the packet was ours to them
                    by_name = None if contact_key and row["src_key"] is None else sender
                    rows.append(resolver.resolve(row, by_name))
            if rows:
                await _insert(rows)
        except BaseException:
            # a failed or interrupted write rolls back: the packets go back in
            # line for the next flush instead of being lost
            _requeue(_queue, batch)
            raise
        written += len(rows)
        _counts["written"] += len(rows)
    return written


def _requeue(queue: deque, items: list) -> None:
    """Put items back at the front, oldest first; what no longer fits is dropped
    (the oldest, as when the queue is full) and counted."""
    room = (queue.maxlen or len(items)) - len(queue)
    if len(items) > room:
        _counts["dropped"] += len(items) - room
        items = items[len(items) - room :] if room > 0 else []
    queue.extendleft(reversed(items))


async def _insert(rows: list[dict], progress: tuple[str, str] | None = None) -> None:
    """Write rows; ``progress`` (a setting name and value) goes in the same transaction."""
    sql = (
        f"INSERT INTO othex_obs ({', '.join(OBS_COLUMNS)}) "
        f"VALUES ({', '.join('?' for _ in OBS_COLUMNS)})"
    )
    params = [tuple(r[c] for c in OBS_COLUMNS) for r in rows]

    async def q(conn_db):
        async with conn_db.tx() as conn:
            if params:
                await conn.executemany(sql, params)
            if progress:
                await conn.execute(SETTING_SQL, (*progress, int(_now())))

    await _with_table(q)


_writing: asyncio.Future | None = None  # the writer's flush in progress


async def _writer_loop() -> None:
    global _writing
    while True:
        await asyncio.sleep(FLUSH_SECONDS)
        # shielded: a stop never cuts a write in half; shutdown waits for it
        _writing = asyncio.ensure_future(flush())
        try:
            await asyncio.shield(_writing)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Othex: mesh stats write failed; trying again shortly")


# --------------------------------------------------------------- backfill


async def backfill() -> int:
    """Once: rows from ``messages.paths`` received before capture started.

    Resumable: each chunk's rows and the last message id it covered are written
    in one transaction, so a stop part way never stores a message twice. Hop
    counts follow the stored packet's hash size, as live capture does, and every
    path of one message shares that packet's identity.
    """
    from app.othex import paths

    if await _get_setting(BACKFILL_SETTING) == "1":
        return 0
    started = await _get_setting(STARTED_SETTING)
    until = int(started) if started else int(_now())
    resolver = await _get_resolver()
    try:
        last_id = int(await _get_setting(BACKFILL_LAST_SETTING) or 0)
    except ValueError:
        last_id = 0
    total = 0
    while True:
        async with _db().readonly() as conn:
            async with conn.execute(
                "SELECT id, type, conversation_key, sender_key, sender_name, paths, received_at "
                "FROM messages WHERE id > ? AND received_at < ? AND outgoing = 0 "
                "AND paths IS NOT NULL ORDER BY id LIMIT ?",
                (last_id, until, BACKFILL_CHUNK),
            ) as cur:
                msgs = [dict(r) for r in await cur.fetchall()]
        if not msgs:
            break
        last_id = msgs[-1]["id"]
        packets = await _stored_packets([m["id"] for m in msgs])
        rows = []
        for m in msgs:
            try:
                entries = json.loads(m["paths"] or "[]") or []
            except (TypeError, ValueError):
                continue
            if not isinstance(entries, list):
                continue
            chan = m["type"] != "PRIV"
            src = (m["sender_key"] if chan else m["conversation_key"]) or None
            hash_size, phash = packets.get(m["id"], (None, None))
            ident = phash or f"msg:{m['id']}"  # no stored packet: one packet per message
            for p in paths.fill_hop_counts(entries, hash_size):
                row = _backfill_row(m, p, chan, src.lower() if src else None, resolver)
                row["payload_hash"] = ident
                if row["hash_size"] is None:
                    row["hash_size"] = hash_size
                rows.append(row)
        await _insert(rows, progress=(BACKFILL_LAST_SETTING, str(last_id)))
        total += len(rows)
        await asyncio.sleep(0)  # let the radio path run between chunks
    await _set_setting(BACKFILL_SETTING, "1")
    if total:
        logger.info("Othex: mesh stats backfilled %d observations from stored messages", total)
    return total


async def _stored_packets(message_ids: list[int]) -> dict[int, tuple[int, str | None]]:
    """message id -> (hash size, packet hash) of its first stored raw packet."""
    if not message_ids:
        return {}
    marks = ",".join("?" for _ in message_ids)
    async with _db().readonly() as conn:
        async with conn.execute(
            f"SELECT message_id, data FROM raw_packets WHERE message_id IN ({marks}) ORDER BY id",
            tuple(message_ids),
        ) as cur:
            found = [(int(r["message_id"]), r["data"]) for r in await cur.fetchall()]
    out: dict[int, tuple[int, str | None]] = {}
    for mid, data in found:
        if mid in out or not data:
            continue
        raw = bytes(data)
        env = parse_packet_envelope(raw)
        if env is None:
            continue
        h = calculate_packet_hash(raw)
        out[mid] = (env.hash_size, None if h == "0" * 16 else h.lower())
    return out


def _backfill_row(m: dict, p: dict, chan: bool, src: str | None, resolver: _Resolver) -> dict:
    path_hex = (p.get("path") or "").lower()
    hops = p.get("path_len")
    # a channel message always floods; an empty DM path may have been a direct route
    flood = chan or bool(path_hex)
    hash_size = len(path_hex) // (2 * hops) if hops else None
    row = {
        "at": int(p.get("received_at") or m["received_at"]),
        "payload_hash": None,
        "ptype": "GROUP_TEXT" if chan else "TEXT_MESSAGE",
        "route": ROUTE_FLOOD if flood else None,
        "hash_size": hash_size,
        "hops": hops if flood else None,
        "path_hex": path_hex,
        "snr": p.get("snr"),
        "rssi": p.get("rssi"),
        "radio_id": None,
        "src_key": src,
        "last_hop_key": None,
        "repeaters_json": None,
        "ambiguous": 0,
    }
    return resolver.resolve(row, m.get("sender_name") if src is None else None)


# ------------------------------------------------------------ DM delivery


def _ms() -> int:
    return int(_now() * 1000)


def note_dm_sent(expected_ack: str, message_id: int, matched: bool) -> None:
    now = _ms()
    _dm_events.append(("sent", message_id, now))
    _note_route(message_id)
    if matched:  # the ACK came before the send was registered
        _dm_events.append(("acked", message_id, now, 0))
        return
    _ack_sent[expected_ack] = (message_id, now)
    if len(_ack_sent) > DM_EVENTS_MAX:
        _ack_sent.pop(next(iter(_ack_sent)))


def note_dm_route(message_id: int, sent_to: dict | None, result: Any) -> None:
    """The route a DM went out on, from the send itself: the radio's reply says
    flood or direct, and the contact handed to that radio carries the hops (a
    route override and a second radio's own route included)."""
    if message_id in _dm_routes or not isinstance(sent_to, dict):
        return  # a retry: the first send's route is the one kept
    _, hops, _ = normalize_contact_route(
        sent_to.get("out_path"), sent_to.get("out_path_len"), sent_to.get("out_path_hash_mode")
    )
    payload = getattr(result, "payload", None)
    flooded = isinstance(payload, dict) and payload.get("type") == 1
    key = str(sent_to.get("public_key") or "").lower() or None
    _dm_routes[message_id] = (key, None if flooded or hops < 0 else hops)
    _trim_routes()


def _trim_routes() -> None:
    while len(_dm_routes) > DM_EVENTS_MAX:
        old = _dm_routes.pop(next(iter(_dm_routes)))
        if isinstance(old, asyncio.Task):
            old.cancel()


def _note_route(message_id: int) -> None:
    """Read the contact's route now, as the DM goes out; by the next flush the
    route may have changed (a path update, or the reset before a last retry)."""
    if message_id in _dm_routes:
        return  # a retry: the first send's route is the one kept
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return  # no loop: the flush reads it
    _dm_routes[message_id] = loop.create_task(_read_route(message_id))
    _trim_routes()


async def _read_route(message_id: int) -> tuple[str | None, int | None] | None:
    """None when it cannot be read now (the write then reads it)."""

    async def q(conn_db):
        async with conn_db.readonly() as conn:
            return await _dm_route(conn, message_id)

    try:
        return await _with_table(q)
    except Exception:  # noqa: BLE001 - stats never break a send
        logger.debug("Othex: DM route read failed", exc_info=True)
        return None


async def _sent_routes(events: list[tuple]) -> dict[int, tuple[str | None, int | None]]:
    """The routes read at send time for these events (missing ones are read at write)."""
    routes = {}
    for mid in {ev[1] for ev in events if ev[0] == "sent"}:
        task = _dm_routes.get(mid)
        if task is None:
            continue
        if isinstance(task, tuple):  # noted by the send itself
            routes[mid] = task
            continue
        try:
            route = await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise  # the flush itself is stopping
            continue
        if route is not None:
            routes[mid] = route
    return routes


def note_dm_acked(ack_code: str, message_id: int) -> None:
    now = _ms()
    sent = _ack_sent.pop(ack_code, None)
    rtt = now - sent[1] if sent and sent[0] == message_id else None
    _dm_events.append(("acked", message_id, now, rtt))
    for code in [c for c, v in _ack_sent.items() if v[0] == message_id]:
        _ack_sent.pop(code, None)


def install_ack_tracking() -> None:
    """Wrap the shared ACK tracker (idempotent). Callers reach it through the
    module, so the wrappers see every DM send and every matched ACK."""
    from app.services import dm_ack_tracker as tracker

    if getattr(tracker.track_pending_ack, "_othex_stats", False):
        return
    track, pop = tracker.track_pending_ack, tracker.pop_pending_ack

    def track_pending_ack(expected_ack: str, message_id: int, timeout_ms: int) -> bool:
        matched = track(expected_ack, message_id, timeout_ms)
        try:
            note_dm_sent(expected_ack, message_id, matched)
        except Exception:  # noqa: BLE001 - stats never break a send
            logger.debug("Othex: DM delivery note failed", exc_info=True)
        return matched

    def pop_pending_ack(ack_code: str) -> int | None:
        message_id = pop(ack_code)
        if message_id is not None:
            try:
                note_dm_acked(ack_code, message_id)
            except Exception:  # noqa: BLE001
                logger.debug("Othex: DM delivery note failed", exc_info=True)
        return message_id

    track_pending_ack._othex_stats = True  # type: ignore[attr-defined]
    tracker.track_pending_ack = track_pending_ack
    tracker.pop_pending_ack = pop_pending_ack


async def _flush_dm() -> None:
    events = list(_dm_events)
    _dm_events.clear()
    try:
        routes = await _sent_routes(events)
        await _write_dm(events, routes)
    except BaseException:
        _requeue(_dm_events, events)  # rolled back: try them again next flush
        raise
    for ev in events:
        if ev[0] == "sent":
            _dm_routes.pop(ev[1], None)


async def _write_dm(events: list[tuple], routes: dict | None = None) -> None:
    async def q(conn_db):
        async with conn_db.tx() as conn:
            for ev in events:
                if ev[0] == "sent":
                    _, mid, ms = ev
                    route = (routes or {}).get(mid)
                    contact, hops = route if route else await _dm_route(conn, mid)
                    await conn.execute(
                        "INSERT INTO othex_dm_delivery "
                        "(message_id, contact_key, sent_ms, last_sent_ms, attempts, hops) "
                        "VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT(message_id) DO UPDATE SET "
                        "attempts = attempts + 1, last_sent_ms = excluded.last_sent_ms",
                        (mid, contact, ms, ms, hops),
                    )
                else:
                    _, mid, ms, rtt = ev
                    await conn.execute(
                        "UPDATE othex_dm_delivery SET acked_ms = ?, rtt_ms = ? "
                        "WHERE message_id = ? AND acked_ms IS NULL",
                        (ms, rtt, mid),
                    )

    await _with_table(q)


async def _dm_route(conn, message_id: int) -> tuple[str | None, int | None]:
    """(contact key, hops of its route as the send would take it; None = flood
    or unknown). A route override wins over the learned route, as on the air."""
    async with conn.execute(
        "SELECT m.conversation_key AS k, c.direct_path_len AS hops,"
        " c.route_override_len AS forced FROM messages m"
        " LEFT JOIN contacts c ON c.public_key = m.conversation_key WHERE m.id = ?",
        (message_id,),
    ) as cur:
        row = await cur.fetchone()
    if row is None:
        return None, None
    hops = row["hops"] if row["forced"] is None else row["forced"]
    _, hops, _ = normalize_contact_route(None, hops, None)
    return row["k"], hops if hops >= 0 else None


# ------------------------------------------------------------------ rollup


def day_of(at: int) -> str:
    """The local calendar day of a timestamp."""
    return time.strftime("%Y-%m-%d", time.localtime(at))


def day_bounds(day: str) -> tuple[int, int]:
    d = _dt.date.fromisoformat(day)
    start = int(time.mktime(d.timetuple()))
    end = int(time.mktime((d + _dt.timedelta(days=1)).timetuple()))
    return start, end


def _agg(values: list[float]) -> tuple[int, float | None, float | None, float | None, float | None]:
    if not values:
        return 0, None, None, None, None
    return (
        len(values),
        round(float(statistics.median(values)), 2),
        float(min(values)),
        float(max(values)),
        round(sum(values) / len(values), 2),
    )


def _gaps(times: list[int]) -> list[float]:
    ts = sorted(set(times))
    return [float(b - a) for a, b in zip(ts, ts[1:], strict=False)]


def _repeaters(row: dict) -> list[str]:
    try:
        keys = json.loads(row.get("repeaters_json") or "[]") or []
    except (TypeError, ValueError):
        return []
    return [k for k in keys if isinstance(k, str)]


def rollup_rows(rows: list[dict]) -> list[tuple]:
    """Daily metric rows (day, key, metric, n, p50, min, max, avg) for observations.

    Per node: heard (copies), packets (distinct), hops (flood), routes,
    route_changes, heard_by (distinct last hops of its packets), snr/rssi and
    last_hop (as the node our radio heard), carried (as a repeater on the
    path), seen (first/last time it showed up) and gap (seconds between
    showings). Key ``*``: the same for the whole network, plus hops:N counts.
    """
    by_day: dict[str, list[dict]] = {}
    for r in rows:
        by_day.setdefault(day_of(int(r["at"])), []).append(r)
    out: list[tuple] = []
    for day, rs in sorted(by_day.items()):
        out.extend(_rollup_one_day(day, sorted(rs, key=lambda r: r["at"])))
    return out


def _rollup_one_day(day: str, rs: list[dict]) -> list[tuple]:
    out: list[tuple] = []
    nodes: dict[str, dict[str, list]] = {}

    def node(k: str) -> dict[str, list]:
        n = nodes.get(k)
        if n is None:
            n = nodes[k] = {"src": [], "last": [], "carried": [], "times": []}
        return n

    for r in rs:
        if r.get("src_key"):
            node(r["src_key"])["src"].append(r)
            node(r["src_key"])["times"].append(r["at"])
        if r.get("last_hop_key"):
            node(r["last_hop_key"])["last"].append(r)
            if r["last_hop_key"] != r.get("src_key"):
                node(r["last_hop_key"])["times"].append(r["at"])
        for k in set(_repeaters(r)):
            node(k)["carried"].append(r)
            if k != r.get("last_hop_key"):
                node(k)["times"].append(r["at"])

    def emit(key: str, metric: str, agg: tuple) -> None:
        if agg[0]:
            out.append((day, key, metric, *agg))

    for key in sorted(nodes):
        n = nodes[key]
        _emit_source(emit, key, n["src"])
        emit(key, "last_hop", (len(n["last"]), None, None, None, None))
        emit(key, "snr", _agg([r["snr"] for r in n["last"] if r.get("snr") is not None]))
        emit(key, "rssi", _agg([r["rssi"] for r in n["last"] if r.get("rssi") is not None]))
        emit(key, "carried", (len(n["carried"]), None, None, None, None))
        times = n["times"]
        emit(key, "seen", (len(times), None, float(min(times)), float(max(times)), None))
        emit(key, "gap", _agg(_gaps(times)))

    _emit_source(emit, NETWORK_KEY, rs)
    emit(NETWORK_KEY, "snr", _agg([r["snr"] for r in rs if r.get("snr") is not None]))
    emit(NETWORK_KEY, "rssi", _agg([r["rssi"] for r in rs if r.get("rssi") is not None]))
    counts: dict[int, int] = {}
    for r in rs:
        if r.get("route") == ROUTE_FLOOD and r.get("hops") is not None:
            counts[r["hops"]] = counts.get(r["hops"], 0) + 1
    for hops, c in sorted(counts.items()):
        emit(NETWORK_KEY, f"hops:{hops}", (c, None, None, None, None))
    return out


def _emit_source(emit, key: str, src: list[dict]) -> None:
    """Metrics of the packets a node (or the network) sent."""
    if not src:
        return
    emit(key, "heard", (len(src), None, None, None, None))
    emit(key, "packets", (_distinct_packets(src), None, None, None, None))
    flood = [r for r in src if r.get("route") == ROUTE_FLOOD and r.get("hops") is not None]
    emit(key, "hops", _agg([float(r["hops"]) for r in flood]))
    emit(key, "routes", (len({r.get("path_hex") or "" for r in flood}), None, None, None, None))
    emit(key, "route_changes", (route_changes(flood), None, None, None, None))
    heard_by = {r["last_hop_key"] for r in src if r.get("last_hop_key")}
    emit(key, "heard_by", (len(heard_by), None, None, None, None))


def _distinct_packets(rows: list[dict]) -> int:
    hashes = {r["payload_hash"] for r in rows if r.get("payload_hash")}
    return len(hashes) + sum(1 for r in rows if not r.get("payload_hash"))


def route_changes(flood_rows: list[dict]) -> int:
    """Times a node's packets switched path: the first copy of each packet heard,
    oldest first, compared with the one before."""
    seen: set[str] = set()
    firsts = []
    for r in sorted(flood_rows, key=lambda r: r["at"]):
        h = r.get("payload_hash")
        if h:
            if h in seen:
                continue
            seen.add(h)
        firsts.append(r.get("path_hex") or "")
    return sum(1 for a, b in zip(firsts, firsts[1:], strict=False) if a != b)


async def obs_between(start: int, end: int, where: str = "", params: tuple = ()) -> list[dict]:
    sql = f"SELECT {', '.join(OBS_COLUMNS)} FROM othex_obs WHERE at >= ? AND at < ?"
    if where:
        sql += f" AND ({where})"

    async def q(conn_db):
        async with conn_db.readonly() as conn:
            async with conn.execute(sql + " ORDER BY at", (start, end, *params)) as cur:
                return [dict(r) for r in await cur.fetchall()]

    return await _with_table(q)


async def obs_after_id(
    after_id: int, before: int, where: str = "", params: tuple = ()
) -> list[dict]:
    """Rows written after id ``after_id`` from before time ``before`` (late rows of
    rolled days); walks the new ids only, never the kept time range."""
    sql = f"SELECT {', '.join(OBS_COLUMNS)} FROM othex_obs WHERE id > ? AND +at < ?"
    if where:
        sql += f" AND ({where})"

    async def q(conn_db):
        async with conn_db.readonly() as conn:
            async with conn.execute(sql, (after_id, before, *params)) as cur:
                return [dict(r) for r in await cur.fetchall()]

    return await _with_table(q)


def obs_cutoff(now: float, keep: int) -> int:
    """Raw rows older than this go. Yesterday is always kept whole, whatever the
    keep setting, so a row written after midnight's rollup can still re-roll it."""
    yesterday = _dt.date.fromisoformat(day_of(int(now))) - _dt.timedelta(days=1)
    return min(int(now) - keep * 86400, day_bounds(yesterday.isoformat())[0])


async def rollup_day(day: str, top_id: int | None = None) -> int:
    """(Re)build one day's rows from rows up to id ``top_id`` (the mark the caller
    then stores; a row written meanwhile waits for the next pass). Returns the row count."""
    start, end = day_bounds(day)
    rows = await (
        obs_between(start, end, "id <= ?", (top_id,)) if top_id else obs_between(start, end)
    )
    # pure CPU work off the event loop, so the radio path keeps moving
    stats = await asyncio.to_thread(rollup_rows, rows)

    async def q(conn_db):
        async with conn_db.tx() as conn:
            await conn.execute("DELETE FROM othex_stats_daily WHERE day = ?", (day,))
            await conn.executemany(
                "INSERT INTO othex_stats_daily (day, key, metric, n, p50, min, max, avg) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                stats,
            )

    await _with_table(q)
    return len(stats)


async def rollup_catch_up(now: float | None = None) -> list[str]:
    """Roll every finished day not rolled yet (after a restart, every missed one).

    A finished day that got rows after it was rolled (a packet written just
    after midnight's rollup, a backfill, a clock set back) is rolled again, as
    long as all of that day's raw rows are still kept.
    """
    now = _now() if now is None else now
    yesterday = _dt.date.fromisoformat(day_of(int(now))) - _dt.timedelta(days=1)
    done = await _get_setting(ROLLED_SETTING)
    seen = await _get_setting(ROLLED_ID_SETTING)

    async def first_at(conn_db):
        # two queries: SQLite answers a lone MIN or MAX from the index's end,
        # but scans the whole index for both in one SELECT
        async with conn_db.readonly() as conn:
            async with conn.execute("SELECT MIN(at) FROM othex_obs") as cur:
                oldest = (await cur.fetchone())[0]
            async with conn.execute("SELECT MAX(id) FROM othex_obs") as cur:
                top = (await cur.fetchone())[0]
        return oldest, top

    oldest, top = await _with_table(first_at)
    if oldest is None:
        return []
    rolled = []
    if done:
        # No id mark with a day mark (a first rollup cut short between the two):
        # every kept row may be late, so the kept rolled days are rolled again.
        seen_id = int(seen) if seen and seen.isdigit() else 0
        rebuild, keep_start = await _late_days(seen_id, int(top), done, now)
        for day in rebuild:
            await rollup_day(day, int(top))
            rolled.append(day)
        # every late row of a day not rolled again (one partly pruned too) is added to it
        whole_from = day_bounds(day_of(keep_start))
        whole_from = whole_from[0] if whole_from[0] == keep_start else whole_from[1]
        if seen_id:  # with no id mark the rolled rows can't be told from late ones
            rolled += await _add_late_rows(seen_id, int(top), min(whole_from, day_bounds(done)[1]))
    day = _dt.date.fromisoformat(day_of(int(oldest)))
    if done:
        day = max(day, _dt.date.fromisoformat(done) + _dt.timedelta(days=1))
    while day <= yesterday:
        await rollup_day(day.isoformat(), int(top))
        # The id mark first: cut short between the two, the day is rolled again
        # next time rather than its late rows skipped.
        await _set_setting(ROLLED_ID_SETTING, str(top))
        await _set_setting(ROLLED_SETTING, day.isoformat())
        rolled.append(day.isoformat())
        day += _dt.timedelta(days=1)
    await _set_setting(ROLLED_ID_SETTING, str(top))
    return rolled


async def _late_days(seen_id: int, top_id: int, done: str, now: float) -> tuple[list[str], int]:
    """Rolled days (through ``done``) that got rows with an id past ``seen_id`` and are
    rolled again, and the time from which raw rows are all still here.

    Rolled again: days whose raw rows are all still here: since the last prune's
    cutoff, or, when no prune has run yet (the mark is set before a prune deletes
    anything, so nothing was deleted), the keep window as it stood when ``done`` was
    rolled, not as it stands now: a restart days later still rolls in that day's late
    rows. A day the next prune drops is rolled again first, so its late rows count
    before they go. Late rows from before that time are added to their days instead
    (see ``_add_late_rows``)."""
    _, done_end = day_bounds(done)
    gone = await _get_setting(PRUNED_SETTING)
    if gone and gone.isdigit():
        keep_start = int(gone)
    else:
        keep_start = obs_cutoff(min(now, done_end), await obs_keep_days())

    async def q(conn_db):
        async with conn_db.readonly() as conn:
            async with conn.execute(
                # +at: walk only the new ids (by rowid), never the kept time range
                "SELECT MIN(at) AS a, MAX(at) AS b FROM othex_obs "
                "WHERE id > ? AND id <= ? AND +at < ? AND +at >= ?",
                (seen_id, top_id, done_end, keep_start),
            ) as cur:
                return await cur.fetchone()

    row = await _with_table(q)
    if row is None or row["a"] is None:
        return [], keep_start
    out = []
    day = _dt.date.fromisoformat(day_of(int(row["a"])))
    last = _dt.date.fromisoformat(day_of(int(row["b"])))
    while day <= last:
        if day_bounds(day.isoformat())[0] >= keep_start:  # partly pruned ones are added to
            out.append(day.isoformat())
        day += _dt.timedelta(days=1)
    return out, keep_start


def _merged(old: tuple, new: tuple) -> tuple:
    """Two parts of one day's metric (n, p50, min, max, avg) as one: counts add up, the
    lowest and highest and the average follow; the median is the larger part's."""
    n1, p1, lo1, hi1, av1 = old
    n2, p2, lo2, hi2, av2 = new
    n1, n2 = n1 or 0, n2 or 0
    los = [v for v in (lo1, lo2) if v is not None]
    his = [v for v in (hi1, hi2) if v is not None]
    if av1 is not None and av2 is not None and n1 + n2:
        avg = (av1 * n1 + av2 * n2) / (n1 + n2)
    else:
        avg = av1 if av2 is None else av2
    p50 = p1 if p2 is None or (p1 is not None and n1 >= n2) else p2
    return n1 + n2, p50, min(los) if los else None, max(his) if his else None, avg


async def _add_late_rows(seen_id: int, top_id: int, before: int) -> list[str]:
    """Add late rows (ids past ``seen_id`` up to ``top_id``) from before ``before``, of
    days partly or wholly pruned already (a packet queued across a clock set forward,
    or heard after a clock set back past a prune), to what their days have: the rest of
    their raw rows is gone, so they cannot be rolled again. Distinct counts and medians
    are then close, not exact. The mark moves in the same write, so a late row is added
    once. Returns the days added to."""
    rows = await obs_after_id(seen_id, before, "id <= ?", (top_id,))
    if not rows:
        return []
    late = await asyncio.to_thread(rollup_rows, rows)

    async def q(conn_db):
        async with conn_db.tx() as conn:
            for day, key, metric, *part in late:
                async with conn.execute(
                    "SELECT n, p50, min, max, avg FROM othex_stats_daily "
                    "WHERE day = ? AND key = ? AND metric = ?",
                    (day, key, metric),
                ) as cur:
                    old = await cur.fetchone()
                agg = _merged(tuple(old), tuple(part)) if old is not None else tuple(part)
                await conn.execute(
                    "INSERT OR REPLACE INTO othex_stats_daily "
                    "(day, key, metric, n, p50, min, max, avg) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (day, key, metric, *agg),
                )
            await conn.execute(SETTING_SQL, (ROLLED_ID_SETTING, str(top_id), int(_now())))

    await _with_table(q)
    return sorted({day_of(int(r["at"])) for r in rows})


async def daily_rows(key: str, since_day: str) -> list[dict]:
    async def q(conn_db):
        async with conn_db.readonly() as conn:
            async with conn.execute(
                "SELECT day, key, metric, n, p50, min, max, avg FROM othex_stats_daily "
                "WHERE key = ? AND day >= ? ORDER BY day",
                (key, since_day),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    return await _with_table(q)


# --------------------------------------------------------------- retention


async def prune(now: float | None = None) -> dict:
    """Drop rows past their keep window. Returns the counts removed."""
    now = _now() if now is None else now
    cutoff = obs_cutoff(now, await obs_keep_days())
    daily_cutoff = day_of(int(now) - DAILY_KEEP_DAYS * 86400)
    dm_cutoff = (int(now) - DM_KEEP_DAYS * 86400) * 1000
    removed = {"obs": 0, "daily": 0, "dm_delivery": 0, "kept_aside": 0}

    async def chunk(sql: str, params: tuple) -> int:
        async def q(conn_db):
            async with conn_db.tx() as conn:
                cur = await conn.execute(sql, params)
                n = cur.rowcount
                await cur.close()
            return n

        return await _with_table(q)

    # Marked first: a prune cut short has already deleted some rows before the cutoff,
    # so no day before it may be rolled again from what is left.
    gone = await _get_setting(PRUNED_SETTING)
    if not (gone and gone.isdigit() and int(gone) >= cutoff):
        await _set_setting(PRUNED_SETTING, str(cutoff))
    rolled = await _get_setting(ROLLED_ID_SETTING)
    seen = int(rolled) if rolled and rolled.isdigit() else 0  # nothing rolled: nothing goes
    while True:  # in chunks: a big first prune never holds the database for long
        n = await chunk(PRUNE_OBS_SQL, (cutoff, seen, PRUNE_CHUNK))
        removed["obs"] += n
        if n < PRUNE_CHUNK:
            break
        await asyncio.sleep(0)
    removed["daily"] = await chunk("DELETE FROM othex_stats_daily WHERE day < ?", (daily_cutoff,))
    removed["dm_delivery"] = await chunk(
        "DELETE FROM othex_dm_delivery WHERE sent_ms < ?", (dm_cutoff,)
    )
    from app.othex import channel_slots

    removed["kept_aside"] = await channel_slots.prune_unplaced(now)
    return removed


async def retention_spans(conn, now: float | None = None) -> dict | None:
    """For the database preview: what the stats tables hold and keep.

    Uses the caller's connection; None before the tables exist.
    """
    async with conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN "
        "('othex_obs', 'othex_stats_daily', 'othex_dm_delivery', 'othex_settings')"
    ) as cur:
        have = {r[0] for r in await cur.fetchall()}
    if "othex_obs" not in have:
        return None
    now = int(_now() if now is None else now)
    keep = OBS_KEEP_DEFAULT
    if "othex_settings" in have:
        async with conn.execute(
            "SELECT value FROM othex_settings WHERE key = ?", (KEEP_SETTING,)
        ) as cur:
            row = await cur.fetchone()
        if row is not None and str(row[0]).isdigit():
            keep = min(max(int(row[0]), OBS_KEEP_MIN), OBS_KEEP_MAX)

    async def span(sql: str, params: tuple = ()) -> dict:
        async with conn.execute(sql, params) as cur:
            row = await cur.fetchone()
        count = int(row[0] or 0) if row else 0
        return {
            "count": count,
            "oldest": row[1] if count else None,
            "newest": row[2] if count else None,
        }

    out: dict[str, Any] = {}
    obs = await span("SELECT COUNT(*), MIN(at), MAX(at) FROM othex_obs")
    old = await span(
        "SELECT COUNT(*), MIN(at), MAX(at) FROM othex_obs WHERE at < ?", (obs_cutoff(now, keep),)
    )
    out["observations"] = {**obs, "keep_days": keep, "past_keep": old["count"]}
    if "othex_stats_daily" in have:
        daily = await span("SELECT COUNT(*), MIN(day), MAX(day) FROM othex_stats_daily")
        out["daily"] = {**daily, "keep_days": DAILY_KEEP_DAYS}
    if "othex_dm_delivery" in have:
        dm = await span(
            "SELECT COUNT(*), MIN(sent_ms) / 1000, MAX(sent_ms) / 1000 FROM othex_dm_delivery"
        )
        out["dm_delivery"] = {**dm, "keep_days": DM_KEEP_DAYS}
    return out


async def maintain() -> None:
    """Roll finished days, then prune (the rollup must see a day before it goes). Both
    by one clock reading: one set forward in between would prune a day never rolled."""
    now = _now()
    await rollup_catch_up(now)
    await prune(now)


async def _maintain_loop() -> None:
    backfilled, failed = False, 0
    while True:
        if not backfilled:  # tried again each pass until it finishes (it resumes)
            try:
                await backfill()
                backfilled = True
            except asyncio.CancelledError:
                raise
            except Exception:
                failed += 1
                logger.exception("Othex: mesh stats backfill failed; trying again later")
        # upkeep waits for a backfill that failed part way: rolling and pruning
        # before it finishes would leave its older rows out of the daily sums.
        # After a few failed tries it runs anyway (the stats must not stall).
        if not backfilled and failed < BACKFILL_TRIES:
            await asyncio.sleep(MAINTAIN_EVERY)
            continue
        try:
            await maintain()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Othex: mesh stats upkeep failed; trying again later")
        await asyncio.sleep(MAINTAIN_EVERY)


async def start_capture() -> None:
    """Note when live capture began (the backfill stops there) and start taking rows."""
    global _capturing
    await ensure_schema()
    if await _get_setting(STARTED_SETTING) is None:
        await _set_setting(STARTED_SETTING, str(int(_now())))
    _capturing = True


# ------------------------------------------------------------------ routes


class StatsSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    obs_keep_days: StrictInt = Field(ge=OBS_KEEP_MIN, le=OBS_KEEP_MAX)


async def _settings_answer() -> dict:
    return {
        "obs_keep_days": await obs_keep_days(),
        "obs_keep_min": OBS_KEEP_MIN,
        "obs_keep_max": OBS_KEEP_MAX,
        "daily_keep_days": DAILY_KEEP_DAYS,
        "dm_keep_days": DM_KEEP_DAYS,
        "capture": capture_counts(),
    }


@router.get("/settings")
async def stats_settings_get() -> dict:
    return await _settings_answer()


@router.put("/settings")
async def stats_settings_put(update: StatsSettings) -> dict:
    """How long raw observations are kept (app database only; the next hourly
    prune applies it)."""
    await _set_setting(KEEP_SETTING, str(update.obs_keep_days))
    return await _settings_answer()


# ----------------------------------------------------------------- install


def install(app: FastAPI) -> None:
    """Wrap the ACK tracker now; run the writer and hourly upkeep in the lifespan."""
    install_ack_tracking()
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan_with_meshobs(a):
        global _capturing
        async with inner(a) as state:
            tasks: list[asyncio.Task] = []
            try:
                await start_capture()
                tasks = [
                    asyncio.create_task(_writer_loop()),
                    asyncio.create_task(_maintain_loop()),
                ]
            except Exception:
                logger.exception("Othex: mesh stats could not start")
            try:
                yield state
            finally:
                _capturing = False
                for task in tasks:
                    task.cancel()
                for task in tasks:
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass
                try:
                    if _writing is not None and not _writing.done():
                        await _writing  # the write the stop found under way
                except Exception:
                    logger.debug("Othex: mesh stats write failed at stop", exc_info=True)
                try:
                    await flush()  # what was heard before the stop
                except Exception:
                    logger.debug("Othex: last mesh stats write failed", exc_info=True)

    app.router.lifespan_context = lifespan_with_meshobs  # pyright: ignore[reportAttributeAccessIssue]
