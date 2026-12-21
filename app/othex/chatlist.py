"""Othex: the chat list's last-message previews.

One read: the newest visible message of every conversation (deleted and
blocked messages left out, as everywhere else), its text cut to a preview.
The chat list loads this once and on reconnect; new messages update it live
from the websocket on the client.
"""

from __future__ import annotations

import time

from fastapi import APIRouter

from app.database import db  # tests patch app.othex.chatlist.db

PREVIEW_CHARS = 140
ACTIVITY_HOURS = 24 * 7

router = APIRouter(prefix="/chats", tags=["othex"])


def _state_key(msg_type: str, key: str) -> str | None:
    if msg_type == "CHAN":
        return f"channel-{key}"
    if msg_type == "PRIV":
        return f"contact-{key}"
    return None


async def latest_previews(
    blocked_keys: list[str] | None = None, blocked_names: list[str] | None = None
) -> dict[str, dict]:
    from app.repository import MessageRepository

    clause, params = MessageRepository._build_blocked_incoming_clause(
        "", blocked_keys, blocked_names
    )
    where = f"WHERE {clause}" if clause else ""
    async with db.readonly() as conn:
        # Newest by reception time, as the timeline orders it: an old packet
        # decrypted later gets a higher id but keeps its original time.
        async with conn.execute(
            "SELECT id, type, conversation_key, text, outgoing, sender_name, received_at "
            "FROM (SELECT id, type, conversation_key, text, outgoing, sender_name, "
            "received_at, ROW_NUMBER() OVER (PARTITION BY type, conversation_key "
            f"ORDER BY received_at DESC, id DESC) AS rn FROM messages {where}"
            ") WHERE rn = 1",
            params,
        ) as cur:
            rows = await cur.fetchall()
    out: dict[str, dict] = {}
    for r in rows:
        key = _state_key(r[1], r[2] or "")
        if key is None:
            continue
        out[key] = {
            "id": int(r[0]),
            "type": r[1],
            "text": (r[3] or "")[:PREVIEW_CHARS],
            "outgoing": bool(r[4]),
            "sender_name": r[5],
            "received_at": int(r[6] or 0),
        }
    return out


@router.get("/previews")
async def previews() -> dict:
    from app.repository import AppSettingsRepository

    settings = await AppSettingsRepository.get()
    return {
        "previews": await latest_previews(
            settings.blocked_keys or None, settings.blocked_names or None
        )
    }


async def channel_activity(channel_key: str, now: int | None = None) -> dict:
    """Messages per hour on one channel over the last week, oldest hour first.

    Hourly so the client can draw the last day as a trend line and fold the week
    into bars by its own local days. Deleted messages are left out.
    """
    from app.othex.msgdelete import and_visible

    current = int(now if now is not None else time.time()) // 3600
    first = current - ACTIVITY_HOURS + 1
    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT received_at / 3600 AS hour, COUNT(*) FROM messages "
            "WHERE type = 'CHAN' AND conversation_key = ? AND received_at >= ?"
            + and_visible()
            + " GROUP BY hour",
            (channel_key.upper(), first * 3600),
        ) as cur:
            rows = await cur.fetchall()
    counts = {int(r[0]): int(r[1]) for r in rows}
    return {
        "first_hour": first * 3600,
        "hourly": [counts.get(h, 0) for h in range(first, current + 1)],
    }


@router.get("/channel-activity/{channel_key}")
async def get_channel_activity(channel_key: str) -> dict:
    return await channel_activity(channel_key)
