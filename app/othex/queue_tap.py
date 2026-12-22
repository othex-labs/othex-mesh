"""Reading the messages a radio kept while nothing was connected, one at a time.

Reading a queued message takes it off the radio, so each one is stored before the
next is asked for. A radio may answer later than ``get_msg`` waits: the answer then
arrives with nobody waiting for it. The tap keeps every message the radio hands over
from the first read until the radio says its queue is empty, late ones included, and
``read`` stores them in the order they came. The library's own fetcher reads ahead of
storage, so it starts only once the tap is closed.

A queued channel message names its channel by slot only. ``slots`` is the slot map read
at connect ("" for a slot that could not be read: nothing is read until it is known), and
queued messages are placed by it: while the tap is open, no slot in it is cleared or
given to another channel. A slot a send loads meanwhile joins the map and ``filled``: it was
empty at connect, but an older message may name it all the same, by a channel nobody knows
any more. So a message for it is placed only when its raw packet told the channel.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import time
import weakref
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

logger = logging.getLogger(__name__)

REPLY_TIMEOUT = 2.0  # how long one get_msg waits
LATE_REPLY = 6.0  # how much longer a slow answer is given before asking again
SILENT_ASKS = 3  # unanswered asks in a row before the read is left for later
STORE_TRIES = 3
HELD_ROUNDS = 10  # rounds of STORE_TRIES for a message that fails for another reason than storage
ABSENT = "-"  # in ``slots``: the radio said it has no such slot; never used for a send
STORE_RETRY = 0.5
READ_GAP = 0.1
FINISH_DELAY = 5.0  # first pause before the rest of a queue is asked for again
FINISH_DELAY_MAX = 60.0
# after this long, what is left when a radio is let go for good is no longer tried three
# times before it goes aside (see ``store_rest``)
REST = 10.0

Store = Callable[[Any], Awaitable[bool]]
_taps: weakref.WeakSet[QueueTap] = weakref.WeakSet()  # the open ones


def hold_link(mc) -> None:
    """From here to ``release_link`` a link that drops stays down.

    The app opens its links without the library's own reconnect. Where a link has it, it
    comes back by itself on the same instance, and nobody would notice that the radio was
    away: another app may have given a slot to another channel meanwhile. So it is off
    while slots are read or a queue is placed by them; the app connects anew instead, and
    asks for every slot again."""
    link: Any = getattr(mc, "connection_manager", None)
    if not isinstance(getattr(link, "auto_reconnect", None), bool):
        return
    holds = getattr(link, "othex_holds", 0)
    if not holds:
        link.othex_auto_reconnect, link.auto_reconnect = link.auto_reconnect, False
    link.othex_holds = holds + 1


def reads_by_itself(mc) -> bool:
    """The library's own fetcher is on: it takes messages off the radio as they come in."""
    from meshcore.events import Subscription

    return isinstance(getattr(mc, "_auto_fetch_subscription", None), Subscription)


def release_link(mc) -> None:
    link = getattr(mc, "connection_manager", None)
    holds = getattr(link, "othex_holds", 0)
    if link is None or not isinstance(holds, int) or holds < 1:
        return
    link.othex_holds = holds - 1
    if holds == 1:
        link.auto_reconnect = link.othex_auto_reconnect


@contextlib.contextmanager
def link_held(mc) -> Iterator[None]:
    hold_link(mc)
    try:
        yield
    finally:
        release_link(mc)


class QueueTap:
    def __init__(self, mc, slots: dict[int, str] | None = None) -> None:
        from meshcore import EventType

        self.mc = mc
        self.slots: dict[int, str] = dict(slots or {})
        self.memory: dict[int, str] = {}  # what slots held before they were cleared
        self.recalled = False  # ``memory`` was loaded
        self.in_doubt = False  # an empty slot may have held another channel than in ``memory``
        self.recalled_slots: set[int] = set()  # empty now: ``slots`` has what they held
        self.after_clear = False  # opened to read what came in while slots were cleared
        self.read_before = False  # the queue was read out once since the connect
        self.filled: set[int] = set()  # see ``channel_slots.filled``
        self.events: deque = deque()  # handed over by the radio, not stored yet
        self.empty = False  # the radio said its queue is empty
        self.unread = False  # a read ended before that
        self.stuck = False  # the first message in ``events`` could not be stored yet
        self.told: set[str] = set()  # alerts that went out
        self._rounds = 0  # failed rounds for the message it is stuck on
        self._logged = False  # why it is stuck was logged
        self.task: asyncio.Task | None = None
        self._waiting = 0  # asks the radio has not answered
        self._arrived = asyncio.Event()
        # plain functions: the library calls them in order, as each answer comes in
        self._subs = [
            mc.subscribe(EventType.CONTACT_MSG_RECV, self._on_message),
            mc.subscribe(EventType.CHANNEL_MSG_RECV, self._on_message),
            mc.subscribe(EventType.NO_MORE_MSGS, self._on_empty),
        ]
        hold_link(mc)
        _taps.add(self)

    def _on_message(self, event) -> None:
        self.events.append(event)
        self._waiting = max(0, self._waiting - 1)
        self._arrived.set()

    def _on_empty(self, _event) -> None:
        self.empty = True
        self._waiting = max(0, self._waiting - 1)
        self._arrived.set()

    def remember(self, memory: dict[int, str]) -> None:
        """What slots held before they were cleared with this queue unread. The radio is
        asked for each: it may hold another channel by now."""
        self.memory = {**self.memory, **memory}
        self.slots = {**dict.fromkeys(self.memory, ""), **self.slots}
        self.recalled = True

    def note_slot(self, idx: int, state: str, key: str | None) -> None:
        """What the radio said about one slot. An empty one still belongs to the channel
        it held before it was cleared: a queued message may name it. One it denied may
        hold any channel, so that says nothing about it."""
        self.recalled_slots.discard(idx)
        if key:
            self.slots[idx] = key.upper()
        elif state == "absent":
            self.slots[idx] = ABSENT
        elif idx in self.memory:
            self.slots[idx] = self.memory[idx]
            self.recalled_slots.add(idx)
        else:
            self.slots.pop(idx, None)

    def other_channel(self, idx: int, key: str) -> str | None:
        """The channel this slot held before it was cleared, when it holds another by now
        (FREE when nothing tells which it was): a queued message may be from either."""
        from app.othex.channel_slots import FREE

        if idx in self.filled:
            return FREE
        before = self.memory.get(idx)
        return before if before and before.upper() != key.upper() else None

    def close(self) -> None:
        if self._subs:
            release_link(self.mc)
        for sub in self._subs:
            with contextlib.suppress(Exception):
                sub.unsubscribe()
        self._subs = []
        _taps.discard(self)
        if queue_tap(self.mc) is self:
            self.mc.othex_queue_tap = None

    async def wait(self, seconds: float) -> bool:
        """True as soon as an answer is in, False after ``seconds`` without one."""
        if not self.events and not self.empty:
            self._arrived.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._arrived.wait(), seconds)
        return bool(self.events) or self.empty

    async def _ask(self) -> None:
        """Ask for the next message; the answer, if one comes, lands in the tap."""
        from meshcore import EventType

        self.empty = False
        self._waiting += 1
        try:
            result = await self.mc.commands.get_msg(timeout=REPLY_TIMEOUT)
        except TimeoutError:
            return
        if result is None:
            return
        if result.type == EventType.NO_MORE_MSGS:
            if not self.empty:
                self._on_empty(result)
        elif result.type in (EventType.CONTACT_MSG_RECV, EventType.CHANNEL_MSG_RECV) and not any(
            e.payload == result.payload for e in self.events
        ):
            # the tap hears it first; this covers a link that does not publish answers
            self._on_message(result)

    def _hold(self, exc: Exception | None) -> bool:
        """Keep a message that could not be stored, or give up on it?"""
        if exc is None:
            return False
        if isinstance(exc, (OSError, sqlite3.Error)):
            return True  # a full disk or a locked database passes, a silent radio answers
        self._rounds += 1  # this may be the message itself
        return self._rounds < HELD_ROUNDS

    async def _keep_unplaced(self, event, soon: float | None) -> bool:
        """Given up on, because the radio keeps denying the slot the message names. False
        when the disk or the database refused it: it is off the radio, so try again."""
        from app.othex import channel_slots

        for attempt in range(1, STORE_TRIES + 1):
            try:
                await channel_slots.keep_unplaced(self.mc, event, channel_slots.UNKNOWN)
                return True
            except (OSError, sqlite3.Error):
                logger.warning("Could not keep a queued message aside", exc_info=True)
                if attempt == STORE_TRIES or (soon and time.monotonic() >= soon):
                    break
                await asyncio.sleep(STORE_RETRY)
            except Exception:
                logger.warning("A queued message cannot be kept aside", exc_info=True)
                return True
        return False

    async def store_received(
        self, store: Store, *, hold: bool = False, soon: float | None = None
    ) -> tuple[int, int]:
        """Store what the radio handed over: (stored, not stored).

        A message leaves the tap only once it is stored or given up on, so a cancelled
        read loses nothing. With ``hold`` a message whose storing failed stays first in
        line, and ``stuck`` is set. After ``soon`` (monotonic) each is tried only once."""
        kept = failed = 0
        self.stuck = False
        while self.events:
            event, stored, error = self.events[0], False, None
            for attempt in range(1, STORE_TRIES + 1):
                try:
                    stored = await store(event)
                    error = None
                    break
                except Exception as exc:
                    error = exc
                    logger.log(
                        logging.DEBUG if self._logged else logging.WARNING,
                        "Failed to store a queued message",
                        exc_info=True,
                    )
                    if attempt == STORE_TRIES or (soon and time.monotonic() >= soon):
                        break
                    await asyncio.sleep(STORE_RETRY)
            if hold and self._hold(error):
                self.stuck = self._logged = True
                return kept, failed
            aside = not isinstance(error, LookupError) or await self._keep_unplaced(event, soon)
            if hold and not aside:
                self.stuck = self._logged = True
                return kept, failed
            self._rounds, self._logged = 0, False
            if self.events and self.events[0] is event:
                self.events.popleft()
            if stored:
                kept += 1
            else:
                failed += 1
        return kept, failed

    async def read(
        self,
        store: Store,
        stop_after_failure: Callable[[], bool],
        *,
        limit: int | None = None,
        hold: bool = False,
        closing: Callable[[], bool] = lambda: False,
    ) -> int:
        """Read the queue until the radio says it is empty; returns how many were stored.

        ``stop_after_failure`` is called when a message could not be stored; True
        leaves the rest on the radio. With ``hold`` a message whose storing failed is
        kept instead, and nothing more is read until it is stored. Once ``closing`` (the
        app stops) no message is asked for. ``unread`` tells whether the queue still has
        to be finished; otherwise the tap is closed.
        """
        self.unread = True
        count = silent = 0
        while True:
            stored, failed = await self.store_received(store, hold=hold)
            count += stored
            if self.stuck:
                return count
            if failed and stop_after_failure():
                # an answer still on its way is off the radio already: store it too
                while self._waiting and await self.wait(LATE_REPLY) and self.events:
                    count += (await self.store_received(store))[0]
                break
            if self.empty:
                if self._waiting:
                    # an earlier ask is still unanswered: its message may yet come in
                    self._waiting, self.empty = 0, False
                    if await self.wait(LATE_REPLY) and self.events:
                        continue
                    self.empty = True
                break
            if limit is not None and count >= limit:
                return count
            if stored or failed:
                silent = 0
                await asyncio.sleep(READ_GAP)
                if self.events:
                    continue
            if closing():
                return count
            await self._ask()
            if not self.events and not self.empty and not await self.wait(LATE_REPLY):
                silent += 1
                # in the background: do not hold the radio long
                if silent >= (1 if self.task is not None else SILENT_ASKS):
                    return count
        self.unread = False
        self.close()
        return count


def queue_tap(mc) -> QueueTap | None:
    """The open tap on this radio's queue, or None once the queue was read out."""
    tap = getattr(mc, "othex_queue_tap", None)
    return tap if isinstance(tap, QueueTap) else None


def open_tap(mc, slots: dict[int, str] | None = None) -> QueueTap:
    """Open a tap; one already open is kept, and so are the slots it knows."""
    from app.othex import channel_slots

    tap = queue_tap(mc)
    if tap is None:
        channel_slots.note_connection(mc)
        tap = mc.othex_queue_tap = QueueTap(mc, slots)
    else:
        tap.slots = {**(slots or {}), **tap.slots}
    return tap


def open_taps() -> list[QueueTap]:
    """Every tap not closed yet, also of radios that left with messages to store."""
    return list(_taps)


async def store_rest(tap: QueueTap, store: Store, aside: Store) -> None:
    """Store what the radio handed over, now: nothing comes after this.

    The app stops, or lets go of the radio. A message that cannot be stored goes to
    ``aside`` instead of waiting for its slot to be read by a later connection. A slow
    or locked database only takes longer: each is tried several times more."""
    task = tap.task
    if task is not None and not task.done():
        task.cancel()
        await asyncio.wait({task}, timeout=REST)

    async def put_aside() -> None:
        event, error = tap.events[0], None
        for attempt in range(STORE_TRIES):
            if attempt:
                await asyncio.sleep(STORE_RETRY)
            try:
                if await aside(event) or await store(event):
                    break
            except Exception as exc:
                error = exc
        else:
            logger.error("A message taken off the radio could not be stored", exc_info=error)
        if tap.events and tap.events[0] is event:
            tap.events.popleft()

    soon = time.monotonic() + REST
    while tap.events:
        tap._rounds = 0  # tried for the last time: aside, not given up
        await tap.store_received(store, hold=True, soon=soon)
        if tap.stuck:
            await put_aside()
    tap.close()  # not when cancelled: whoever goes on finds the rest in it


async def finish_later(
    tap: QueueTap,
    *,
    current: Callable[[], bool],
    connected: Callable[[], bool],
    read_again: Callable[[], Awaitable[None]],
    finished: Callable[[], Awaitable[None]],
    store: Store,
) -> None:
    """Finish a queue whose first read was cut short: again as soon as a late answer
    comes in, else after a pause. ``finished`` runs once the tap is closed.

    Goes on until the app lets go of the connection (``current``); while the link is
    only down (``connected``), nothing is asked."""
    delay = FINISH_DELAY
    try:
        while current() and queue_tap(tap.mc) is tap:
            if tap.stuck:
                await asyncio.sleep(delay)
                delay = min(delay * 2, FINISH_DELAY_MAX)
            elif await tap.wait(delay):
                delay = FINISH_DELAY
            else:
                delay = min(delay * 2, FINISH_DELAY_MAX)
            while current() and queue_tap(tap.mc) is tap and not connected():
                await asyncio.sleep(1)
                delay = FINISH_DELAY
            if not current() or queue_tap(tap.mc) is not tap:
                break
            try:
                await read_again()
            except Exception:
                logger.warning("Could not read the rest of the radio's queue", exc_info=True)
                await asyncio.sleep(1)
        while current() and queue_tap(tap.mc) is None:
            if not connected():
                await asyncio.sleep(1)
                continue
            try:
                await finished()
                break
            except Exception:
                logger.warning("Could not start reading new messages", exc_info=True)
                await asyncio.sleep(FINISH_DELAY)
    finally:
        if not current():
            # the radio is gone, but these were already taken off it: keep them until
            # they are stored (or given up on, see ``_hold``). The tap stays open until
            # then: ``store`` tells by it that these came from this radio, not the next.
            # A cancelled task (the app shuts down) gets one more go, and no waiting.
            task = asyncio.current_task()
            stopping = task is not None and task.cancelling() > 0
            try:
                await tap.store_received(store, hold=True)
                while tap.stuck and not stopping:
                    try:
                        await asyncio.sleep(delay)
                    except asyncio.CancelledError:
                        await tap.store_received(store, hold=True)
                        raise
                    delay = min(delay * 2, FINISH_DELAY_MAX)
                    await tap.store_received(store, hold=True)
            finally:
                if not tap.events:  # else whoever stopped this puts the rest aside
                    tap.close()
