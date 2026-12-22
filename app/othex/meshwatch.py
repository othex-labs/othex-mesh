"""Othex 1.2.0: the watch list tells you when a favorite goes quiet and comes back.

Favorites are the watch list (``meshstats.watch_list``). About once a minute
this looks at each one: silent past its quiet time (``quiet_after`` on the
node's meta, else three times its usual gap and at least two hours, else a day)
marks it quiet (``quiet_since``); only a packet heard after that mark clears
it ("back"), so a raised quiet time, a usual gap that moves at midnight or a
clock set back never sends a "back" on its own. Each change is
broadcast to open pages as ``othex_node_watch`` (a toast) and pushed to the
devices that turned watch alerts on (``push_alerts.send_node_alert``).

A node only goes quiet while we were listening: some packet from anyone must
have been heard after its quiet time ran out, so a radio that is off or
unplugged does not turn every favorite quiet at once. Nothing here touches the
radio or goes on air.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.othex import meshstats, nodemeta, push_alerts

logger = logging.getLogger(__name__)

EVENT = "othex_node_watch"
CHECK_SECONDS = 60
START_DELAY_SECONDS = 90  # let the radio connect and the first packets come in


async def _last_heard_any() -> int | None:
    rows = await meshstats._fetchall("SELECT MAX(at) AS at FROM othex_obs")
    return int(rows[0]["at"]) if rows and rows[0]["at"] is not None else None


def _broadcast(event: dict) -> None:
    try:
        from app.websocket import broadcast_event

        broadcast_event(EVENT, event)
    except Exception:  # noqa: BLE001 - a missed toast is fine
        logger.debug("Othex: watch broadcast failed", exc_info=True)


async def check() -> list[dict]:
    """One pass over the watch list. Returns the changes (also broadcast and pushed)."""
    # The newest packet heard by anyone, read first: one written while the watch list
    # is read could be the favorite itself, so its last heard would miss it and it
    # would look quiet while it talks (then "back" on the next pass).
    if not any(m["favorite"] for m in await nodemeta.list_meta()):
        return []  # no favorites: nothing to read
    heard_any = await _last_heard_any()
    items = await meshstats.watch_list(fresh=True)
    if not items:
        return []
    now = meshstats._now()
    changes: list[dict] = []
    for item in items:
        key, last = item["public_key"], item["last_active"]
        listening = (
            heard_any is not None and last is not None and heard_any - last > item["quiet_after_s"]
        )
        if item["state"] == "quiet" and not item["quiet_since"] and listening:
            # marked from when it went quiet, not from now: a packet heard while
            # this pass ran is still after the mark and clears it next pass
            if await nodemeta.set_quiet_since(key, min(now, last + item["quiet_after_s"])):
                changes.append({**_event(item, "quiet", now), "quiet_for_s": 0})
        elif (
            item["quiet_since"]
            and last is not None
            and last > item["quiet_since"]  # heard after it went quiet, not a new threshold
            and await nodemeta.set_quiet_since(key, None)
        ):
            changes.append({**_event(item, "back", now), "quiet_for_s": now - item["quiet_since"]})
    if changes:
        meshstats.reset_cache()  # /watch shows the new marks right away
    for event in changes:
        _broadcast(event)
        try:
            await push_alerts.send_node_alert(event)
        except Exception:  # noqa: BLE001
            logger.debug("Othex: watch alert push failed", exc_info=True)
    return changes


def _event(item: dict, state: str, now: int) -> dict:
    return {
        "public_key": item["public_key"],
        "name": item["name"],
        "state": state,
        "at": now,
        "last_active": item["last_active"],
        "silent_for_s": item["silent_for_s"],
        "usual_gap_s": item["usual_gap_s"],
        "quiet_after_s": item["quiet_after_s"],
    }


async def _loop() -> None:
    await asyncio.sleep(START_DELAY_SECONDS)
    while True:
        try:
            await check()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Othex: watch check failed; trying again later")
        await asyncio.sleep(CHECK_SECONDS)


def install(app: FastAPI) -> None:
    """Run the watch in the app's lifespan."""
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan_with_watch(a):
        async with inner(a) as state:
            task = asyncio.create_task(_loop())
            try:
                yield state
            finally:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

    app.router.lifespan_context = lifespan_with_watch  # pyright: ignore[reportAttributeAccessIssue]
