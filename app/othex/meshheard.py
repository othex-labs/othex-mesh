"""Othex: did the wider mesh hear our own channel send? ("mesh heard" badge)

After each of our own channel sends, the public MeshCore analyzer (see
``app.othex.analyzer``) is asked about the packet about 10 seconds and about
60 seconds later. The answer (how many times the analyzer saw the packet) is
kept in the app's own database (table ``othex_mesh_heard``) and pushed to the
UI, which shows it next to the echo count: "2 echoes · mesh 33".

The lookups are GET requests for a packet hash only; nothing from the radio is
ever sent anywhere. They run only when the "analyzer lookups" switch is on
(table ``othex_settings``, key ``analyzer_lookups``), and it ships off.

A send that nobody echoed back has no stored raw packet, so its packet hash is
rebuilt from what we sent: the channel key, the sender timestamp and the
"name: text" the radio encrypted (GRP_TXT: channel hash, 2-byte MAC, AES-128
ECB of timestamp + flags + text). The same hash comes out as the radio's own.

Right before each request the switch and the message are checked again, with
no wait in between, so a lookup never goes out after the switch is turned off
or the message is deleted. At most ``LOOKUP_SLOTS`` lookups run at once.

The echo watchdog (``app.services.message_send``) waits for the first check
when the switch is on, and skips its resend when the mesh heard the message.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import sqlite3
import time
from typing import Any

from Crypto.Cipher import AES
from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, StrictBool

from app import database as _database
from app.othex import analyzer

logger = logging.getLogger(__name__)

router = APIRouter(tags=["othex"])

SETTING_KEY = "analyzer_lookups"
REV_KEY = "analyzer_lookups_rev"  # 1.2.0: goes up on every change (see lookups_state)
DEFAULT_ENABLED = False  # ships off: the operator turns lookups on
CHECK_AFTER_SECONDS = (10.0, 60.0)  # after the send (monotonic clock)
LOOKUP_SLOTS = 3  # lookups in flight at once, so a burst of sends does not fan out
FIRST_CHECK_WAIT_SECONDS = 22.0  # most the echo watchdog waits for the first check
STALE_SECONDS = 90  # a row still open this long after the send is done (restart)
ASK_AGAIN_SLACK = 3  # seconds past a due check before a client asks again
EVENT = "othex_mesh_heard"
SWITCH_EVENT = "othex_analyzer_lookups"
MAX_IDS = 200

MAX_TEXT_LEN = 160  # the radio's cap on "name: text" in a channel message
PAYLOAD_TYPE_GRP_TXT = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS othex_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS othex_mesh_heard (
    message_id INTEGER PRIMARY KEY,
    packet_hash TEXT NOT NULL,
    sent_at INTEGER NOT NULL,
    checks INTEGER NOT NULL DEFAULT 0,
    observers INTEGER,
    done INTEGER NOT NULL DEFAULT 0,
    checked_at INTEGER
);
"""

# Tests swap this for an in-memory Database.
db = None
_schema_db: object | None = None
_enabled: bool | None = None  # the switch, read once per database
# 1.2.0: the switch's revision, read with it. Every answer about the switch carries it,
# so a page drops an answer older than one it already has (a slow read, a stale PUT).
_rev: int | None = None
_rev_issued = 0  # the highest revision handed out, so two changes never share one
_switch_lock: asyncio.Lock | None = None
_switch_lock_loop: asyncio.AbstractEventLoop | None = None
_switch_offs = 0  # times the switch went off; a lookup planned across one is dropped
_offs_waiting = 0  # switch-offs not stored yet: nothing turns lookups on meanwhile

_first: dict[int, asyncio.Future] = {}  # message id -> heard at the first check
_tasks: set[asyncio.Task] = set()

_slot_sem: asyncio.Semaphore | None = None
_slot_loop: asyncio.AbstractEventLoop | None = None

# Tests replace these.
_sleep = asyncio.sleep
_monotonic = time.monotonic


def _now() -> int:
    return int(time.time())


def _new_boot(after: str | None = None) -> str:
    """A run's id: when it began (ms; past `after` when given) and a random part."""
    start = int(time.time() * 1000)
    if after:
        start = max(start, int(after.split(".")[0]) + 1)
    return f"{start}.{secrets.token_hex(4)}"


# 1.2.0: who gave a revision. A new one for each run of the server and each database
# it opens: revisions from a database restored from a backup (lower than the ones
# handed out before) are only compared with others from the same run, and a later
# run's word is newer than any of an earlier one's.
_boot = _new_boot()


def _db():
    return db if db is not None else _database.db


async def ensure_schema() -> None:
    async with _db().tx() as conn:
        await conn.executescript(SCHEMA)


async def _with_table(fn):
    global _schema_db, _enabled, _rev, _boot
    current = _db()
    if _schema_db is not current:
        # Taken before the await: two first uses at once both see "first use".
        previous = _schema_db
        await ensure_schema()
        if previous is not None and previous is not current and _schema_db is previous:
            # Another database: read its switch (a first use keeps a switch-off that
            # took effect at once), with revisions of its own.
            _enabled = None
            _rev = None
            _boot = _new_boot(_boot)
        _schema_db = current
    try:
        return await fn(current)
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        await ensure_schema()
        return await fn(current)


def reset_cache() -> None:
    global _schema_db, _enabled, _rev, _slot_sem, _slot_loop, _switch_lock, _offs_waiting
    _schema_db = None
    _offs_waiting = 0
    _enabled = None
    _rev = None
    _switch_lock = None
    _slot_sem = None
    _slot_loop = None
    for fut in _first.values():
        if not fut.done():
            fut.cancel()
    _first.clear()
    for task in list(_tasks):
        task.cancel()
    _tasks.clear()


# ---------------------------------------------------------------- packet hash


def firmware_text(sender_name: str | None, text: str) -> str:
    """The text the radio puts on air for a channel send of ``text``.

    The firmware (BaseChatMesh::sendGroupMessage) always writes its own name
    first: ``"%s: "`` then the text, cut to MAX_TEXT_LEN bytes in all.
    """
    return f"{sender_name or ''}: {text}"


def stored_firmware_text(stored_text: str, sender_name: str | None) -> str:
    """The on-air text of a stored outgoing channel row.

    The app stores "name: text" when the radio has a name and the bare text
    when it has none; on air the latter is ": text".
    """
    return stored_text if sender_name else firmware_text("", stored_text)


def channel_payload(key: bytes, sender_timestamp: int, text: str) -> bytes:
    """The GRP_TXT payload the radio sends for "name: text" on a channel."""
    body = text.encode("utf-8")[:MAX_TEXT_LEN]
    plain = sender_timestamp.to_bytes(4, "little") + b"\x00" + body
    if len(plain) % 16:
        plain += b"\x00" * (16 - len(plain) % 16)
    cipher = AES.new(key, AES.MODE_ECB).encrypt(plain)
    mac = hmac.new(key + b"\x00" * 16, cipher, hashlib.sha256).digest()[:2]
    return hashlib.sha256(key).digest()[:1] + mac + cipher


def rebuild_channel_hash(key_hex: str, sender_timestamp: int, text: str) -> str | None:
    """The packet hash (16 lowercase hex) of a channel message we sent.

    ``text`` is the on-air "name: text" (see ``firmware_text``). None when the
    key is not a 16-byte channel key or the timestamp does not fit.
    """
    try:
        key = bytes.fromhex(key_hex or "")
    except ValueError:
        return None
    if len(key) != 16 or not isinstance(sender_timestamp, int) or not text:
        return None
    if not 0 <= sender_timestamp <= 0xFFFFFFFF:
        return None
    payload = channel_payload(key, sender_timestamp, text)
    return hashlib.sha256(bytes([PAYLOAD_TYPE_GRP_TXT]) + payload).hexdigest()[:16]


async def stored_packet_hash(message_id: int) -> str | None:
    """The hash of the first raw packet stored for the message (an echo), if any."""
    from app.path_utils import calculate_packet_hash

    async with _db().readonly() as conn:
        async with conn.execute(
            "SELECT data FROM raw_packets WHERE message_id = ? ORDER BY id LIMIT 1",
            (message_id,),
        ) as cur:
            row = await cur.fetchone()
    if not row or not row["data"]:
        return None
    h = calculate_packet_hash(bytes(row["data"]))
    return None if h == "0" * 16 else h.lower()


async def own_channel_hash(message_id: int) -> str | None:
    """The rebuilt hash of one of our own channel sends (None for anything else)."""
    async with _db().readonly() as conn:
        async with conn.execute(
            "SELECT type, outgoing, conversation_key, sender_timestamp, text, sender_name "
            "FROM messages WHERE id = ?",
            (message_id,),
        ) as cur:
            row = await cur.fetchone()
    return own_send_hash(row) if row else None


def own_send_hash(row: Any) -> str | None:
    """The rebuilt hash for a messages row when it is our own channel send."""
    if row["type"] != "CHAN" or not row["outgoing"] or row["sender_timestamp"] is None:
        return None
    if not row["text"]:
        return None
    on_air = stored_firmware_text(row["text"], row["sender_name"])
    return rebuild_channel_hash(row["conversation_key"], row["sender_timestamp"], on_air)


async def _message_exists(message_id: int) -> bool:
    async with _db().readonly() as conn:
        async with conn.execute("SELECT 1 FROM messages WHERE id = ?", (message_id,)) as cur:
            return await cur.fetchone() is not None


# --------------------------------------------------------------------- switch


async def lookups_enabled() -> bool:
    return (await lookups_state())[0]


async def lookups_state() -> tuple[bool, int]:
    """The switch and its revision (0 until it was first changed). The revision only
    goes up, across restarts too: it is stored with the switch."""
    global _enabled, _rev
    if _enabled is not None and _rev is not None and _schema_db is _db():
        return _enabled, _rev

    async def q(conn_db) -> tuple[bool, int]:
        async with conn_db.readonly() as conn:
            async with conn.execute(
                "SELECT key, value FROM othex_settings WHERE key IN (?, ?)",
                (SETTING_KEY, REV_KEY),
            ) as cur:
                rows = {r["key"]: r["value"] for r in await cur.fetchall()}
        on = DEFAULT_ENABLED if SETTING_KEY not in rows else rows[SETTING_KEY] == "1"
        rev = rows.get(REV_KEY) or "0"
        return on, int(rev) if rev.isdigit() else 0

    on, rev = await _with_table(q)
    # A change made meanwhile (or the switch going off at once) is newer than this read.
    if _enabled is None:
        _enabled = on and not _offs_waiting
    if _rev is not None:
        return bool(_enabled), _rev
    _rev = rev
    return bool(_enabled), rev


def _cancel_planned() -> None:
    """Drop every planned lookup: none of them goes out, even after the switch
    is turned on again; the echo watchdog waiting on one hears "not heard"."""
    for fut in _first.values():
        if not fut.done():
            fut.set_result(False)
    _first.clear()  # a task cancelled before it ran never clears its own
    current = asyncio.current_task()
    for task in list(_tasks):
        if task is not current:  # a check turning it off stops itself (_stop)
            task.cancel()


def _lock() -> asyncio.Lock:
    global _switch_lock, _switch_lock_loop
    loop = asyncio.get_running_loop()
    if _switch_lock is None or _switch_lock_loop is not loop:
        _switch_lock, _switch_lock_loop = asyncio.Lock(), loop
    return _switch_lock


async def set_lookups_enabled(on: bool) -> bool:
    return (await set_lookups_state(on))[0]


async def set_lookups_state(on: bool) -> tuple[bool, int]:
    global _offs_waiting
    if on:
        return await _store_switch(True)
    # Off at once, before the write: a lookup about to go out sees it, and a change
    # stored meanwhile (an "on" made before it) does not turn lookups back on.
    _offs_waiting += 1
    try:
        return await _store_switch(False)
    finally:
        _offs_waiting = max(0, _offs_waiting - 1)


async def _store_switch(on: bool) -> tuple[bool, int]:
    global _enabled, _rev, _rev_issued, _switch_offs
    if not on:
        _enabled = False
        _switch_offs += 1
        _cancel_planned()
        # Off first, so no new lookup starts; then the ones already on the way stop
        # before the off is stored and answered.
        await analyzer.stop_lookups()
    # One change at a time, so the stored switch and revision always go together.
    async with _lock():
        _, current = await lookups_state()
        rev = max(current + 1, _rev_issued + 1, int(time.time() * 1000))
        _rev_issued = rev
        if not on:
            # Readers get the pair being stored, not "off" with the old "on" revision.
            _enabled, _rev = False, rev

        async def q(conn_db) -> None:
            async with conn_db.tx() as conn:
                for key, value in ((SETTING_KEY, "1" if on else "0"), (REV_KEY, str(rev))):
                    await conn.execute(
                        "INSERT INTO othex_settings (key, value, updated_at) VALUES (?, ?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                        "updated_at = excluded.updated_at",
                        (key, value, _now()),
                    )
                if not on:
                    # The cancelled checks are over: their records are final as they are.
                    await conn.execute("UPDATE othex_mesh_heard SET done = 1 WHERE done = 0")

        await _with_table(q)
        # An "on" stored while a switch-off waits for its turn is over already.
        _enabled, _rev = bool(on) and not _offs_waiting, rev
    logger.info("Othex: analyzer lookups %s", "on" if on else "off")
    _broadcast_switch(_enabled, rev)
    return _enabled, rev


# ------------------------------------------------------------------ the rows


def _ask_again_in(r, now: int, done: bool) -> int | None:
    """Seconds until an open record is worth asking for again, on this server's
    clock (clients use it as a delay, so their own clock never matters)."""
    if done:
        return None
    sent_at = int(r["sent_at"])
    checks = int(r["checks"] or 0)
    stale_at = sent_at + STALE_SECONDS
    due = sent_at + CHECK_AFTER_SECONDS[checks] if checks < len(CHECK_AFTER_SECONDS) else stale_at
    if due < now:  # overdue (a restart): ask once the server calls it done
        due = stale_at
    return int(max(0, min(due, stale_at) - now)) + ASK_AGAIN_SLACK


def _row(r, now: int, lookups: bool = True) -> dict:
    done = bool(r["done"]) or now - int(r["sent_at"]) > STALE_SECONDS
    return {
        "message_id": r["message_id"],
        "hash": r["packet_hash"],
        "sent_at": r["sent_at"],
        "checks": r["checks"],
        "observers": r["observers"],
        "done": done,
        "ask_again_in": _ask_again_in(r, now, done),
        # 1.2.0: no analyzer link while the lookups switch is off
        "url": analyzer.packet_page_url(r["packet_hash"]) if lookups else None,
    }


async def get_many(ids: list[int]) -> list[dict]:
    if not ids:
        return []
    lookups = await lookups_enabled()

    async def q(conn_db) -> list[dict]:
        marks = ",".join("?" for _ in ids)
        async with conn_db.readonly() as conn:
            async with conn.execute(
                "SELECT message_id, packet_hash, sent_at, checks, observers, done "
                f"FROM othex_mesh_heard WHERE message_id IN ({marks})",
                ids,
            ) as cur:
                rows = await cur.fetchall()
        now = _now()
        return [_row(r, now, lookups) for r in rows]

    return await _with_table(q)


async def get_one(message_id: int) -> dict | None:
    rows = await get_many([message_id])
    return rows[0] if rows else None


def _broadcast(item: dict | None) -> None:
    # Lookups off: no "mesh N" goes out, so a check stopped by the switch does
    # not bring a chip back that the switch just took away.
    if item is None or _enabled is not True:
        return
    try:
        from app.websocket import broadcast_event

        broadcast_event(EVENT, item)
    except Exception:
        logger.debug("Othex: mesh heard broadcast failed", exc_info=True)


def _broadcast_switch(on: bool, rev: int) -> None:
    """Every open page follows the switch: cached records are dropped and asked again."""
    try:
        from app.websocket import broadcast_event

        broadcast_event(SWITCH_EVENT, {"enabled": bool(on), "rev": rev, "boot": _boot})
    except Exception:
        logger.debug("Othex: analyzer switch broadcast failed", exc_info=True)


async def _store(message_id: int, packet_hash: str, sent_at: int) -> None:
    async def q(conn_db) -> None:
        async with conn_db.tx() as conn:
            await conn.execute(
                "INSERT OR IGNORE INTO othex_mesh_heard (message_id, packet_hash, sent_at) "
                "VALUES (?, ?, ?)",
                (message_id, packet_hash, sent_at),
            )

    await _with_table(q)


async def _record(message_id: int, packet_hash: str, observers: int | None, last: bool) -> None:
    """Store one check. No answer keeps the count; for the same hash the count
    never goes down (a later "not found" does not undo what the mesh saw)."""

    async def q(conn_db) -> None:
        async with conn_db.tx() as conn:
            await conn.execute(
                "UPDATE othex_mesh_heard SET checks = checks + 1, "
                "observers = CASE "
                "WHEN :obs IS NULL THEN observers "
                "WHEN packet_hash = :hash AND observers IS NOT NULL AND observers > :obs "
                "THEN observers "
                "ELSE :obs END, "
                "packet_hash = :hash, done = :done, checked_at = :at "
                "WHERE message_id = :id",
                {
                    "obs": observers,
                    "hash": packet_hash,
                    "done": 1 if last else 0,
                    "at": _now(),
                    "id": message_id,
                },
            )

    await _with_table(q)


async def _finish(message_id: int) -> None:
    async def q(conn_db) -> None:
        async with conn_db.tx() as conn:
            await conn.execute(
                "UPDATE othex_mesh_heard SET done = 1 WHERE message_id = ?", (message_id,)
            )

    await _with_table(q)


# ---------------------------------------------------------------- the checks


async def schedule(
    *, message_id: int, conversation_key: str, sender_timestamp: int, text: str
) -> bool:
    """Plan the lookups for one of our own channel sends. Never raises.

    ``text`` is what went on air, "name: text" (see ``firmware_text``).
    True when lookups were planned (the switch is on and the hash is known).
    """
    try:
        started = _monotonic()
        if not await lookups_enabled():
            return False
        offs = _switch_offs
        packet_hash = rebuild_channel_hash(conversation_key, sender_timestamp, text)
        if packet_hash is None:
            return False
        await _store(message_id, packet_hash, _now())
        if _enabled is not True or _switch_offs != offs:
            # Turned off while the record was written (even if on again by now):
            # this send's lookups were cancelled with the rest.
            await _finish(message_id)
            return False
        # No waits from here on, so a switch-off cannot slip in before the task is known.
        loop = asyncio.get_running_loop()
        _first[message_id] = loop.create_future()
        task = loop.create_task(_run(message_id, packet_hash, started))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return True
    except Exception:
        logger.debug("Othex: mesh heard lookups not planned for %s", message_id, exc_info=True)
        return False


def _settle(message_id: int, heard: bool) -> None:
    fut = _first.get(message_id)
    if fut is not None and not fut.done():
        fut.set_result(heard)


def _slots() -> asyncio.Semaphore:
    global _slot_sem, _slot_loop
    loop = asyncio.get_running_loop()
    if _slot_sem is None or _slot_loop is not loop:
        _slot_sem = asyncio.Semaphore(LOOKUP_SLOTS)
        _slot_loop = loop
    return _slot_sem


def _may_ask(message_id: int) -> bool:
    """The last word before a request goes out; no waits, so nothing changes
    between this answer and the request."""
    from app.othex.msgdelete import is_deleted

    return _enabled is True and _schema_db is _db() and not is_deleted(message_id)


async def _still_wanted(message_id: int) -> bool:
    from app.othex.msgdelete import is_deleted

    if is_deleted(message_id) or not await lookups_enabled():
        return False
    return await _message_exists(message_id)


async def _stop(message_id: int) -> None:
    await _finish(message_id)
    _settle(message_id, False)
    _broadcast(await get_one(message_id))


async def _run(message_id: int, packet_hash: str, started: float) -> None:
    try:
        for n, at in enumerate(CHECK_AFTER_SECONDS):
            # Deadlines from the send: a slow first answer does not push the second.
            await _sleep(max(0.0, started + at - _monotonic()))
            last = n == len(CHECK_AFTER_SECONDS) - 1
            if not await _still_wanted(message_id):
                await _stop(message_id)
                return
            # An echo's stored packet is the radio's own word on the hash.
            packet_hash = await stored_packet_hash(message_id) or packet_hash
            async with _slots():
                # Checked again after every wait above, then once more inside
                # lookup_packet right before the request, with no wait between.
                if not await _still_wanted(message_id):
                    await _stop(message_id)
                    return
                result = await analyzer.lookup_packet(
                    packet_hash, fresh=True, gate=lambda: _may_ask(message_id)
                )
            if result.get("skipped"):
                await _stop(message_id)
                return
            observers: int | None = None
            if result.get("available"):
                observers = int(result.get("observation_count") or 0) if result["found"] else 0
            await _record(message_id, packet_hash, observers, last)
            item = await get_one(message_id)
            if n == 0:
                _settle(message_id, bool(item and (item["observers"] or 0) > 0))
            _broadcast(item)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("Othex: mesh heard lookup failed for %s", message_id, exc_info=True)
        _settle(message_id, False)
    finally:
        _settle(message_id, False)
        _first.pop(message_id, None)


async def heard_count(message_id: int) -> int | None:
    """How often the analyzer saw one of our sends; None when lookups are off
    or there is no record. Exact-copy Resend is refused when it is above 0."""
    if not await lookups_enabled():
        return None
    item = await get_one(message_id)
    return None if item is None else int(item["observers"] or 0)


async def wait_first_check(
    message_id: int, timeout: float = FIRST_CHECK_WAIT_SECONDS
) -> bool | None:
    """Wait for the first lookup of a send: True when the mesh heard it,
    False when not (or no answer in time), None when no lookup was planned."""
    fut = _first.get(message_id)
    if fut is None:
        # Already checked (or the app restarted since): the stored answer.
        item = await get_one(message_id) if await lookups_enabled() else None
        if item is None:
            return None
        return (item["observers"] or 0) > 0
    try:
        return bool(await asyncio.wait_for(asyncio.shield(fut), timeout))
    except TimeoutError:
        return False


# ---------------------------------------------------------------------- API


def _parse_ids(ids: str) -> list[int]:
    out: list[int] = []
    for part in (ids or "").split(","):
        part = part.strip()
        if part.isdigit():
            out.append(int(part))
        if len(out) >= MAX_IDS:
            break
    return sorted(set(out))


@router.get("/mesh-heard")
async def mesh_heard(ids: str = Query("", max_length=4000)) -> dict[str, Any]:
    # Lookups off: no records, so no "mesh N" anywhere until it is turned on again.
    enabled, rev = await lookups_state()
    items = await get_many(_parse_ids(ids)) if enabled else []
    return {"enabled": enabled, "rev": rev, "boot": _boot, "items": items}


class LookupsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool


@router.get("/analyzer/lookups")
async def analyzer_lookups_get() -> dict:
    enabled, rev = await lookups_state()
    return {"enabled": enabled, "rev": rev, "boot": _boot}


@router.put("/analyzer/lookups")
async def analyzer_lookups_put(update: LookupsUpdate) -> dict:
    enabled, rev = await set_lookups_state(update.enabled)
    return {"enabled": enabled, "rev": rev, "boot": _boot}
