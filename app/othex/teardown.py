"""Letting go of a radio connection without hanging, and without losing what it handed over.

The library's dispatcher handles one more event once it is told to stop, and then waits
for the rest of its events, which nobody handles any more. Two events at that moment (a
new message announced as the link drops) and the disconnect never returns, with the radio
lock held. So the events are handled first, and the whole disconnect has a time limit.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time

logger = logging.getLogger(__name__)

ANSWER = 2.0  # how long a message already asked for is given to come in
ASKED = 8.0  # an ask older than this gets no answer any more (as in ``queue_tap``)
SETTLE = 3.0  # how long the events already in are given
HANDLED = 30.0  # and storing them, while the database is busy
QUIET = 0.02  # no event for this long, twice in a row: everything was handed over
DISCONNECT = 15.0
CLOSE = 5.0


class Asks:
    """The messages one connection asked its radio for that did not come in yet.

    Whoever asked (the app, the library's fetcher, its very first read) may have been
    stopped since: the radio hands the message over all the same, and only once."""

    def __init__(self, dispatcher) -> None:
        from meshcore import EventType

        self.open = 0
        self.at = 0.0
        for kind in (
            EventType.CONTACT_MSG_RECV,
            EventType.CHANNEL_MSG_RECV,
            EventType.NO_MORE_MSGS,
        ):
            dispatcher.subscribe(kind, self._answered)  # a plain function: called in order

    def _answered(self, _event) -> None:
        self.open = max(0, self.open - 1)

    def _recent(self) -> bool:
        return time.monotonic() - self.at < ASKED

    def note(self) -> None:
        self.open = (self.open if self._recent() else 0) + 1
        self.at = time.monotonic()

    @property
    def due(self) -> bool:
        return self.open > 0 and self._recent()


def asks_of(dispatcher) -> Asks:
    asks = getattr(dispatcher, "othex_asks", None)
    if not isinstance(asks, Asks):
        asks = dispatcher.othex_asks = Asks(dispatcher)
    return asks


def note_asks() -> None:
    """Make the library note every message it asks a radio for."""
    from meshcore.commands.messaging import MessagingCommands
    from meshcore.events import EventDispatcher

    library = MessagingCommands.get_msg
    if getattr(library, "__othex_notes_asks__", False):
        return

    async def get_msg(self, timeout=None):
        if isinstance(self.dispatcher, EventDispatcher):
            asks_of(self.dispatcher).note()
        return await library(self, timeout)

    get_msg.__othex_notes_asks__ = True  # type: ignore[attr-defined]
    MessagingCommands.get_msg = get_msg


async def settle(mc) -> None:
    """Let the library hand over all that is already in: what the port or socket gave it
    is decoded a moment later, and only then becomes an event."""
    dispatcher = getattr(mc, "dispatcher", None)
    queue, task = getattr(dispatcher, "queue", None), getattr(dispatcher, "_task", None)
    if not isinstance(queue, asyncio.Queue) or not isinstance(task, asyncio.Task):
        return
    quiet = 0
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(SETTLE):
            while quiet < 2 and dispatcher.running and not task.done():
                quiet = quiet + 1 if queue.empty() else 0
                await asyncio.sleep(QUIET)


async def _last_answer(mc) -> None:
    """Ask for nothing more, and let the message come in that is off the radio already."""
    mc._auto_fetch_running = False  # the library's fetcher ends after this answer
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(ANSWER):
            while mc.is_connected is True and asks_of(mc.dispatcher).due:
                await asyncio.sleep(QUIET)


async def _handled(mc) -> None:
    """Give the handlers of what came in the time to store it."""
    tasks = getattr(getattr(mc, "dispatcher", None), "_background_tasks", None)
    if isinstance(tasks, set) and (busy := tasks - {asyncio.current_task()}):
        await asyncio.wait(busy, timeout=HANDLED)


async def close_link(mc) -> None:
    """Close the port or socket, and hand over every message that came in before that.

    The link goes first and the library's dispatcher later: a message that arrives while
    the dispatcher stops would be off the radio and nowhere else."""
    with contextlib.suppress(Exception):
        await _last_answer(mc)
    await settle(mc)
    with contextlib.suppress(Exception):
        link = mc.connection_manager
        link._is_connected = False  # no news of a lost link: this is on purpose
        async with asyncio.timeout(CLOSE):
            await link.connection.disconnect()
    await settle(mc)
    await _handled(mc)


async def disconnect(mc) -> None:
    """Disconnect the library; it is let go also when it does not finish in time."""
    try:
        await close_link(mc)
        async with asyncio.timeout(DISCONNECT):
            await mc.disconnect()
    except TimeoutError:
        logger.warning("The radio connection did not close in time; closing it anyway")
    finally:
        with contextlib.suppress(Exception):
            mc.stop()
        # cancelled half-way, or the library was just restoring the link
        with contextlib.suppress(Exception):
            mc.connection_manager._is_connected = False
            async with asyncio.timeout(CLOSE):
                await mc.connection_manager.connection.disconnect()
