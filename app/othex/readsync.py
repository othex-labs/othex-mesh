"""Othex: read state follows you across devices.

When a conversation is marked read here (or everything is), every open app
hears it over the websocket and clears that badge too.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

READ_EVENT = "othex_read_state"


def _broadcast(event: str, data: dict) -> None:
    from app.websocket import broadcast_event

    broadcast_event(event, data, realtime=False)


def read_state_changed(kind: str, key: str | None, last_read_at: int) -> None:
    """kind: 'channel' | 'contact' | 'all'. Never fails the request that called it.

    last_read_at is the very time the caller stored, so every device keeps the
    same read boundary as the server.
    """
    data = {"type": kind, "key": key, "last_read_at": int(last_read_at)}
    try:
        _broadcast(READ_EVENT, data)
    except Exception:  # no running loop (scripts) or a socket problem: the write stands
        logger.debug("read-state broadcast skipped", exc_info=True)
