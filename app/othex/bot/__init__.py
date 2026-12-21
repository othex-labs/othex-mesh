"""Othex bot: a built-in command bot with a command center (ships disabled).

Separate from upstream's Python-code bot fanout (app/fanout/bot.py), which is
left untouched. This bot listens by wrapping ``FanoutManager.broadcast_message``
on the singleton instance, so no upstream file needs editing.
"""

from __future__ import annotations

import functools
import logging

from fastapi import FastAPI

logger = logging.getLogger(__name__)

_hooked = False
_secondary_hooked = False


def hook_messages() -> None:
    """Subscribe the bot engine to every realtime message. Idempotent."""
    global _hooked
    if _hooked:
        return
    from app.fanout.manager import fanout_manager
    from app.othex.bot.engine import engine

    original = fanout_manager.broadcast_message

    async def broadcast_message_with_othex_bot(data: dict) -> None:
        engine.on_message(data)
        await original(data)

    broadcast_message_with_othex_bot.__othex_bot__ = True  # type: ignore[attr-defined]
    fanout_manager.broadcast_message = broadcast_message_with_othex_bot  # type: ignore[method-assign]
    _hooked = True


def hook_secondary_dms() -> None:
    """Mark DMs that only a secondary radio's own identity received. Idempotent.

    The bot answers only messages received by the primary radio's identity
    (see ``SECONDARY_RX`` in engine.py). A secondary's own DMs are ingested by
    ``SecondaryLink._store_dm`` (app/othex/radios.py); this wraps that method at
    runtime (radios.py itself is unchanged) so the ``message`` broadcast it
    triggers carries the receiving secondary's id into the bot hook.
    """
    global _secondary_hooked
    if _secondary_hooked:
        return
    from app.othex import radios
    from app.othex.bot.engine import SECONDARY_RX

    link_cls = getattr(radios, "SecondaryLink", None)
    original = getattr(link_cls, "_store_dm", None) if link_cls is not None else None
    if original is None:
        logger.warning(
            "Othex bot: SecondaryLink._store_dm not found; DMs to secondary radios "
            "cannot be told apart and may be answered from the primary"
        )
        return

    @functools.wraps(original)
    async def store_dm_marked(self, payload: dict):
        radio_id = getattr(self, "id", None)
        token = SECONDARY_RX.set(radio_id if radio_id is not None else -1)
        try:
            return await original(self, payload)
        finally:
            SECONDARY_RX.reset(token)

    store_dm_marked.__othex_bot__ = True  # type: ignore[attr-defined]
    link_cls._store_dm = store_dm_marked  # pyright: ignore[reportOptionalMemberAccess]
    _secondary_hooked = True


def install(app: FastAPI) -> None:
    from app.othex.bot.router import router

    hook_messages()
    hook_secondary_dms()
    app.include_router(router, prefix="/api")
