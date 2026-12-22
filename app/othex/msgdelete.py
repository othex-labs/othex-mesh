"""Othex: delete our own sent messages from the archive.

The mesh cannot unsend: a message is on air the moment it is sent. This removes
it from this app's archive only (every device that views it), so it is a local
delete, never a transmit, and it works in read-only mode too.

How it works:

- Soft delete first. ``othex_message_deleted`` holds a ``deleted_at`` marker per
  message. Marked messages are left out of the timeline, search, jump-to-message,
  unread counts and conversation last-message times (one hook in
  ``MessageRepository._build_blocked_incoming_clause``), and out of the message
  totals and channel counts on the Stats views.
- The row itself stays for the undo window, so echoes, repeats and the other
  radios' copies of the same send still match it (the core app's dedup) instead of
  coming back as a new message.
- Undo removes the marker.
- After ``PURGE_AFTER`` (24 h) the message is removed for good: the message row,
  its heard-by / sent rows (``othex_message_heard``) and its raw packets (so
  the core app's historical decryption cannot bring the text back). The purge runs
  at startup and then every hour.
- A pending DM retry or channel echo resend for the message checks the marker
  right before it would transmit, and stops.
- Every open client is told over the websocket (``othex_message_deleted`` /
  ``othex_message_restored``) and removes or restores the message live.

Only our own messages can be deleted: outgoing rows, plus rows stored as
received whose sender key (or, for a keyless DM, the DM partner) is one of this
profile's radios. A channel sender name alone never counts: anyone can pick the
same name.

Ids removed for good are kept in ``othex_message_purged`` for a week, so a
client that was offline through the whole undo window still hides them and
Undo answers 410 instead of 404.

Why no core-numbered migration: see ``radio_store`` (an Othex ``_064``
would collide with the core app's next migration). The table is created with
``CREATE TABLE IF NOT EXISTS`` after the core app's migrations, in the app lifespan.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException

from app.database import db  # tests patch app.othex.msgdelete.db

logger = logging.getLogger(__name__)

PURGE_AFTER = 24 * 3600
PURGE_EVERY = 3600
PURGED_KEEP = 7 * 24 * 3600  # how long purged ids are still reported to clients
DELETED_EVENT = "othex_message_deleted"
RESTORED_EVENT = "othex_message_restored"
TABLE = "othex_message_deleted"
PURGED_TABLE = "othex_message_purged"

NOT_OWN_DETAIL = "Only your own sent messages can be deleted."
NOT_FOUND_DETAIL = "Message not found"
GONE_DETAIL = "This message was already removed for good."
NOT_DELETED_DETAIL = "This message is not deleted."

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    deleted_at INTEGER NOT NULL,
    type TEXT NOT NULL,
    conversation_key TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_othex_message_deleted_at ON {TABLE}(deleted_at);
CREATE TABLE IF NOT EXISTS {PURGED_TABLE} (
    message_id INTEGER PRIMARY KEY,
    purged_at INTEGER NOT NULL
);
"""

# Ids with a deleted marker in this process's database. The marker table is the
# truth; this mirror lets core queries skip the filter when nothing is
# deleted, and lets the send loops check without a database read.
_deleted: set[int] = set()
# one delete / undo / purge at a time, so the mirror and the table agree
_lock = asyncio.Lock()


def _now() -> int:
    return int(time.time())


# ------------------------------------------------------------------ query hooks


def hidden_clause(prefix: str = "") -> str:
    """SQL condition that leaves deleted messages out ("" when none are deleted).

    ``prefix`` is the message table alias with its dot (``"m."``) or ``""``.
    """
    if not _deleted:
        return ""
    return f"{prefix}id NOT IN (SELECT message_id FROM {TABLE})"


def and_visible(alias: str = "") -> str:
    """`` AND <hidden_clause>`` for appending to a WHERE, or ""."""
    clause = hidden_clause(f"{alias}." if alias else "")
    return f" AND {clause}" if clause else ""


def is_deleted(message_id: int | None) -> bool:
    """True when the message is marked deleted (send loops check this before a transmit)."""
    return message_id is not None and int(message_id) in _deleted


def deleted_ids() -> list[int]:
    return sorted(_deleted)


def _reset_for_tests() -> None:
    _deleted.clear()


# ------------------------------------------------------------------ schema


async def ensure_schema() -> None:
    """Create the marker table (once) and load the deleted ids."""
    async with db.tx() as conn:
        async with conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (TABLE,)
        ) as cur:
            existed = await cur.fetchone() is not None
        await conn.executescript(SCHEMA)
    async with db.readonly() as conn:
        async with conn.execute(f"SELECT message_id FROM {TABLE}") as cur:
            ids = {int(r[0]) for r in await cur.fetchall()}
    _deleted.clear()
    _deleted.update(ids)
    if not existed:
        logger.info("Othex: created table %s (message delete, undo, purge after 24 h)", TABLE)
    logger.info("Othex: message delete ready, %d deleted message(s) waiting for purge", len(ids))


# ------------------------------------------------------------------ own messages


async def own_identities() -> tuple[set[str], set[str]]:
    """Public keys (lower case) and node names of this profile's radios."""
    keys: set[str] = set()
    names: set[str] = set()
    try:
        from app.othex import radio_store

        for row in await radio_store.list_radios():
            if row.get("pubkey"):
                keys.add(str(row["pubkey"]).lower())
            if row.get("name"):
                names.add(str(row["name"]))
    except Exception:
        logger.debug("Othex: radio list unavailable for the own-message check", exc_info=True)
    try:
        from app.services.radio_runtime import radio_runtime

        mc = radio_runtime.meshcore
        info = (getattr(mc, "self_info", None) or {}) if mc is not None else {}
        if info.get("public_key"):
            keys.add(str(info["public_key"]).lower())
        if info.get("name"):
            names.add(str(info["name"]))
    except Exception:
        logger.debug("Othex: main radio identity unavailable", exc_info=True)
    return keys, names


def is_own(message: Any, keys: set[str]) -> bool:
    """Sent by us: an outgoing row, or a copy of our send stored as received.

    Copies of a channel send that another of our radios hears merge into the
    outgoing row (the core app's channel dedup), so an incoming channel row is ours
    only when its sender key is one of our radios (a send from outside this
    app). A matching name alone never counts: anyone can pick the same name.
    """
    if message.outgoing:
        return True
    sender_key = (message.sender_key or "").lower()
    if sender_key:
        return sender_key in keys
    # a keyless DM from one of our radios to another, stored on the receiving side
    return message.type == "PRIV" and (message.conversation_key or "").lower() in keys


# ------------------------------------------------------------------ actions


def _stats_changed() -> None:
    """The stats views cache their reads: a delete or purge shows right away."""
    from app.othex import meshstats

    meshstats.reset_cache()


def _broadcast(event: str, data: dict) -> None:
    try:
        from app.websocket import broadcast_event

        broadcast_event(event, data, realtime=False)  # never forwarded to fanout
    except Exception:  # no loop / no clients: clients resync on reconnect
        logger.debug("Othex: %s broadcast skipped", event, exc_info=True)


async def delete_message(message_id: int) -> dict:
    from app.repository import MessageRepository

    async with _lock:
        message = await MessageRepository.get_by_id(message_id)
        if message is None:
            raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)
        if message_id in _deleted:
            deleted_at = await _deleted_at(message_id)
            return _result(message, deleted_at or _now())
        keys, _names = await own_identities()
        if not is_own(message, keys):
            raise HTTPException(status_code=403, detail=NOT_OWN_DETAIL)
        deleted_at = _now()
        async with db.tx() as conn:
            await conn.execute(
                f"INSERT OR IGNORE INTO {TABLE} (message_id, deleted_at, type, conversation_key) "
                "VALUES (?, ?, ?, ?)",
                (message_id, deleted_at, message.type, message.conversation_key),
            )
        _deleted.add(message_id)
    _stats_changed()
    logger.info("Othex: message %d deleted from the archive (undo for 24 h)", message_id)
    result = _result(message, deleted_at)
    _broadcast(DELETED_EVENT, result)
    return result


async def restore_message(message_id: int) -> dict:
    from app.repository import MessageRepository

    async with _lock:
        message = await MessageRepository.get_by_id(message_id)
        if message is None:
            gone = message_id in _deleted or await _was_purged(message_id)
            raise HTTPException(
                status_code=410 if gone else 404,
                detail=GONE_DETAIL if gone else NOT_FOUND_DETAIL,
            )
        if message_id not in _deleted:
            raise HTTPException(status_code=409, detail=NOT_DELETED_DETAIL)
        deleted_at = await _deleted_at(message_id)
        if deleted_at is not None and _now() >= deleted_at + PURGE_AFTER:
            # past the undo window: the next purge removes it, whatever happens now
            raise HTTPException(status_code=410, detail=GONE_DETAIL)
        async with db.tx() as conn:
            await conn.execute(f"DELETE FROM {TABLE} WHERE message_id = ?", (message_id,))
        _deleted.discard(message_id)
    _stats_changed()
    logger.info("Othex: message %d restored to the archive", message_id)
    payload = {
        "message_id": message_id,
        "type": message.type,
        "conversation_key": message.conversation_key,
        "message": message.model_dump(),
    }
    _broadcast(RESTORED_EVENT, payload)
    return payload


async def _was_purged(message_id: int) -> bool:
    async with db.readonly() as conn:
        async with conn.execute(
            f"SELECT 1 FROM {PURGED_TABLE} WHERE message_id = ?", (message_id,)
        ) as cur:
            return await cur.fetchone() is not None


async def _deleted_at(message_id: int) -> int | None:
    async with db.readonly() as conn:
        async with conn.execute(
            f"SELECT deleted_at FROM {TABLE} WHERE message_id = ?", (message_id,)
        ) as cur:
            row = await cur.fetchone()
    return int(row[0]) if row else None


def _result(message: Any, deleted_at: int) -> dict:
    return {
        "message_id": message.id,
        "type": message.type,
        "conversation_key": message.conversation_key,
        "deleted_at": deleted_at,
        "purge_at": deleted_at + PURGE_AFTER,
    }


async def purge(now: int | None = None) -> int:
    """Remove messages deleted more than ``PURGE_AFTER`` ago, for good. Returns the count."""
    now = now if now is not None else _now()
    cutoff = now - PURGE_AFTER
    async with _lock:
        async with db.tx() as conn:
            await conn.execute(
                f"DELETE FROM {PURGED_TABLE} WHERE purged_at <= ?", (now - PURGED_KEEP,)
            )
            async with conn.execute(
                f"SELECT message_id FROM {TABLE} WHERE deleted_at <= ?", (cutoff,)
            ) as cur:
                ids = [int(r[0]) for r in await cur.fetchall()]
            if ids:
                marks = ",".join("?" for _ in ids)
                await conn.execute(f"DELETE FROM raw_packets WHERE message_id IN ({marks})", ids)
                await conn.execute(f"DELETE FROM messages WHERE id IN ({marks})", ids)
                await conn.execute(f"DELETE FROM {TABLE} WHERE message_id IN ({marks})", ids)
                await conn.executemany(
                    f"INSERT OR REPLACE INTO {PURGED_TABLE} (message_id, purged_at) VALUES (?, ?)",
                    [(i, now) for i in ids],
                )
            if await _has_table(conn, "othex_message_heard"):
                # also any heard-by row a late echo wrote for a purged message
                # (message ids are AUTOINCREMENT, never reused)
                await conn.execute(
                    "DELETE FROM othex_message_heard "
                    f"WHERE message_id IN (SELECT message_id FROM {PURGED_TABLE})"
                )
            if await _has_table(conn, "othex_mesh_heard"):
                await conn.execute(
                    "DELETE FROM othex_mesh_heard "
                    f"WHERE message_id IN (SELECT message_id FROM {PURGED_TABLE})"
                )
            if await _has_table(conn, "othex_dm_delivery"):
                # the stats' delivery record of a purged DM (a late ACK may write one too)
                await conn.execute(
                    "DELETE FROM othex_dm_delivery "
                    f"WHERE message_id IN (SELECT message_id FROM {PURGED_TABLE})"
                )
        _deleted.difference_update(ids)
    if ids:
        _stats_changed()
        logger.info("Othex: %d deleted message(s) removed for good", len(ids))
    return len(ids)


async def _has_table(conn, name: str) -> bool:
    async with conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ) as cur:
        return await cur.fetchone() is not None


async def _purge_loop() -> None:
    while True:
        try:
            await purge()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Othex: purge of deleted messages failed; trying again later")
        await asyncio.sleep(PURGE_EVERY)


# ------------------------------------------------------------------ routes

router = APIRouter(prefix="/othex/messages", tags=["othex"])


@router.get("/deleted")
async def list_deleted() -> dict:
    """Deleted ids (with their purge time) and ids purged this past week.

    Clients resync with this on connect: an id in neither list was restored.
    """
    async with db.readonly() as conn:
        async with conn.execute(f"SELECT message_id, deleted_at FROM {TABLE}") as cur:
            deleted = {int(r[0]): int(r[1]) + PURGE_AFTER for r in await cur.fetchall()}
        async with conn.execute(f"SELECT message_id FROM {PURGED_TABLE}") as cur:
            purged = sorted(int(r[0]) for r in await cur.fetchall())
    return {
        "ids": sorted(deleted),
        "purge_at": {str(k): v for k, v in deleted.items()},
        "purged": purged,
        "purge_after_seconds": PURGE_AFTER,
        "now": _now(),
    }


RECENT_LIMIT = 200


@router.get("/deleted/recent")
async def list_recent() -> dict:
    """The deleted messages still in the undo window, newest delete first.

    Feeds the "Recently deleted" list: the text, where it was, and how long
    Restore still works. Only messages this app deleted are here (our own sends).
    """
    async with db.readonly() as conn:
        async with conn.execute(
            f"SELECT d.message_id, d.deleted_at, d.type, d.conversation_key, "
            f"m.text, m.received_at FROM {TABLE} d JOIN messages m ON m.id = d.message_id "
            "ORDER BY d.deleted_at DESC, d.message_id DESC LIMIT ?",
            (RECENT_LIMIT,),
        ) as cur:
            rows = await cur.fetchall()
    now = _now()
    items = [
        {
            "message_id": int(r[0]),
            "deleted_at": int(r[1]),
            "purge_at": int(r[1]) + PURGE_AFTER,
            "type": r[2],
            "conversation_key": r[3],
            "text": r[4] or "",
            "received_at": int(r[5]) if r[5] is not None else None,
        }
        for r in rows
        if int(r[1]) + PURGE_AFTER > now
    ]
    return {"items": items, "now": now, "purge_after_seconds": PURGE_AFTER}


@router.delete("/{message_id}")
async def delete_route(message_id: int) -> dict:
    return await delete_message(message_id)


@router.post("/{message_id}/restore")
async def restore_route(message_id: int) -> dict:
    return await restore_message(message_id)


def install(app: FastAPI) -> None:
    """Create the table, then purge at startup and hourly, inside the app's lifespan."""
    app.include_router(router, prefix="/api")
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan_with_msgdelete(a):
        async with inner(a) as state:
            task: asyncio.Task | None = None
            try:
                await ensure_schema()
                task = asyncio.create_task(_purge_loop())
            except Exception:
                logger.exception("Othex: message delete could not start")
            try:
                yield state
            finally:
                if task is not None:
                    task.cancel()
                    try:
                        await task
                    except BaseException:
                        pass

    app.router.lifespan_context = lifespan_with_msgdelete  # pyright: ignore[reportAttributeAccessIssue]
