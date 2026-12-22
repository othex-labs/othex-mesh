"""Othex: per-node favorite flag and a short private note.

Kept in the app's own database only (table ``othex_node_meta``). Nothing here
touches the radio or goes on air; the radio's own contact favorites are
separate and stay as they are.

Othex 1.2.0: favorites are the watch list. ``quiet_after`` (seconds; NULL =
from the node's usual gap) says when a favorite counts as gone quiet, and
``quiet_since`` is set by the watch (``app.othex.meshwatch``) while it is.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr

from app import database as _database

logger = logging.getLogger(__name__)

router = APIRouter(tags=["othex"])

NOTE_MAX = 280
QUIET_AFTER_MIN = 15 * 60  # 0 = automatic (from the usual gap)
QUIET_AFTER_MAX = 30 * 86400
KEY_RE = re.compile(r"^[0-9a-f]{64}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

SCHEMA = """
CREATE TABLE IF NOT EXISTS othex_node_meta (
    public_key TEXT PRIMARY KEY,
    favorite INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL,
    quiet_after INTEGER,
    quiet_since INTEGER
);
"""
# Othex 1.2.0 columns, added to a table made by an older version.
_ADDED_COLUMNS = (("quiet_after", "INTEGER"), ("quiet_since", "INTEGER"))
_COLUMNS = "public_key, favorite, note, updated_at, quiet_after, quiet_since"

# Tests swap this for an in-memory Database.
db = None
_schema_db: object | None = None


def _db():
    return db if db is not None else _database.db


async def ensure_schema() -> None:
    async with _db().tx() as conn:
        await conn.executescript(SCHEMA)
        async with conn.execute("PRAGMA table_info(othex_node_meta)") as cur:
            have = {r[1] for r in await cur.fetchall()}
        for name, kind in _ADDED_COLUMNS:
            if name not in have:
                await conn.execute(f"ALTER TABLE othex_node_meta ADD COLUMN {name} {kind}")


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
    global _schema_db
    _schema_db = None


def _row(r) -> dict:
    return {
        "public_key": r["public_key"],
        "favorite": bool(r["favorite"]),
        "note": r["note"] or "",
        "updated_at": r["updated_at"],
        "quiet_after": r["quiet_after"],
        "quiet_since": r["quiet_since"],
    }


def _blank(key: str, updated_at: int | None = None) -> dict:
    return {
        "public_key": key,
        "favorite": False,
        "note": "",
        "updated_at": updated_at,
        "quiet_after": None,
        "quiet_since": None,
    }


def clean_note(note: str) -> str:
    """One short note: control characters dropped (line breaks kept), trimmed."""
    note = _CONTROL_RE.sub("", note.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if len(note) > NOTE_MAX:
        raise HTTPException(status_code=422, detail=f"Keep the note to {NOTE_MAX} characters.")
    return note


def clean_key(public_key: str) -> str:
    key = public_key.strip().lower()
    if not KEY_RE.match(key):
        raise HTTPException(status_code=422, detail="That is not a node key.")
    return key


async def list_meta() -> list[dict]:
    async def q(conn_db) -> list[dict]:
        async with conn_db.readonly() as conn:
            async with conn.execute(
                f"SELECT {_COLUMNS} FROM othex_node_meta ORDER BY updated_at DESC"
            ) as cur:
                return [_row(r) for r in await cur.fetchall()]

    return await _with_table(q)


async def get_meta(key: str) -> dict:
    async def q(conn_db) -> dict:
        async with conn_db.readonly() as conn:
            async with conn.execute(
                f"SELECT {_COLUMNS} FROM othex_node_meta WHERE public_key = ?",
                (key,),
            ) as cur:
                r = await cur.fetchone()
        return _row(r) if r else _blank(key)

    return await _with_table(q)


async def save_meta(
    key: str, favorite: bool | None, note: str | None, quiet_after: int | None = None
) -> dict:
    """Change the given fields; a row with no favorite, no note and no quiet
    time is removed. ``quiet_after`` 0 goes back to automatic."""

    async def q(conn_db) -> dict:
        now = int(time.time())
        async with conn_db.tx() as conn:
            async with conn.execute(
                "SELECT favorite, note, quiet_after, quiet_since FROM othex_node_meta "
                "WHERE public_key = ?",
                (key,),
            ) as cur:
                r = await cur.fetchone()
            fav = bool(r["favorite"]) if r else False
            text = (r["note"] or "") if r else ""
            after = r["quiet_after"] if r else None
            since = r["quiet_since"] if r and fav else None
            if favorite is not None:
                fav = favorite
            if note is not None:
                text = note
            if quiet_after is not None:
                after = quiet_after or None
            if not fav:
                since = None  # only the watch list goes quiet
            if not fav and not text and after is None:
                await conn.execute("DELETE FROM othex_node_meta WHERE public_key = ?", (key,))
                return _blank(key, now)
            await conn.execute(
                "INSERT INTO othex_node_meta "
                "(public_key, favorite, note, updated_at, quiet_after, quiet_since) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(public_key) DO UPDATE SET "
                "favorite = excluded.favorite, note = excluded.note, "
                "updated_at = excluded.updated_at, quiet_after = excluded.quiet_after, "
                "quiet_since = excluded.quiet_since",
                (key, 1 if fav else 0, text, now, after, since),
            )
        return {
            "public_key": key,
            "favorite": fav,
            "note": text,
            "updated_at": now,
            "quiet_after": after,
            "quiet_since": since,
        }

    return await _with_table(q)


async def set_quiet_since(key: str, since: int | None) -> bool:
    """The watch marks a favorite quiet (a time) or back (None). True when it changed."""

    async def q(conn_db) -> bool:
        async with conn_db.tx() as conn:
            cur = await conn.execute(
                "UPDATE othex_node_meta SET quiet_since = ? WHERE public_key = ? "
                "AND favorite = 1 AND quiet_since IS NOT ?",
                (since, key, since),
            )
            changed = cur.rowcount > 0
            await cur.close()
        return changed

    return await _with_table(q)


class NodeMetaUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    favorite: StrictBool | None = None
    note: StrictStr | None = None
    quiet_after: StrictInt | None = None  # seconds; 0 = automatic


@router.get("/node-meta")
async def node_meta_list() -> list[dict]:
    return await list_meta()


@router.get("/node-meta/{public_key}")
async def node_meta_get(public_key: str) -> dict:
    return await get_meta(clean_key(public_key))


@router.put("/node-meta/{public_key}")
async def node_meta_put(public_key: str, update: NodeMetaUpdate) -> dict:
    key = clean_key(public_key)
    note = clean_note(update.note) if update.note is not None else None
    after = update.quiet_after
    if after is not None and after != 0 and not QUIET_AFTER_MIN <= after <= QUIET_AFTER_MAX:
        raise HTTPException(
            status_code=422,
            detail="Quiet after is 0 (automatic) or 15 minutes to 30 days, in seconds.",
        )
    return await save_meta(key, update.favorite, note, after)
