"""Handlers that wait until the app knows which radio is connected.

A radio may send its first packet while the app still notes who it is (the radio before
may have been another one). The library drops an event nobody is subscribed to, so the
handlers are subscribed at once and hold what arrives until ``known`` is set. They go on
in the order the events came in.

The first packet can come even earlier, right behind the radio's answer to "who are
you", when the app's handlers are not subscribed at all yet. ``ListeningMeshCore`` keeps
those until ``hand_over`` gives them to the handlers.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

from meshcore import EventType, MeshCore

from app.othex import teardown

logger = logging.getLogger(__name__)

# What a radio sends by itself, and what the app has handlers for
_HEARD = (
    EventType.RX_LOG_DATA,
    EventType.PATH_UPDATE,
    EventType.NEW_CONTACT,
    EventType.ACK,
    EventType.ADVERTISEMENT,
    EventType.CONTACT_DELETED,
)
_MOST_KEPT = 500

Handler = Callable[[Any], Awaitable[None]]


def held_until(known: asyncio.Event, handler: Handler) -> Handler:
    async def held(event: Any) -> None:
        await known.wait()
        await handler(event)

    return held


class ListeningMeshCore(MeshCore):
    """The library's radio, which also keeps what comes in before ``hand_over``."""

    _early: deque | None = None
    _early_subs: tuple = ()

    async def connect(self):
        if self._early is None:
            self._early = deque(maxlen=_MOST_KEPT)
            self._early_subs = tuple(self.subscribe(kind, self._keep) for kind in _HEARD)
        answered = None
        try:
            answered = await super().connect()
        finally:
            if answered is None:
                # No answer, an error, or given up on halfway: the library leaves the port or
                # socket open then, and nobody else knows this link to close it.
                await teardown.disconnect(self)
        return answered

    def _keep(self, event: Any) -> None:
        # with who was subscribed by then: those got it from the library
        if self._early is not None:
            self._early.append((event, tuple(self.dispatcher.subscriptions)))


def hand_over(mc: Any) -> None:
    """Give the handlers subscribed by now what came in before they were, in order. Call it
    once they are all subscribed; from here on the library alone delivers."""
    if not isinstance(mc, ListeningMeshCore) or mc._early is None:
        return
    early, mc._early = mc._early, None
    for sub in mc._early_subs:
        sub.unsubscribe()
    mc._early_subs = ()
    dispatcher = mc.dispatcher
    for event, had_it in early:
        for sub in list(dispatcher.subscriptions):
            if sub in had_it or sub.event_type not in (None, event.type):
                continue
            filters = sub.attribute_filters or {}
            if any(event.attributes.get(k) != v for k, v in filters.items()):
                continue
            if inspect.iscoroutinefunction(sub.callback):
                dispatcher._spawn_background(
                    dispatcher._execute_callback(sub.callback, event.clone())
                )
                continue
            try:
                sub.callback(event.clone())
            except Exception:
                logger.exception("An early %s event was not handled", event.type)
