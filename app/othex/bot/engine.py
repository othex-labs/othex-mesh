"""The Othex bot engine: decide, answer, and (only when allowed) send.

Flow for each incoming message (from the fanout ``broadcast_message`` hook):
  parse command -> ignore room-server posts and DMs only a secondary radio
  received -> gates (bots allowed, master switch, read-only, command on,
  conversation on) -> ban list -> access rules -> stale check -> quiet hours ->
  rate limits / cooldown queue -> LLM daily caps -> build reply -> split ->
  send worker (transmit spacing + tx delay).

Decide and reserve happen under one lock: rate slots and the daily LLM quota
are taken before anything slow is awaited, and given back if nothing reaches
the radio (or the LLM fails without using tokens).

Right before every transmission (each part, a send that waited for the radio
lock, the radio's send command itself after the core app's awaited prep work,
the core app's DM retries and channel echo-watchdog resend) the full authorization
is checked again with the current settings (:meth:`gate_now`), without taking
a new rate slot. Turning the master switch off cancels queued replies and
pending DM retries. The global, per-user and per-channel reply gaps are also
enforced again when a reply actually starts to transmit, so a slow reply and a
fast one cannot go out back to back.

Channel messages sent under the bot's own radio name, and texts shaped like a
bot reply, are never answered (two bots must not answer each other forever).

The test console runs the same decision as a dry run: it never reserves rate
slots, never queues and never reaches the send worker. It does count toward
(and obey) the global LLM daily cap when it calls the LLM. The draft
simulation is the same dry run with unsaved settings from the page.

Commands come from the registry (registry.py / builtin.py). Admin commands
(!status, !stats, !off, !on, !mute) answer DMs from exact admin keys only; a
pause or mute set by them holds every other command, and !on only lifts that
pause (the master switch is never turned on by a message).
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import time
import weakref
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any

from app.othex import onair
from app.othex.bot import policy, registry, store
from app.othex.bot.builtin import fit
from app.othex.bot.commands import (
    HELP_TOPICS,
    MESSAGE_BREAK,
    PART_MARK_BYTES,
    Command,
    fit_fixed,
    is_marked_reply,
    looks_like_bot_reply,
    marked_parts,
    mention_for,
    parse_command,
    reply_labels,
)
from app.othex.bot.config import BotSettings, key_file_path, llm_base_url
from app.othex.bot.instant import about_answer, local_answer
from app.othex.bot.keywords import keyword_ask
from app.othex.bot.llm import (
    SWITCHED_OFF,
    LlmClient,
    LlmResult,
    clean_answer,
    system_prompt,
)
from app.othex.bot.lookup import TOOLS, Lookups, clean_text, is_clock_question, is_follow_up
from app.othex.bot.meshinfo import MeshInfo
from app.othex.bot.policy import Context
from app.othex.bot.split import MAX_PAYLOAD_BYTES, blen, cap_answer, prefix_bytes
from app.othex.bot.weather import WeatherClient
from app.services.flood_scope import FORCE_UNSCOPED_FRAME

logger = logging.getLogger(__name__)

LOG_SIZE = 500
# When the LLM fails. Never "ask: ...": that parses as the ask command (see
# commands._ASK_COLON). Like every reply it goes out behind the "bot: " mark;
# the first choice that fits in one radio message is used.
ASK_BUSY = "busy, ask again in a minute"
ASK_BUSY_SHORT = ("busy, try again soon",)
ASK_BUDGET_SECONDS = 40.0
# One-turn follow-up memory for "ask": the sender's previous question and
# answer, kept in memory only, for this long.
FOLLOWUP_SECONDS = 600
FOLLOWUP_MAX = 500

# Multi-radio: the bot answers only messages received by the PRIMARY radio's
# identity, and always sends through the primary. A DM that only a secondary
# radio's own key received (its firmware decrypted it, see
# ``SecondaryLink._store_dm`` in app/othex/radios.py) is ignored: answering it
# from the primary would reply from a different identity. ``hook_secondary_dms``
# in ``app.othex.bot`` sets this variable while a secondary ingests such a DM;
# ``broadcast_event`` copies the context into the fanout task, so
# :meth:`BotEngine.on_message` sees it. Channel messages are not addressed to a
# radio identity, so they are answered (through the primary) whichever radio
# heard them.
SECONDARY_RX: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "othex_bot_secondary_rx", default=None
)

# The user's own command, sent from another of their radios: how long the bot
# waits, so that radio is done sending before the bot's radio answers.
OWN_SEND_WAIT = 3.0


class SendBlocked(Exception):
    """Authorization failed right before a transmission."""

    def __init__(self, decision: str, reason: str) -> None:
        super().__init__(reason)
        self.decision = decision
        self.reason = reason


class NotSent(Exception):
    """The send failed before the radio got any command to transmit."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class GatedRadio:
    """Stand-in for the core app's radio manager, used for bot sends only.

    The core app's send services take the radio manager as a parameter and pass it
    on to their own DM retry task and channel echo-watchdog resend. Every radio
    operation through this wrapper re-runs the bot's authorization once the
    radio lock is held, right before anything is transmitted, so a send that
    waited for the lock, a DM retry or an echo resend stops as soon as the bot
    is switched off, the sender is banned, the command is turned off, and so on.

    A refusal is final for this send. The engine asks for it (:meth:`recheck`) with every
    saved setting too, so a copy still waiting does not go out when the bot is off only for
    a moment.

    ``tried`` says whether the radio got a command to transmit: from then on nobody can
    tell whether something went out, also when the send fails.
    """

    def __init__(self, inner: Any, check: Callable[[], tuple[str, str] | None]) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_ask", check)
        object.__setattr__(self, "_refused", None)
        object.__setattr__(self, "tried", False)

    def _transmits(self) -> None:
        object.__setattr__(self, "tried", True)

    def recheck(self) -> tuple[str, str] | None:
        if self._refused is None:
            object.__setattr__(self, "_refused", self._ask())
        return self._refused

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._inner, name, value)

    @asynccontextmanager
    async def radio_operation(self, name: str, *args: Any, **kwargs: Any):
        async with self._inner.radio_operation(name, *args, **kwargs) as mc:
            blocked = self.recheck()
            if blocked:
                raise SendBlocked(*blocked)
            yield _GatedMeshCore(mc, self.recheck, self._transmits)


class _GatedMeshCore:
    """The radio handle inside a bot radio operation.

    The core app awaits contact loading, timestamp allocation, channel setup and
    database writes between taking the radio and sending, so every command
    that sends or changes something on the radio checks the gate once more right
    before it runs. A refusal raises :class:`SendBlocked` before anything is
    transmitted; the core app's own error path then drops the stored outgoing row
    and releases the timestamp, so the archive stays consistent.
    """

    def __init__(
        self,
        inner: Any,
        check: Callable[[], tuple[str, str] | None],
        transmits: Callable[[], None] = lambda: None,
    ) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_check", check)
        object.__setattr__(self, "_transmits", transmits)

    def __getattr__(self, name: str) -> Any:
        if name == "commands":
            return _GatedCommands(self._inner.commands, self._check, self._inner, self._transmits)
        return getattr(self._inner, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._inner, name, value)


# Commands that change something on the radio, or send
_WRITES = ("send", "set_", "add_", "change_", "update_", "reset_", "remove_")


def _only_talks_to_the_radio(name: str, args: tuple[Any, ...]) -> bool:
    """A ``send*`` command after which nothing went on air: it asks the radio about itself,
    or is the raw command that sets its region. Any other one may have transmitted."""
    if name == "send":
        return bool(args) and args[0] == FORCE_UNSCOPED_FRAME
    return name in ("send_appstart", "send_device_query") or not name.startswith("send")


class _GatedCommands:
    def __init__(
        self,
        inner: Any,
        check: Callable[[], tuple[str, str] | None],
        mc: Any = None,
        transmits: Callable[[], None] = lambda: None,
    ) -> None:
        object.__setattr__(self, "_mc", mc)
        object.__setattr__(self, "_transmits", transmits)
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_check", check)

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if not name.startswith(_WRITES) or not callable(attr):
            return attr
        check, mc, transmits = self._check, self._mc, self._transmits

        async def gated(*args: Any, **kwargs: Any) -> Any:
            # The core app puts the radio's own region and path size back after a send.
            # That has to work also when the bot was blocked meanwhile.
            quiet = _only_talks_to_the_radio(name, args)
            blocked = None if quiet and onair.is_putting_back(mc) else check()
            if blocked:
                raise SendBlocked(*blocked)
            if not quiet:
                transmits()
            result: Any = attr(*args, **kwargs)
            return await result

        return gated


def _read_only() -> bool:
    from app.othex import readonly

    return readonly.enabled()


def _bots_disabled_source() -> str | None:
    from app.fanout.manager import fanout_manager

    return fanout_manager.get_bots_disabled_source()


def _protected_block(ctx: Context) -> str | None:
    """Protected radio mode: a channel reply only goes to a channel already in a
    radio slot (the core app's send would refuse it anyway). None = allowed/unknown."""
    if ctx.is_dm or not ctx.channel_key:
        return None
    try:
        from app.othex import chanradio, readonly
        from app.services.radio_runtime import radio_runtime

        if not readonly.protect_enabled():
            return None
        slots = chanradio._main_slot_map()
        if not slots and radio_runtime.manager.channel_slots_read is not True:
            return None  # slots not read yet; the send guard still refuses
    except Exception:  # noqa: BLE001
        return None
    if ctx.channel_key.upper() in slots:
        return None
    return "channel is not on the radio (protected radio: use Put on radio)"


async def _channels_unread(ctx: Context) -> str | None:
    """On a protected radio whose channels were never read, read them now, so that
    :func:`_protected_block` knows. Why they cannot be read, or None."""
    from app.othex import chanradio, readonly
    from app.services.radio_runtime import radio_runtime

    def known() -> bool:
        return bool(chanradio._main_slot_map()) or radio_runtime.manager.channel_slots_read

    if ctx.is_dm or not ctx.channel_key or not readonly.protect_enabled() or known():
        return None
    try:
        async with radio_runtime.radio_operation("bot_read_channels") as mc:
            if not known():
                await readonly.read_channel_slots(mc, radio_runtime.manager)
    except Exception as exc:  # noqa: BLE001
        logger.info("Othex bot could not read the radio's channels: %s", type(exc).__name__)
    return None if known() else "the channels on the protected radio could not be read"


def _radio_name() -> str | None:
    try:
        from app.services.radio_runtime import radio_runtime

        mc = radio_runtime.meshcore
        info = getattr(mc, "self_info", None) if mc is not None else None
        name = info.get("name") if isinstance(info, dict) else None
        return name or None
    except Exception:  # noqa: BLE001
        return None


def _radio_trouble() -> str | None:
    """Why the radio cannot send right now, or None when it can."""
    from fastapi import HTTPException

    from app.services.radio_runtime import radio_runtime

    try:
        radio_runtime.require_connected()
    except HTTPException as exc:
        return str(exc.detail)
    return None


# Commands that may ask a site or the AI service. They are only worked on while the radio
# can send, so that nobody outside is asked (and paid) for an answer that cannot go out.
ASKS_OUTSIDE = frozenset({"ask", "weather"})
RADIO_WAIT_SECONDS = 30  # how long such a command waits for a radio that is (re)starting


RADIO_NAME_BLOCK = 'radio name has ": " or brackets: channel replies are off until it is renamed'


def name_round_trips(name: str | None) -> bool:
    """Does "<name>: <text>" decode back to this name on other radios? A name
    holding ": " or brackets does not (the channel decoder splits at the first
    ": " and gives up on brackets), so the other side would see our reply mark
    behind part of our name, and our own echo would not match our name."""
    if not name:
        return True  # unknown yet: the send path adds no name of ours
    from app.radio_sync import _split_channel_sender_and_text

    return _split_channel_sender_and_text(f"{name}: x") == (name, "x")


def _radio_location() -> tuple[float, float] | None:
    """The bot radio's advertised position, for rounded distances only (it is
    never put in a reply or a prompt)."""
    try:
        from app.services.radio_runtime import radio_runtime

        mc = radio_runtime.meshcore
        info = getattr(mc, "self_info", None) if mc is not None else None
        if not isinstance(info, dict):
            return None
        lat, lon = info.get("adv_lat"), info.get("adv_lon")
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            return None
        if (lat, lon) == (0, 0):
            return None
        return float(lat), float(lon)
    except Exception:  # noqa: BLE001
        return None


def _radio_hardware() -> str:
    """The bot radio's model and firmware ("Heltec V4, firmware v1.11.0"), or ""."""
    try:
        from app.services.radio_runtime import radio_runtime

        model = (getattr(radio_runtime, "device_model", None) or "").strip()
        firmware = (getattr(radio_runtime, "firmware_version", None) or "").strip()
        build = (getattr(radio_runtime, "firmware_build", None) or "").strip()
    except Exception:  # noqa: BLE001
        return ""
    firmware = firmware or build
    parts = [model[:40]] if model else []
    if firmware:
        parts.append(f"firmware {firmware[:24]}")
    return ", ".join(parts)


@dataclass
class Outcome:
    decision: str
    reason: str = ""
    command: str | None = None
    reply: str = ""
    parts: list[str] = field(default_factory=list)
    prefix_bytes: int = 0
    llm: dict | None = None
    wait: float = 0.0
    rule: str = ""  # the gate (or allowing rule) that decided
    limit: str = ""  # the reply gaps applied
    note: str = ""


@dataclass
class _Reservation:
    """What process() took under the decide lock, so it can be given back."""

    at: float
    llm_day: str | None = None  # set while an LLM call is reserved but not settled
    llm_pending: asyncio.Future | None = None  # reservation write still running
    queued: bool = False  # holds a cooldown-queue place
    attempted: bool = False  # a part reached the radio's send command
    outside: bool = False  # a site or the AI service may have been asked for it
    # There is an answer (the LLM's, or a lookup result in its place): the call
    # stays counted only if that answer is actually sent (see _send_parts).
    answered: bool = False
    # The question and the answer, remembered for a follow-up once it went out.
    asked: tuple[str, str] | None = None
    # A game's change, saved right before the first part goes out (see
    # registry.Staged); the games lock is held until _settle.
    staged: registry.Staged | None = None


def _refused_send(task: asyncio.Task) -> bool:
    """Whether a finished send was refused before the radio sent anything."""
    return not task.cancelled() and isinstance(task.exception(), (SendBlocked, NotSent))


class BotEngine:
    def __init__(self) -> None:
        self.settings: BotSettings | None = None
        self.rate = policy.RateState()
        self.weather = WeatherClient()
        self.llm = LlmClient()
        self.lookups = Lookups()
        # The whole ask (lookups, tool rounds, answer) ends within this.
        self.ask_budget = ASK_BUDGET_SECONDS
        self.radio_location: Callable[[], tuple[float, float] | None] = _radio_location
        self.send: Callable[[Context, str], Awaitable[None]] = self._core_send
        self.read_only: Callable[[], bool] = _read_only
        self.bots_disabled: Callable[[], str | None] = _bots_disabled_source
        self.radio_name: Callable[[], str | None] = _radio_name
        self.radio_trouble: Callable[[], str | None] = _radio_trouble
        self.radio_hardware: Callable[[], str] = _radio_hardware
        self.protected_block: Callable[[Context], str | None] = _protected_block
        self.channels_unread: Callable[[Context], Awaitable[str | None]] = _channels_unread
        self.own_radios: Callable[[], Awaitable[list[dict]]] = _own_radios
        self.still_own: Callable[[int, str | None], bool] = _still_own
        self.heard_paths: Callable[[int], Awaitable[list[dict]]] = _heard_paths
        self._own_taken: dict[tuple[str, str, int | None], None] = {}
        self.mesh = MeshInfo()
        self.persist_log = True
        self._followups: dict[str, tuple[float, str, str]] = {}
        self._seen: set[str] = set()
        self._greeting: set[str] = set()  # senders whose welcome is under way
        self._log_writes: set[asyncio.Task] = set()
        self._log_id_floor_loaded = False
        self.clock: Callable[[], float] = time.monotonic
        self.wall: Callable[[], float] = time.time
        self.sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep
        self.log: deque[dict] = deque(maxlen=LOG_SIZE)
        self._next_id = 1
        self._tasks: set[asyncio.Task] = set()
        self._retry_tasks: set[asyncio.Task] = set()
        self._sending: weakref.WeakSet[GatedRadio] = weakref.WeakSet()  # may still send copies
        self._waiting: dict[int, Context] = {}  # admitted, their reply not out yet
        # The settings when a message came in and every save since, until it is in ``_waiting``
        self._saved_since: dict[object, list[BotSettings]] = {}
        self._send_tasks: set[asyncio.Task] = set()
        self._bg_tasks: set[asyncio.Future] = set()
        self._send_lock = asyncio.Lock()
        self._decide_lock = asyncio.Lock()
        self._last_tx: float | None = None
        # When replies actually started to transmit (monotonic), for the reply
        # gaps at send time: global, per user, per channel.
        self._reply_tx_global: float | None = None
        self._reply_tx_user: dict[str, float] = {}
        self._reply_tx_channel: dict[str, float] = {}
        self._settings_lock = asyncio.Lock()
        # One game change at a time (games.py): held from reading the player
        # until the reply is sent (the change is saved right before it goes
        # out), so two quick messages cannot both spend the same coins.
        self.games_lock = asyncio.Lock()

    # ---- settings -------------------------------------------------------
    async def get_settings(self) -> BotSettings:
        if self.settings is None:
            async with self._settings_lock:
                if self.settings is None:
                    self.settings = await store.load_settings()
        return self.settings

    async def set_settings(self, settings: BotSettings) -> None:
        await self.update_settings(lambda _current: settings)

    async def update_settings(
        self, change: Callable[[BotSettings], BotSettings | Awaitable[BotSettings]]
    ) -> BotSettings:
        """Read, change, save and publish the settings as ONE step.

        ``change`` gets the current settings and returns the new ones (it may be
        async, e.g. to store a new private channel). Concurrent updates run one
        after another, so a save that started earlier can never put back
        ``enabled=true`` after the bot was switched off.
        """
        async with self._settings_lock:
            current = self.settings
            if current is None:
                current = await store.load_settings()
            new = change(current)
            if inspect.isawaitable(new):
                new = await new
            new = _keep_old_labels(current, new)
            await store.save_settings(new)
            self.settings = new
            # Off now is off for good for what still waits, also when it is on again right after
            for saved in self._saved_since.values():
                if not saved:  # it came in before the settings were loaded
                    saved.append(current)
                saved.append(new)
            for ctx in list(self._waiting.values()):
                ctx.refused = self.gate_now(ctx)
            for sending in list(self._sending):
                sending.recheck()
        if not new.enabled:
            self.cancel_outstanding()
        return new

    def cancel_outstanding(self) -> int:
        """Cancel queued or in-progress replies and pending bot DM retries.

        A part that already holds the radio is not cut off mid-command (its
        send runs shielded, so the archive stays consistent); a part still
        waiting for the radio is stopped by the gate in :class:`GatedRadio`.
        The core app's channel echo watchdog cannot be cancelled from here; its
        resend goes through :class:`GatedRadio` too, which refuses it from now on, also
        when the bot is on again by then.
        """
        count = 0
        for task in [*self._tasks, *self._retry_tasks]:
            if not task.done():
                task.cancel()
                count += 1
        if count:
            logger.info("Othex bot switched off: cancelled %d pending replies or retries", count)
        return count

    def day(self, s: BotSettings) -> str:
        return policy.local_now(s, self.wall()).strftime("%Y-%m-%d")

    # ---- live log -------------------------------------------------------
    def _log(self, ctx: Context, outcome: Outcome, *, test: bool = False, note: str = "") -> dict:
        wall = self.wall()
        # Ids follow the wall clock (ms) so they keep rising across restarts.
        entry_id = max(self._next_id, int(wall * 1000))
        entry = {
            "id": entry_id,
            "at": int(wall),
            "test": test,
            # Never the channel key: a private channel's key is its secret.
            "where": "DM" if ctx.is_dm else store.channel_label(ctx.channel_name, ctx.channel_key),
            "channel_id": None if ctx.is_dm else store.channel_id(ctx.channel_key),
            "sender": ctx.sender_name,
            "sender_key": (ctx.sender_key or "")[:12] or None,
            "text": ctx.text[:200],
            "command": outcome.command,
            "decision": outcome.decision,
            "reason": outcome.reason,
            "note": note,
            "parts": len(outcome.parts),
            "llm": outcome.llm,
            # The lookups an ask ran ("web_search", "scores", ...), in order.
            "lookup": list((outcome.llm or {}).get("lookup") or []),
            "rule": outcome.rule,
            "limit": outcome.limit,
            "reply": (outcome.reply or "")[:480],
            "bytes": [blen(p) for p in outcome.parts],
        }
        if outcome.note and not note:
            entry["note"] = outcome.note
        elif outcome.note:
            entry["note"] = f"{note}; {outcome.note}"
        entry["kind"] = store.log_kind(entry)
        self._next_id = entry_id + 1
        self.log.append(entry)
        self._persist(entry)
        return entry

    def _persist(self, entry: dict) -> None:
        """Write the entry to the database in the background (never blocks a reply)."""
        if not self.persist_log:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._write_log(entry))
        except RuntimeError:
            return
        self._log_writes.add(task)
        task.add_done_callback(self._log_writes.discard)

    async def _write_log(self, entry: dict) -> None:
        try:
            await store.add_log(entry)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Othex bot could not store a log entry: %s", type(exc).__name__)

    async def flush_log(self) -> None:
        """Wait for pending log writes (tests, shutdown)."""
        while self._log_writes:
            await asyncio.gather(*list(self._log_writes), return_exceptions=True)

    def log_after(self, after: int = 0, limit: int = 200) -> list[dict]:
        rows = [e for e in self.log if e["id"] > after]
        return rows[-limit:]

    async def log_query(
        self,
        *,
        after: int = 0,
        before: int | None = None,
        limit: int = 200,
        kinds: list[str] | None = None,
    ) -> list[dict]:
        """Saved entries plus the ones still being written, oldest first."""
        rows: dict[int, dict] = {}
        try:
            for e in await store.log_rows(after=after, before=before, limit=limit, kinds=kinds):
                rows[e["id"]] = e
        except Exception as exc:  # noqa: BLE001
            logger.debug("Othex bot log read failed: %s", type(exc).__name__)
        for e in self.log:
            if e["id"] <= after or (before is not None and e["id"] >= before):
                continue
            if kinds and e.get("kind") not in kinds:
                continue
            rows[e["id"]] = e
        if not self._log_id_floor_loaded:
            self._log_id_floor_loaded = True
            if rows:
                self._next_id = max(self._next_id, max(rows) + 1)
        return [rows[k] for k in sorted(rows)][-limit:]

    # ---- hook entry point ----------------------------------------------
    def on_message(self, data: dict) -> None:
        """Called (synchronously) for every realtime message; never raises."""
        try:
            if data.get("outgoing") or not self._worth_a_look(data):
                return
            # Before the saved settings are loaded (right after a restart) a
            # custom label is not known yet: the handler loads them and parses
            # again with the real labels.
            self._spawn(self._handle_safe(data, SECONDARY_RX.get()))
        except Exception:  # noqa: BLE001
            logger.exception("Othex bot hook failed")

    def _settings_from_now(self) -> list[BotSettings]:
        return [self.settings] if self.settings is not None else []

    @contextmanager
    def arriving(self) -> Iterator[list[BotSettings]]:
        """Around a send of the user's own: what was off when it began, or is switched off
        until the bot is told (:meth:`on_own_send`), counts for its answer too."""
        saved = self._settings_from_now()
        key = object()
        self._saved_since[key] = saved
        try:
            yield saved
        finally:
            del self._saved_since[key]

    def on_own_send(
        self, data: dict, radio_id: int, saved: list[BotSettings] | None = None
    ) -> None:
        """The user sent a channel message from another of their own radios.

        The app knows it as its own (outgoing) message, so the copy the bot's
        radio hears is no new message and never reaches ``on_message``. Called
        (synchronously) after the send, with what :meth:`arriving` gave for it;
        never raises."""
        try:
            if data.get("type") == "CHAN" and self._worth_a_look(data):
                self._spawn(self._handle_own(data, radio_id), saved)
        except Exception:  # noqa: BLE001
            logger.exception("Othex bot hook failed")

    def _spawn(
        self, work: Coroutine[Any, Any, None], saved: list[BotSettings] | None = None
    ) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        self._saved_since[task] = self._settings_from_now() if saved is None else list(saved)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(lambda t: self._saved_since.pop(t, None))

    def _worth_a_look(self, data: dict) -> bool:
        """Could this be a command (or a first contact)? Judged without waiting."""
        is_dm = data.get("type") == "PRIV"
        text = _strip_sender(data)
        labels = reply_labels(self.settings)
        names = self._names()
        # Before the saved settings are loaded only the reserved marks are
        # final: a saved custom label may turn "@[Acme Helper] ask: x" into
        # an ask, so the handler loads them and judges it again.
        reply = (
            looks_like_bot_reply(text, labels, names)
            if self.settings is not None
            else is_marked_reply(text, labels)
        )
        if reply:
            # Another bot's reply (or ours, heard back): never a command,
            # and never a first contact to welcome.
            return False
        command = parse_command(text, is_dm=is_dm, labels=labels, names=names)
        return (
            command is not None or self.settings is None or (is_dm and self._first_contact_maybe())
        )

    async def _handle_safe(self, data: dict, secondary: int | None = None) -> None:
        try:
            await self.handle(data, secondary)
        except Exception:  # noqa: BLE001
            logger.exception("Othex bot failed to handle a message")

    async def handle(self, data: dict, secondary: int | None = None) -> Outcome | None:
        ctx = await context_from_message(data)
        if ctx is None:
            return None
        if secondary is not None and ctx.is_dm:
            ctx.secondary_radio = secondary
        elif not ctx.room_post:
            ctx.own_radio = await self._own_radio(ctx)
        if ctx.own_radio is not None and not self._take_own(ctx):
            return None
        return await self.process(ctx)

    async def _handle_own(self, data: dict, radio_id: int) -> None:
        try:
            # The radio is still sending: answer once it is done, and once the
            # bot's own radio had a chance to hear it (for "path" and "test").
            await self.sleep(OWN_SEND_WAIT)
            ctx = await context_from_message(data)
            if ctx is None:
                return
            ctx.own_radio = radio_id
            message_id = data.get("id")
            ctx.paths = await self.heard_paths(message_id) if isinstance(message_id, int) else []
            if self._take_own(ctx):
                await self.process(ctx)
        except Exception:  # noqa: BLE001
            logger.exception("Othex bot failed to handle a message")

    async def _own_radio(self, ctx: Context) -> int | None:
        """Which of the user's own other radios sent this, if any.

        A direct message proves its sender by key. A channel message carries only
        a name, so a match there gives no rights: it only lifts the rule that the
        bot ignores its own radio's name."""
        if not ctx.is_dm and not _same_name(ctx.sender_name, self.radio_name()):
            return None
        for radio in await self.own_radios():
            if ctx.is_dm:
                if ctx.sender_key and ctx.sender_key.lower() == radio["pubkey"]:
                    return radio["id"]
            elif _same_name(ctx.sender_name, radio["name"]):
                return radio["id"]
        return None

    def _take_own(self, ctx: Context) -> bool:
        """False for a second copy of one message (sent here and heard back)."""
        if ctx.is_dm or ctx.sender_timestamp is None:
            return True
        # as it went on air: two radios may send the same words in the same second
        on_air = f"{ctx.sender_name}: {ctx.text}".strip()
        key = (ctx.channel_key or "", on_air, ctx.sender_timestamp)
        if key in self._own_taken:
            return False
        self._own_taken[key] = None
        while len(self._own_taken) > 200:
            del self._own_taken[next(iter(self._own_taken))]
        return True

    def _first_contact_on(self) -> bool:
        s = self.settings
        return bool(s and s.enabled and s.onboarding.first_contact and s.commands.get("help"))

    def _first_contact_maybe(self) -> bool:
        """Could a plain DM get a welcome? Before the saved settings are loaded
        (right after a restart) the answer is not known yet, so the message
        goes to the async handler, which loads them."""
        return self.settings is None or self._first_contact_on()

    # ---- decision -------------------------------------------------------
    @staticmethod
    def _limit_text(s: BotSettings, ctx: Context, admin: bool) -> str:
        lim = s.limits
        bits = [f"global {lim.global_seconds:g} s"]
        if not admin:
            bits.append(f"per user {lim.per_user_seconds:g} s")
            if ctx.channel_key and not ctx.is_dm:
                rule = s.channels.get(ctx.channel_key.upper())
                gap = (
                    rule.limit_seconds
                    if rule and rule.limit_seconds is not None
                    else lim.per_channel_seconds
                )
                bits.append(f"channel {gap:g} s")
        return ", ".join(bits)

    async def decide(self, s: BotSettings, ctx: Context, cmd: Command, *, dry_run: bool) -> Outcome:
        name = cmd.name
        spec = registry.spec(name)
        admin_cmd = spec is not None and spec.who == "admin"

        def out(decision: str, why: str, rule: str, **kw: Any) -> Outcome:
            return Outcome(decision, why, name, rule=rule, **kw)

        env = self.bots_disabled()
        if env:
            why = (
                "bots are off on the server (MESHCORE_DISABLE_BOTS)"
                if env == "env"
                else "bots are off until restart"
            )
            return out(policy.DISABLED, why, "server")
        if not s.enabled:
            return out(policy.DISABLED, "master switch is off", "master")
        if self.read_only():
            return out(policy.READ_ONLY, "radio is read-only (listen only)", "listen-only")
        if not ctx.is_dm and not name_round_trips(self.radio_name()):
            return out(
                policy.DISABLED,
                RADIO_NAME_BLOCK,
                "radio-name",
            )
        if not admin_cmd:
            paused = policy.paused_reason(s, self.wall())
            if paused:
                return out(policy.DISABLED, paused, "paused")
        if not registry.is_on(s.commands, name):
            return out(policy.DISABLED, f"command '{name}' is off", "command")
        on, why = policy.where_enabled(s, ctx)
        if not on:
            return out(policy.DISABLED, why, "where")
        if admin_cmd and not policy.is_admin(s, ctx):
            return out(policy.DENIED, "admin only", "admin")
        if policy.is_banned(s, ctx):
            return out(policy.BANNED, "on the ban list", "ban")
        allowed, allowed_by = policy.access(s, ctx)
        if not allowed:
            return out(policy.DENIED, allowed_by, "access")
        blocked = self.protected_block(ctx)
        if blocked:
            return out(policy.DISABLED, blocked, "protected")
        admin = policy.is_admin(s, ctx)
        if (
            s.max_age_seconds
            and ctx.sender_timestamp
            and ctx.received_at
            and ctx.received_at - ctx.sender_timestamp > s.max_age_seconds
        ):
            return out(policy.STALE, "message is too old", "stale")
        if not admin and policy.in_quiet_hours(s, policy.local_now(s, self.wall())):
            return out(policy.QUIET, f"quiet hours {s.quiet.start}-{s.quiet.end}", "quiet")
        limit = self._limit_text(s, ctx, admin)
        verdict = self.rate.check(s, ctx, self.clock(), admin=admin)
        if verdict.decision == policy.RATE_LIMITED:
            return out(policy.RATE_LIMITED, verdict.reason, "rate", limit=verdict.reason)
        # A bare ask (usage reply) and a direct one (math, a price) call no LLM.
        if name == "ask" and cmd.arg and not cmd.direct:
            day = self.day(s)
            if not admin and s.limits.llm_user_daily >= 0:
                used = await store.llm_calls_on(day, f"user:{ctx.user_id}")
                if used >= s.limits.llm_user_daily:
                    return out(
                        policy.RATE_LIMITED,
                        "LLM daily cap (user)",
                        "llm-cap",
                        limit=f"{s.limits.llm_user_daily} LLM calls per user a day",
                    )
            used_all = await store.llm_calls_on(day, store.GLOBAL)
            if used_all >= s.limits.llm_global_daily:
                return out(
                    policy.RATE_LIMITED,
                    "LLM daily cap (global)",
                    "llm-cap",
                    limit=f"{s.limits.llm_global_daily} LLM calls a day",
                )
        return out(
            verdict.decision,
            verdict.reason,
            f"allowed: {allowed_by}",
            wait=verdict.wait,
            limit=limit,
        )

    # ---- replies --------------------------------------------------------
    async def build_reply(
        self,
        s: BotSettings,
        ctx: Context,
        cmd: Command,
        *,
        use_llm: bool,
        test: bool,
        llm_day: str | None = None,
        res: _Reservation | None = None,
    ) -> tuple[str, dict | None]:
        """Build the reply through the command's registered handler.

        ``ask`` calls the LLM only with a reserved ``llm_day``. The reply is
        cut to the command's byte budget.
        """
        text, meta, _note = await self._build(
            s, ctx, cmd, use_llm=use_llm, test=test, llm_day=llm_day, res=res
        )
        return text, meta

    async def _build(
        self,
        s: BotSettings,
        ctx: Context,
        cmd: Command,
        *,
        use_llm: bool,
        test: bool,
        llm_day: str | None = None,
        res: _Reservation | None = None,
    ) -> tuple[str, dict | None, str]:
        spec = registry.spec(cmd.name)
        if spec is None or spec.handler is None:
            return "", None, ""
        call = registry.CommandCall(
            engine=self,
            settings=s,
            ctx=ctx,
            cmd=cmd,
            test=test,
            use_llm=use_llm,
            llm_day=llm_day,
            res=res,
            admin=policy.is_admin(s, ctx),
            room=MAX_PAYLOAD_BYTES
            - prefix_bytes(self.radio_name(), is_channel=not ctx.is_dm)
            - PART_MARK_BYTES
            - blen(self._mention(ctx)),
        )
        try:
            result = await spec.handler(call)
        except BaseException:
            if call.staged is not None:
                call.staged.end()
            raise
        if call.staged is not None:
            if res is None or test:
                call.staged.end()  # built but never sent: nothing is saved
            else:
                res.staged = call.staged
        text, meta = result if isinstance(result, tuple) else (result, None)
        if isinstance(text, list):  # several messages, each sent on its own
            fitted = [fit(t, spec.budget) for t in text if t]
            return MESSAGE_BREAK.join(t for t in fitted if t), meta, call.note
        return fit(text or "", spec.budget), meta, call.note

    @staticmethod
    def _llm_subjects(ctx: Context, *, test: bool) -> list[str]:
        return [store.GLOBAL] if test else [store.GLOBAL, f"user:{ctx.user_id}"]

    async def _reserve_llm(self, day: str, ctx: Context, *, test: bool, n: int = 1) -> None:
        """Take (n=1) or give back (n=-1) one LLM call of today's quota.

        Global and per-user counters change in one database transaction.
        """
        await store.add_llm_calls(day, self._llm_subjects(ctx, test=test), n)

    async def _take_llm(self, day: str, ctx: Context, res: _Reservation, *, test: bool) -> None:
        """Reserve one LLM call for ``res``. Cancel-safe: see :meth:`_settle`."""
        write = asyncio.ensure_future(self._reserve_llm(day, ctx, test=test))
        res.llm_day, res.llm_pending = day, write
        # Shielded: if this task is cancelled the write still finishes (or
        # fails) as a whole, and _settle gives the call back once it is known.
        await asyncio.shield(write)
        res.llm_pending = None

    async def _settle(self, ctx: Context, res: _Reservation, *, test: bool) -> None:
        """Give back what a reply reserved but did not use."""
        if res.staged is not None:
            res.staged.end()  # unsaved unless the first part went out
            res.staged = None
        if res.queued:
            self.rate.queued_users.discard(ctx.user_id)
            res.queued = False
        if not res.attempted and not test:
            self.rate.release(ctx, res.at)
        pending, res.llm_pending = res.llm_pending, None
        if pending is not None:
            day, res.llm_day = res.llm_day, None
            if not pending.done():
                # Cancelled while the reservation was being written: give it
                # back once the write has finished.
                pending.add_done_callback(lambda f: self._refund_after(f, day, ctx, test))
            elif not pending.cancelled() and pending.exception() is None:
                res.llm_day = day
        if res.llm_day is not None:  # reserved, but no answer of the LLM went out
            try:
                await self._reserve_llm(res.llm_day, ctx, test=test, n=-1)
            except Exception:  # noqa: BLE001
                logger.warning("Othex bot could not give back an LLM reservation")
            res.llm_day = None

    def _refund_after(
        self, write: asyncio.Future, day: str | None, ctx: Context, test: bool
    ) -> None:
        if day is None or write.cancelled() or write.exception() is not None:
            return  # nothing was written
        task = asyncio.ensure_future(self._reserve_llm(day, ctx, test=test, n=-1))
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_done)

    def _bg_done(self, task: asyncio.Future) -> None:
        self._bg_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.warning("Othex bot could not give back an LLM reservation")

    async def _count_tokens(self, s: BotSettings, day: str, t_in: int, t_out: int) -> float:
        """Add billed tokens to the day's totals. Returns what they cost."""
        cost = (t_in * s.llm.price_in_per_m + t_out * s.llm.price_out_per_m) / 1_000_000
        if t_in or t_out:
            await self._to_the_end(
                store.add_daily(day, tokens_in=t_in, tokens_out=t_out, cost=cost)
            )
        return cost

    async def _ask(
        self,
        s: BotSettings,
        ctx: Context,
        question: str,
        *,
        test: bool,
        day: str,
        res: _Reservation | None = None,
    ) -> tuple[str, dict]:
        """Call the LLM. The call was already reserved (counted) for ``day``.

        A call without an answer is given back here. With an answer ``res`` holds
        it until that answer goes out; the caller gives it back when it does not,
        and when this raises or is cancelled. Billed tokens always count.
        """
        # One absolute deadline for the whole ask: the pre-search, the key
        # file, every model request and every tool round.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.ask_budget
        clock = is_clock_question(question)
        # The previous Q/A only for a short follow-up ("and tomorrow?", "who
        # won?"); a question that stands on its own is asked with no history.
        history = [] if test or clock or not is_follow_up(question) else self._followup_for(ctx)
        kwargs: dict[str, Any] = {"history": history} if history else {}
        refused = self._refused(ctx, test=test)
        look = self.lookups.session(
            mesh=self.mesh, here=self.radio_location(), now=self.wall(), stop=refused
        )
        # Sites named in this question or the sender's previous one are never
        # fetched, whether or not this question is a follow-up.
        look.refuse_named(question, *(q for q, _ in ([] if test else self._followup_for(ctx))))
        if not clock:
            # Every other ask looks it up first (counted as this one ask). A
            # pure date/time question is answered from the prompt's clock.
            await look.presearch(
                question, previous=history[-1][0] if history else "", deadline=deadline
            )
        context = look.sources()
        if context:
            kwargs["context"] = context
        remaining = deadline - loop.time()
        billed: list[tuple[int, int]] = []
        if refused():
            result = LlmResult(ok=False, error=SWITCHED_OFF)
        else:
            try:
                result = await self.llm.ask(
                    question,
                    **kwargs,
                    system=system_prompt(
                        s.llm.answer_max_chars,
                        policy.local_now(s, self.wall()),
                        commands=self._public_commands(s),
                        label=s.label,
                        radio=self.radio_hardware(),
                        operator=s.llm.operator_name,
                    ),
                    base_url=llm_base_url(),
                    model=s.llm.model,
                    key_file=key_file_path(),
                    max_tokens=s.llm.max_tokens,
                    timeout=max(0.1, min(float(s.llm.timeout_seconds), remaining)),
                    disable_thinking=s.llm.disable_thinking,
                    tools=None if clock else TOOLS,
                    run_tool=None if clock else look.call,
                    deadline=deadline,
                    stop=refused,
                    on_tokens=lambda t_in, t_out: billed.append((t_in, t_out)),
                )
            except asyncio.CancelledError:
                # Cancelled between two requests of one question: the answered ones are
                # billed all the same.
                await self._count_tokens(
                    s, day, sum(t[0] for t in billed), sum(t[1] for t in billed)
                )
                raise
        cost = await self._count_tokens(s, day, result.tokens_in, result.tokens_out)
        meta = {
            "ok": result.ok,
            "error": result.error,
            "tokens_in": result.tokens_in,
            "tokens_out": result.tokens_out,
            "cost": round(cost, 6),
        }
        meta["lookup"] = list(look.used)
        if getattr(result, "tools_rejected", False):
            meta["tools"] = "rejected"
        best = "" if result.ok or refused() else look.best()
        # The ask quota counts answers: a failed call (billed tokens or not,
        # an unfinished thinking block included) is given back unless a lookup
        # answer goes out in its place. Billed tokens are in the daily totals.
        if res is not None and not test and (result.ok or best):
            # The ask stays counted once the answer is sent, and is given back
            # by _settle if it is not (switched off meanwhile, cancelled).
            res.llm_day, res.answered = day, True
        else:
            if res is not None:
                res.llm_day = None
            if not result.ok:
                # No key, timeout, HTTP error, bad answer, and nothing else is
                # sent in its place: give it back.
                await self._to_the_end(self._reserve_llm(day, ctx, test=test, n=-1))
        if not result.ok:
            logger.info("Othex bot ask failed softly: %s", result.error)
            if not best:
                return self._busy(s, ctx), meta
            # The model failed: the best lookup result (a score, a price, the
            # top snippet) is still an answer.
            meta["fallback"] = "lookup"
            answer = self._cap_answer(s, ctx, clean_answer(clean_text(best, 600)))
            if res is not None:
                res.asked = (question, answer)
            return answer, meta
        text = clean_answer(result.text)
        if text != " ".join(result.text.split()):
            meta["cleaned"] = True
        answer = self._cap_answer(s, ctx, text)
        if answer != " ".join(text.split()):
            meta["trimmed"] = True
        if history:
            meta["follow_up"] = True
        if res is not None:
            res.asked = (question, answer)
        return answer, meta

    def _refused(self, ctx: Context, *, test: bool) -> Callable[[], bool]:
        """Was this reply switched off meanwhile? Then nobody outside is asked (again)."""
        return lambda: not test and self.gate_now(ctx) is not None

    async def look_up_weather(self, s: BotSettings, ctx: Context, place: str, *, test: bool) -> str:
        return await self.weather.lookup(place, s.weather_units, stop=self._refused(ctx, test=test))

    async def _direct(
        self,
        s: BotSettings,
        ctx: Context,
        cmd: Command,
        *,
        test: bool,
        res: _Reservation | None = None,
    ) -> tuple[str, dict]:
        """An ask answered without the LLM (``cmd.direct``): worked out here
        (math, units, a time, a countdown, dice) or one live lookup (a spot
        price, a market quote, an ask keyword such as "tide" or "iss"). Never
        counted toward the ask caps."""
        meta: dict[str, Any] = {"direct": cmd.direct}
        text = ""
        if cmd.direct == "about":
            text = about_answer(cmd.arg, s.llm.operator_name or s.label) or ""
        elif cmd.direct == "instant":
            text = local_answer(cmd.arg, policy.local_now(s, self.wall())) or ""
        else:
            look = self.lookups.session(
                mesh=self.mesh,
                here=self.radio_location(),
                now=self.wall(),
                stop=self._refused(ctx, test=test),
            )
            look.tz = policy.local_now(s, self.wall()).tzinfo
            kw = keyword_ask(cmd.arg)
            if kw is not None and kw[0] not in ("prices", "quote"):
                meta["keyword"] = kw[0]
                await look.call(kw[0], {"arg": kw[1]}, keyword=True)
            elif kw is not None:
                await look.call(kw[0], {"symbol": kw[1]})
            else:
                await look.call("quote" if cmd.direct == "quote" else "prices", {"symbol": cmd.arg})
            meta["lookup"] = list(look.used)
            found = look.found[-1] if look.found else None
            text = found.best if found is not None and found.ok else ""
        if not text:
            meta["error"] = "no direct answer"
            return self._busy(s, ctx), meta
        answer = self._cap_answer(s, ctx, clean_answer(clean_text(text, 600)))
        if res is not None:
            res.asked = (cmd.arg, answer)
        return answer, meta

    def _room(self, ctx: Context) -> int:
        """Bytes left for the reply text in ONE radio message, after the
        radio's name prefix, the "@[sender] " mention and the "bot: " mark."""
        pre = prefix_bytes(self.radio_name(), is_channel=not ctx.is_dm)
        return MAX_PAYLOAD_BYTES - pre - PART_MARK_BYTES - blen(self._mention(ctx))

    def _busy(self, s: BotSettings, ctx: Context) -> str:
        """The "busy" reply, shortened until it fits one radio message."""
        choices = [ASK_BUSY, *ASK_BUSY_SHORT]
        return fit_fixed(choices, self._room(ctx))

    @staticmethod
    def _public_commands(s: BotSettings) -> list[str]:
        """Usage of every command anyone may use that is on (for a vague ask)."""
        return [
            spec.usage
            for name, spec in registry.REGISTRY.items()
            if registry.is_on(s.commands, name) and spec.who == "all" and spec.group in (None, name)
        ]

    def _cap_answer(self, s: BotSettings, ctx: Context, text: str) -> str:
        """Cut an answer that ran long to the "Answer length" setting.

        A one-message length (up to 155) also cuts to what fits in ONE radio
        message after the radio's name prefix, the "@[sender] " mention (on a
        channel) and the "bot: " mark, so the
        answer always goes out as one part. A longer setting may use more parts.
        """
        max_chars = s.llm.answer_max_chars
        room = self._room(ctx) if max_chars <= MAX_PAYLOAD_BYTES else None
        return cap_answer(text, max_chars=max_chars, max_bytes=room)

    @staticmethod
    def _followup_key(ctx: Context) -> str:
        """Follow-up memory is per sender AND per conversation: a private DM
        question never becomes context for a channel reply (or another channel)."""
        where = "dm" if ctx.is_dm else f"ch:{(ctx.channel_key or '').upper()}"
        return f"{ctx.user_id}|{where}"

    def _followup_for(self, ctx: Context) -> list[tuple[str, str]]:
        """The sender's previous ask (question, answer) here, if it was recent."""
        key = self._followup_key(ctx)
        prev = self._followups.get(key)
        if prev is None:
            return []
        at, q, a = prev
        if self.wall() - at > FOLLOWUP_SECONDS:
            self._followups.pop(key, None)
            return []
        return [(q, a)]

    def _remember(self, ctx: Context, question: str, answer: str) -> None:
        now = self.wall()
        self._followups[self._followup_key(ctx)] = (now, question[:300], answer[:300])
        if len(self._followups) > FOLLOWUP_MAX:
            cutoff = now - FOLLOWUP_SECONDS
            self._followups = {k: v for k, v in self._followups.items() if v[0] > cutoff}

    def _split(
        self, ctx: Context, text: str, s: BotSettings | None = None
    ) -> tuple[list[str], int]:
        """Parts for ``text``, marked under the labels of ``s`` (the settings
        the reply was built with: the draft ones in a test-console run)."""
        pre = prefix_bytes(self.radio_name(), is_channel=not ctx.is_dm)
        labels = reply_labels(s if s is not None else self.settings)
        mention = self._mention(ctx)
        parts: list[str] = []
        for message in (text or "").split(MESSAGE_BREAK):
            # Each message of a multi-message reply (help) is its own radio
            # message: its first part carries the mention and the mark again.
            parts += marked_parts(message, prefix=pre, labels=labels, mention=mention)
        return parts, pre

    @staticmethod
    def _mention(ctx: Context) -> str:
        """ "@[<sender>] " in front of a channel reply's first part; none in a DM."""
        return "" if ctx.is_dm else mention_for(ctx.sender_name)

    def _names(self, s: BotSettings | None = None) -> tuple[str, ...]:
        """What people call this bot in front of "ask": its labels and its radio's name."""
        name = self.radio_name()
        labels = reply_labels(s if s is not None else self.settings)
        return (*labels, name) if name else labels

    # ---- live path ------------------------------------------------------
    def command_for(self, ctx: Context, s: BotSettings | None = None) -> Command | None:
        if ctx.command:
            return Command(name=ctx.command, arg="")
        s = s if s is not None else self.settings
        cmd = parse_command(ctx.text, is_dm=ctx.is_dm, labels=reply_labels(s), names=self._names(s))
        if (
            cmd is not None
            and cmd.name == "help"
            and cmd.arg in HELP_TOPICS
            and not (s is not None and registry.is_on(s.commands, "ask"))
        ):
            # "help wx" and the other ask topic pages exist only while ask is
            # on; otherwise "help wx" is weather's usage, "help money" the
            # !money game's, and "help look" no command at all.
            target = registry.resolve(cmd.arg)
            cmd = Command(name="help", arg=target) if target else None
        if (
            cmd is not None
            and not ctx.is_dm
            and not (ctx.sender_name or "").strip()
            and registry.switch(cmd.name) == "games"
        ):
            # No sender name: the core app could not split "name [x]: text", so
            # the "command" may be part of a name and the player is unknown.
            return None
        return cmd

    async def _first_contact(self, ctx: Context) -> Command | None:
        """A plain DM from a sender never seen before gets the help text once."""
        if not ctx.is_dm or not ctx.sender_key or ctx.room_post:
            return None
        if looks_like_bot_reply(ctx.text, reply_labels(self.settings), self._names()):
            return None  # another bot's reply is not someone to welcome
        if ctx.secondary_radio is not None or ctx.own_radio is not None:
            return None
        s = await self.get_settings()
        if not (s.enabled and s.onboarding.first_contact):
            return None
        key = ctx.sender_key.lower()
        if key in self._seen or key in self._greeting:
            return None
        # Reserved before anything is awaited: two DMs from a new sender that
        # arrive together get one welcome. process() lets go of it.
        self._greeting.add(key)
        try:
            seen = await store.was_seen(key)
        except BaseException:
            self._greeting.discard(key)
            raise
        if seen:
            self._greeting.discard(key)
            self._seen.add(key)
            return None
        ctx.command = "help"
        ctx.greeting = True
        return Command(name="help", arg="")

    async def _mark_seen(self, ctx: Context) -> None:
        if not ctx.is_dm or not ctx.sender_key:
            return
        key = ctx.sender_key.lower()
        if key in self._seen:
            return
        self._seen.add(key)
        if len(self._seen) > 20000:
            self._seen.clear()
        try:
            await store.mark_seen(key, int(self.wall()))
        except Exception:  # noqa: BLE001
            logger.debug("Othex bot could not remember a DM sender")

    async def _count(self, day: str, outcome: Outcome) -> None:
        if not outcome.command:
            return
        if outcome.decision == policy.REPLIED:
            field_name = "answered"
        elif outcome.decision == policy.ERROR:
            field_name = "failed"
        else:
            field_name = "skipped"
        try:
            await store.add_command_stat(day, outcome.command, field_name)
        except Exception:  # noqa: BLE001
            logger.debug("Othex bot could not count a command")

    async def process(self, ctx: Context) -> Outcome | None:
        # The saved settings first: their labels decide what is a command.
        await self.get_settings()
        cmd = self.command_for(ctx)
        if cmd is None:
            cmd = await self._first_contact(ctx)
            if cmd is None:
                return None
            try:
                return await self._process(ctx, cmd, first_contact=True)
            finally:
                # After _mark_seen (when it was sent), so a DM arriving now
                # sees the sender as seen, not as new.
                self._greeting.discard((ctx.sender_key or "").lower())
        return await self._process(ctx, cmd, first_contact=False)

    async def _process(self, ctx: Context, cmd: Command, *, first_contact: bool) -> Outcome | None:
        if ctx.room_post or ctx.secondary_radio is not None:
            why = (
                "room server post (never answered by DM)"
                if ctx.room_post
                else "sent to a secondary radio (the bot answers on the primary only)"
            )
            outcome = Outcome(policy.IGNORED, why, cmd.name)
            self._log(ctx, outcome)
            return outcome
        if (
            not ctx.is_dm
            and ctx.own_radio is None
            and _same_name(ctx.sender_name, self.radio_name())
        ):
            outcome = Outcome(policy.IGNORED, "sent under the bot's own radio name", cmd.name)
            self._log(ctx, outcome)
            return outcome
        s = await self.get_settings()
        res: _Reservation | None = None
        day = self.day(s)
        try:
            self._waiting[id(ctx)] = ctx
            for saved in self._saved_since.pop(asyncio.current_task(), ()):
                ctx.refused = self.gate_now(ctx, saved)
            # One lock around decide + reserve: concurrent messages cannot all
            # pass the rate check or the LLM caps before the first one takes
            # its slot.
            async with self._decide_lock:
                outcome = await self.decide(s, ctx, cmd, dry_run=False)
                if ctx.refused and outcome.decision in (policy.REPLIED, policy.QUEUED):
                    outcome = Outcome(*ctx.refused, cmd.name, rule="changed")
                if first_contact and outcome.decision not in (policy.REPLIED, policy.QUEUED):
                    # A plain DM that may not be welcomed: not a command, so
                    # nothing is logged or counted.
                    return None
                if first_contact:
                    outcome.note = "first contact"
                day = self.day(s)
                await store.add_daily(day, triggers=1)
                await store.add_command_stat(day, cmd.name, "heard")
                if outcome.decision not in (policy.REPLIED, policy.QUEUED):
                    self._log(ctx, outcome)
                    await self._count(day, outcome)
                    return outcome
                at = self.clock() + outcome.wait
                # From here on, the finally below gives back whatever is held.
                res = _Reservation(at=at)
                self.rate.commit(s, ctx, at)
                if outcome.decision == policy.QUEUED:
                    self.rate.queued_users.add(ctx.user_id)
                    res.queued = True
                if cmd.name == "ask" and cmd.arg and not cmd.direct:
                    await self._take_llm(day, ctx, res, test=False)
            result = await self._answer(s, ctx, cmd, outcome, day, res)
            await self._count(day, result)
            if result.decision == policy.REPLIED or not first_contact:
                await self._mark_seen(ctx)
            return result
        except asyncio.CancelledError:
            if res is not None:
                outcome.decision, outcome.reason = (
                    policy.DISABLED,
                    "bot switched off while sending"
                    if res.attempted
                    else "bot switched off before sending",
                )
                self._log(ctx, outcome)
                await asyncio.shield(self._count(day, outcome))
            raise
        except Exception as exc:
            if res is not None:
                outcome.decision, outcome.reason = policy.ERROR, f"failed: {type(exc).__name__}"
                self._log(ctx, outcome)
                await self._count(day, outcome)
            raise
        finally:
            self._waiting.pop(id(ctx), None)
            if res is not None:
                await self._to_the_end(self._settle(ctx, res, test=False))

    async def _answer(
        self,
        s: BotSettings,
        ctx: Context,
        cmd: Command,
        outcome: Outcome,
        day: str,
        res: _Reservation,
    ) -> Outcome:
        """Wait (if queued), build and send. :meth:`process` gives back the rest."""
        if outcome.decision == policy.QUEUED:
            self._log(ctx, outcome)
            try:
                await self.sleep(outcome.wait)
            finally:
                self.rate.queued_users.discard(ctx.user_id)
                res.queued = False

        # Re-check before spending an LLM call on a reply that may not go out.
        blocked = self.gate_now(ctx)
        if blocked:
            outcome.decision, outcome.reason = blocked
            self._log(ctx, outcome)
            return outcome

        if cmd.name in ASKS_OUTSIDE:
            trouble = await self._wait_for_radio(ctx)
            blocked = self.gate_now(ctx)
            if blocked or trouble:
                outcome.decision, outcome.reason = blocked or (policy.ERROR, trouble or "")
                self._log(ctx, outcome)
                return outcome
            res.outside = True

        reply, meta, note = await self._build(
            s,
            ctx,
            cmd,
            use_llm=res.llm_day is not None,
            test=False,
            llm_day=res.llm_day,
            res=res,
        )
        outcome.llm = meta
        if note:
            outcome.note = f"{outcome.note}; {note}" if outcome.note else note
        parts, pre = self._split(ctx, reply, s)
        outcome.reply, outcome.parts, outcome.prefix_bytes = reply, parts, pre
        if not parts:
            outcome.decision, outcome.reason = policy.ERROR, "empty reply"
            self._log(ctx, outcome)
            return outcome

        sent, blocked = await self._send_parts(ctx, parts, res)
        if blocked:
            outcome.decision, outcome.reason = blocked
        elif sent < len(parts):
            outcome.decision = policy.ERROR
            outcome.reason = f"send failed after {sent} of {len(parts)} parts"
        else:
            outcome.decision = policy.REPLIED
            outcome.reason = "after cooldown queue" if outcome.wait else outcome.reason
        if sent:
            await store.add_daily(day, replies=1)
        self._log(ctx, outcome)
        return outcome

    async def _wait_for_radio(self, ctx: Context) -> str | None:
        """Give a radio that is (re)starting a moment. Why it still cannot send, or None."""
        for _ in range(RADIO_WAIT_SECONDS):
            if self.radio_trouble() is None or self.gate_now(ctx):
                break
            await self.sleep(1)
        trouble = self.radio_trouble()
        if trouble or self.gate_now(ctx):
            return trouble
        return await self.channels_unread(ctx)

    def gate_now(self, ctx: Context, s: BotSettings | None = None) -> tuple[str, str] | None:
        """Full authorization with the CURRENT settings (or ``s``), right before a transmission.

        Same rules as :meth:`decide` (switches, read-only, command on,
        conversation on, ban list, allow-lists, quiet hours) but takes no rate
        slot. Runs before each part, once the radio lock is held, and before
        each core DM retry or echo resend of a bot reply.
        """
        if ctx.refused is not None:
            return ctx.refused
        s = s or self.settings
        if (
            ctx.is_dm
            and ctx.own_radio is not None
            and not self.still_own(ctx.own_radio, ctx.sender_key)
        ):
            ctx.own_radio = None  # removed, or another radio by now: a stranger's rules apply
        if self.bots_disabled():
            return (policy.DISABLED, "bots turned off before sending")
        if s is None or not s.enabled:
            return (policy.DISABLED, "master switch turned off before sending")
        if ctx.greeting and not s.onboarding.first_contact:
            return (policy.DISABLED, "greeting new people turned off before sending")
        if self.read_only():
            return (policy.READ_ONLY, "radio is read-only (listen only)")
        if not ctx.is_dm and not name_round_trips(self.radio_name()):
            return (policy.DISABLED, RADIO_NAME_BLOCK)
        cmd = self.command_for(ctx, s)
        if cmd is None or not registry.is_on(s.commands, cmd.name):
            name = cmd.name if cmd else "?"
            return (policy.DISABLED, f"command '{name}' turned off before sending")
        spec = registry.spec(cmd.name)
        admin_cmd = spec is not None and spec.who == "admin"
        if not admin_cmd:
            paused = policy.paused_reason(s, self.wall())
            if paused:
                return (policy.DISABLED, paused)
        on, why = policy.where_enabled(s, ctx)
        if not on:
            return (policy.DISABLED, why)
        if admin_cmd and not policy.is_admin(s, ctx):
            return (policy.DENIED, "admin only")
        blocked = self.protected_block(ctx)
        if blocked:
            return (policy.DISABLED, blocked)
        if policy.is_banned(s, ctx):
            return (policy.BANNED, "banned before sending")
        allowed, why = policy.access(s, ctx)
        if not allowed:
            return (policy.DENIED, why)
        if not policy.is_admin(s, ctx) and policy.in_quiet_hours(
            s, policy.local_now(s, self.wall())
        ):
            return (policy.QUIET, f"quiet hours {s.quiet.start}-{s.quiet.end}")
        return None

    def _reply_gap(self, s: BotSettings, ctx: Context, now: float) -> float:
        """Seconds until this reply may start, by when earlier replies really went out."""
        lim = s.limits
        waits = [0.0]
        if self._reply_tx_global is not None:
            waits.append(self._reply_tx_global + lim.global_seconds - now)
        if not policy.is_admin(s, ctx):
            last = self._reply_tx_user.get(ctx.user_id)
            if last is not None:
                waits.append(last + lim.per_user_seconds - now)
            if ctx.channel_key and not ctx.is_dm:
                rule = s.channels.get(ctx.channel_key.upper())
                gap = (
                    rule.limit_seconds
                    if rule and rule.limit_seconds is not None
                    else lim.per_channel_seconds
                )
                last = self._reply_tx_channel.get(ctx.channel_key.upper())
                if last is not None:
                    waits.append(last + gap - now)
        return max(waits)

    def _note_reply_tx(self, ctx: Context, at: float) -> None:
        self._reply_tx_global = at
        self._reply_tx_user[ctx.user_id] = at
        if ctx.channel_key and not ctx.is_dm:
            self._reply_tx_channel[ctx.channel_key.upper()] = at
        if len(self._reply_tx_user) > 5000:
            cutoff = at - 86400
            self._reply_tx_user = {k: v for k, v in self._reply_tx_user.items() if v > cutoff}

    async def _acquire_send_slot(self, ctx: Context) -> None:
        """Take the send lock once this reply's gaps have passed."""
        while True:
            s = self.settings or BotSettings()
            while (gap := self._reply_gap(s, ctx, self.clock())) > 0:
                self.rate.send_waiting += 1
                try:
                    await self.sleep(gap)
                finally:
                    self.rate.send_waiting -= 1
                s = self.settings or BotSettings()
            await self._send_lock.acquire()
            s = self.settings or BotSettings()
            if self._reply_gap(s, ctx, self.clock()) <= 0:
                return
            self._send_lock.release()

    async def _send_parts(
        self, ctx: Context, parts: list[str], res: _Reservation | None = None
    ) -> tuple[int, tuple | None]:
        sent = 0
        # Reply gaps at send time: the slots were reserved at admission, but a
        # slow reply (LLM, weather) can reach this point late, right before a
        # later fast one. The wait happens outside the send lock, so a reply
        # held back by its own channel's gap never delays another channel.
        await self._acquire_send_slot(ctx)
        try:
            # Reply gaps count from when the first part actually went out
            # (after any wait for the radio), never from before that wait.
            for part in parts:
                s = self.settings or BotSettings()
                if self._last_tx is not None:
                    gap = self._last_tx + s.limits.tx_spacing_seconds - self.clock()
                    if gap > 0:
                        await self.sleep(gap)
                if s.limits.tx_delay_ms:
                    await self.sleep(s.limits.tx_delay_ms / 1000)
                blocked = self.gate_now(ctx)
                if blocked:
                    return sent, blocked
                staged = res.staged if res is not None and sent == 0 else None
                if staged is not None:
                    # A game's bet and winnings are saved only now that every
                    # gate passed (the games lock still held: no double spend).
                    saving = asyncio.ensure_future(staged.save())
                    stopped = await self._until_done(saving)
                    staged.saved = saving.exception() is None and saving.result() is None
                    if stopped is not None:  # nothing is sent any more
                        if staged.saved:
                            await self._to_the_end(staged.undo())
                        raise stopped
                    blocked = saving.result()
                    if blocked:
                        return sent, blocked
                # Switching the bot off cancels this reply, but never cuts a radio
                # command in half. A send still waiting for the radio lock is
                # refused by GatedRadio instead. Either way the reply first learns
                # what became of the part, so that what it took (a rate slot, an
                # AI question, coins) is kept or given back by that.
                task = asyncio.ensure_future(self.send(ctx, part))
                self._send_tasks.add(task)
                task.add_done_callback(self._send_done)
                stopped = await self._until_done(task)
                if res is not None and sent == 0 and not _refused_send(task):
                    res.attempted = True  # it went out, or may have
                    if res.answered:
                        res.llm_day = None  # so the ask stays counted
                try:
                    task.result()
                except (SendBlocked, NotSent) as exc:
                    # It ended before the radio sent anything: as if never played.
                    if staged is not None and staged.saved:
                        await self._to_the_end(staged.undo())
                    if isinstance(exc, SendBlocked):
                        return sent, (exc.decision, exc.reason)
                    if res is not None and res.outside:
                        # The radio was lost while the answer was made, or refused the
                        # region. The sites and the AI service were asked, so the limits on
                        # asking them still count it.
                        res.attempted = True
                        if res.answered:
                            res.llm_day = None
                    logger.warning("Othex bot reply not sent: %s", exc.detail)
                    return sent, None
                except Exception as exc:  # noqa: BLE001
                    detail = getattr(exc, "detail", None) or type(exc).__name__
                    logger.warning("Othex bot send failed: %s", detail)
                    self._last_tx = self.clock()
                    if sent == 0:  # the radio may have sent it anyway
                        self._note_reply_tx(ctx, self.clock())
                    return sent, None
                else:
                    self._last_tx = self.clock()
                    if sent == 0:
                        self._note_reply_tx(ctx, self.clock())
                        if res is not None and res.asked is not None:
                            self._remember(ctx, *res.asked)
                    sent += 1
                finally:
                    if stopped is not None:
                        raise stopped
        finally:
            self._send_lock.release()
        return sent, None

    @staticmethod
    async def _until_done(task: asyncio.Task) -> asyncio.CancelledError | None:
        """Wait for ``task`` to end, however it ends. A cancellation of the waiting reply
        does not cut the wait short; it is returned, to be raised afterwards."""
        stopped = None
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError as exc:
                stopped = exc
        return stopped

    async def _to_the_end(self, work: Awaitable[Any]) -> Any:
        """Do ``work`` as a whole, however often the reply is cancelled meanwhile: what it
        gives back (coins, an AI question, a rate slot) is never given back halfway."""
        task = asyncio.ensure_future(work)
        stopped = await self._until_done(task)
        if stopped is None:
            return task.result()
        if not task.cancelled() and task.exception() is not None:
            logger.warning("Othex bot clean-up failed: %s", type(task.exception()).__name__)
        raise stopped

    def _send_done(self, task: asyncio.Task) -> None:
        self._send_tasks.discard(task)
        if not task.cancelled():
            task.exception()  # retrieved here; the awaiting reply logs it if still waiting

    # ---- core send --------------------------------------------------
    def _part_blocked(self, ctx: Context, text: str) -> tuple[str, str] | None:
        """The gate for one part: also refused when the radio got a longer name after the
        reply was split, because the end of the text would be cut off."""
        blocked = self.gate_now(ctx)
        if blocked:
            return blocked
        pre = prefix_bytes(self.radio_name(), is_channel=not ctx.is_dm)
        if blen(text) + pre > MAX_PAYLOAD_BYTES:
            return (policy.DISABLED, "the reply no longer fits behind the radio's new name")
        return None

    async def _core_send(self, ctx: Context, text: str) -> None:
        """Send one part through the core app's send services (not its HTTP routes).

        The services take the radio manager, the DM retry scheduler and the
        retry sleep as parameters, so the bot passes a :class:`GatedRadio`, a
        tracked scheduler and a sleep that re-checks authorization: the core app's
        own DM retries and channel echo resend obey the same gate.

        :class:`NotSent` when it fails before the radio got anything to transmit (it is not
        connected, still starting, the chat is gone).
        """
        from app.services.radio_runtime import radio_runtime

        radio = GatedRadio(radio_runtime, lambda: self._part_blocked(ctx, text))
        try:
            await self._send_with(radio, ctx, text)
        except SendBlocked:
            raise
        except Exception as exc:
            if radio.tried:
                raise
            raise NotSent(str(getattr(exc, "detail", None) or type(exc).__name__)) from exc

    async def _send_with(self, radio: GatedRadio, ctx: Context, text: str) -> None:
        from fastapi import HTTPException

        from app.event_handlers import track_pending_ack
        from app.othex.radios import manager as radios
        from app.repository import (
            AmbiguousPublicKeyPrefixError,
            ChannelRepository,
            ContactRepository,
            MessageRepository,
        )
        from app.services.message_send import (
            SCOPE_UNSET,
            send_channel_message_to_channel,
            send_direct_message_to_contact,
        )
        from app.websocket import broadcast_error, broadcast_event

        radio.require_connected()
        self._sending.add(radio)
        if ctx.is_dm:
            try:
                contact = await ContactRepository.get_by_key_or_prefix(ctx.sender_key or "")
            except AmbiguousPublicKeyPrefixError:
                contact = None
            if contact is None or len(contact.public_key) < 64:
                raise HTTPException(status_code=404, detail="contact with a full key not found")
            await send_direct_message_to_contact(
                contact=contact,
                othex_contact=lambda: radios.contact_now(contact, radios.primary_id),
                text=text,
                radio_manager=radio,
                broadcast_fn=broadcast_event,
                track_pending_ack_fn=track_pending_ack,
                now_fn=time.time,
                retry_task_scheduler=self._schedule_retry,
                retry_sleep_fn=self._gated_sleep(ctx),
                message_repository=MessageRepository,
                contact_repository=ContactRepository,
            )
            return
        channel_key = (ctx.channel_key or "").upper()
        channel = await ChannelRepository.get_by_key(channel_key)
        if channel is None:
            raise HTTPException(status_code=404, detail="channel not found")
        await send_channel_message_to_channel(
            channel=channel,
            channel_key_upper=channel_key,
            key_bytes=bytes.fromhex(channel_key),
            text=text,
            radio_manager=radio,
            broadcast_fn=broadcast_event,
            error_broadcast_fn=broadcast_error,
            now_fn=time.time,
            temp_radio_slot=0,
            flood_scope_override=SCOPE_UNSET,
            message_repository=MessageRepository,
        )

    def _schedule_retry(self, coro: Any) -> asyncio.Task:
        """The core app's DM retry scheduler for bot sends: tracked so it can be cancelled."""
        task = asyncio.create_task(coro)
        self._retry_tasks.add(task)
        task.add_done_callback(self._retry_done)
        return task

    def _retry_done(self, task: asyncio.Task) -> None:
        self._retry_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if isinstance(exc, SendBlocked):
            logger.info("Othex bot DM retry stopped: %s", exc.reason)
        elif exc is not None:
            logger.warning("Othex bot DM retry failed: %s", type(exc).__name__)

    def _gated_sleep(self, ctx: Context) -> Callable[[float], Awaitable[None]]:
        """The core app's DM retry sleep: after each wait, stop unless still authorized."""

        async def sleep_then_check(seconds: float) -> None:
            await self.sleep(seconds)
            blocked = self.gate_now(ctx)
            if blocked:
                raise SendBlocked(*blocked)

        return sleep_then_check

    # ---- test console ---------------------------------------------------
    async def test_model(self, model: str) -> dict:
        """One small LLM call with ``model`` (saved or not), for "Test model".

        Never transmits and takes nothing from the ask quotas; the tokens it
        uses are added to today's totals. Returns OK or the provider's own
        error message (a 403 permission error, an unknown model...).
        """
        s = await self.get_settings()
        model = " ".join((model or "").split()) or s.llm.model
        result: LlmResult = await self.llm.ask(
            "Reply with the single word OK.",
            system="You are a connection check. Reply with the single word OK.",
            base_url=llm_base_url(),
            model=model,
            key_file=key_file_path(),
            max_tokens=max(s.llm.max_tokens, 64),
            timeout=s.llm.timeout_seconds,
            disable_thinking=s.llm.disable_thinking,
        )
        if result.tokens_in or result.tokens_out:
            cost = (
                result.tokens_in * s.llm.price_in_per_m + result.tokens_out * s.llm.price_out_per_m
            ) / 1_000_000
            await store.add_daily(
                self.day(s),
                tokens_in=result.tokens_in,
                tokens_out=result.tokens_out,
                cost=cost,
            )
        if result.ok:
            message = "OK"
        else:
            message = result.error + (f": {result.detail}" if result.detail else "")
        return {
            "model": model,
            "ok": result.ok,
            "message": message,
            "reply": result.text[:80] if result.ok else "",
            "tokens_in": result.tokens_in,
            "tokens_out": result.tokens_out,
        }

    async def dry_run(
        self, ctx: Context, *, use_llm: bool, settings: BotSettings | None = None
    ) -> dict:
        """What the bot WOULD do. Never transmits, never reserves rate slots.

        ``settings`` runs the decision against unsaved (draft) settings from
        the page instead of the saved ones; nothing is saved or sent either way.
        A real LLM call (use_llm, opt-in per run) is counted in today's totals
        and obeys the global LLM daily cap; it is not made when the decision is
        rate-limited.
        """
        saved = await self.get_settings()
        s = settings if settings is not None else saved
        cmd = self.command_for(ctx, s)
        if cmd is None:
            outcome = Outcome(policy.IGNORED, "not a bot command")
            return _outcome_dict(outcome, would_transmit=False)
        ask_on = s.commands.get("ask", False)
        llm_note = ""
        # Holds only the LLM reservation (a dry run takes no rate slot).
        res = _Reservation(at=0.0)
        try:
            async with self._decide_lock:
                outcome = await self.decide(s, ctx, cmd, dry_run=True)
                if use_llm and cmd.name == "ask" and cmd.arg and ask_on and not cmd.direct:
                    # A real LLM call is paid for: it is authorized and counted
                    # against the SAVED daily cap and accounting day, never
                    # against unsaved draft limits or time zone.
                    day = self.day(saved)
                    if outcome.decision == policy.RATE_LIMITED:
                        llm_note = f"(the LLM was not called: {outcome.reason})"
                    elif (
                        await store.llm_calls_on(day, store.GLOBAL) >= saved.limits.llm_global_daily
                    ):
                        llm_note = "(the LLM was not called: LLM daily cap (global))"
                    else:
                        await self._take_llm(day, ctx, res, test=True)
            reply, meta, note = await self._build(
                s,
                ctx,
                cmd,
                use_llm=res.llm_day is not None,
                test=True,
                llm_day=res.llm_day,
                res=res,
            )
        finally:
            await self._to_the_end(self._settle(ctx, res, test=True))
        if note:
            outcome.note = note
        if llm_note:
            reply = llm_note
        elif use_llm and cmd.name == "ask" and not ask_on:
            reply = "(ask is switched off; turn it on to call the LLM)"
        parts, pre = self._split(ctx, reply, s)
        outcome.reply, outcome.parts, outcome.prefix_bytes, outcome.llm = reply, parts, pre, meta
        where = "draft settings" if settings is not None else "test console"
        self._log(ctx, outcome, test=True, note=f"{where}, not sent")
        result = _outcome_dict(outcome, would_transmit=False)
        result["config"] = "draft" if settings is not None else "saved"
        return result


def _outcome_dict(outcome: Outcome, *, would_transmit: bool) -> dict:
    return {
        "decision": outcome.decision,
        "reason": outcome.reason,
        "command": outcome.command,
        "reply": outcome.reply,
        "parts": [{"text": p, "bytes": blen(p)} for p in outcome.parts],
        "prefix_bytes": outcome.prefix_bytes,
        "llm": outcome.llm,
        "would_transmit": would_transmit,
        "rule": outcome.rule,
        "limit": outcome.limit,
        "note": outcome.note,
    }


async def _own_radios() -> list[dict]:
    """The profile's other radios (not the bot's own), online or not."""
    from app.othex import radio_store

    try:
        rows = await radio_store.list_radios()
    except Exception:  # noqa: BLE001
        logger.debug("Othex bot could not read the list of radios")
        return []
    main = {(r["pubkey"] or "").lower() for r in rows if r["is_primary"]}
    return [
        {"id": r["id"], "pubkey": r["pubkey"].lower(), "name": r["name"]}
        for r in rows
        if not r["is_primary"] and r["pubkey"] and r["pubkey"].lower() not in main
    ]


def _still_own(radio_id: int, pubkey: str | None) -> bool:
    from app.othex import radio_store

    return radio_store.still_own(radio_id, pubkey)


async def _heard_paths(message_id: int) -> list[dict]:
    """How the bot's own radio heard a message that another of the user's radios sent."""
    from app.othex import radio_store

    try:
        rows = (await radio_store.heard_for_messages([message_id]))[message_id]
    except Exception:  # noqa: BLE001
        return []
    return [r for r in rows if r["is_primary"] and r["kind"] != "sent"]


def _same_name(a: str | None, b: str | None) -> bool:
    return bool(a and b and a.strip().casefold() == b.strip().casefold())


def _strip_sender(data: dict) -> str:
    text = data.get("text") or ""
    if data.get("type") == "CHAN":
        name = data.get("sender_name")
        if name and text.startswith(f"{name}: "):
            return text[len(name) + 2 :]
    return text


def is_room_post(data: dict, contact: Any = None) -> bool:
    """Is this PRIV message a room-server post (not a private DM to us)?

    The core app stores room posts as PRIV messages in the room's conversation and
    marks them (app/services/dm_ingest.py, app/event_handlers.py): ``txt_type``
    2 (signed), ``signature`` holding the author's key prefix, and
    ``sender_key`` set to the author instead of the conversation key. The room
    contact itself has type 3 (room). Any one of these marks it as a room post.
    """
    if data.get("txt_type") == 2 or data.get("signature"):
        return True
    conversation = (data.get("conversation_key") or "").lower()
    sender = (data.get("sender_key") or "").lower()
    if (
        conversation
        and sender
        and not (conversation.startswith(sender) or sender.startswith(conversation))
    ):
        return True
    if contact is not None:
        from app.models import CONTACT_TYPE_ROOM

        return getattr(contact, "type", None) == CONTACT_TYPE_ROOM
    return False


async def context_from_message(data: dict) -> Context | None:
    msg_type = data.get("type")
    conversation_key = data.get("conversation_key") or ""
    if msg_type == "PRIV":
        sender_key = (data.get("sender_key") or conversation_key or "").lower() or None
        sender_name = data.get("sender_name")
        contact = None
        if conversation_key:
            try:
                from app.repository import ContactRepository

                contact = await ContactRepository.get_by_key(conversation_key)
            except Exception:  # noqa: BLE001
                contact = None
        if sender_name is None and contact is not None:
            sender_name = contact.name
        return Context(
            text=_strip_sender(data),
            is_dm=True,
            sender_name=sender_name,
            sender_key=sender_key,
            channel_key=None,
            channel_name=None,
            paths=data.get("paths"),
            sender_timestamp=data.get("sender_timestamp"),
            received_at=data.get("received_at"),
            room_post=is_room_post(data, contact),
        )
    if msg_type == "CHAN":
        channel_name = data.get("channel_name")
        if channel_name is None and conversation_key:
            try:
                from app.repository import ChannelRepository

                channel = await ChannelRepository.get_by_key(conversation_key)
                channel_name = channel.name if channel else None
            except Exception:  # noqa: BLE001
                channel_name = None
        sender_key = data.get("sender_key")
        return Context(
            text=_strip_sender(data),
            is_dm=False,
            sender_name=data.get("sender_name"),
            sender_key=sender_key.lower() if sender_key else None,
            channel_key=conversation_key.upper() or None,
            channel_name=channel_name,
            paths=data.get("paths"),
            sender_timestamp=data.get("sender_timestamp"),
            received_at=data.get("received_at"),
        )
    return None


engine = BotEngine()


def _keep_old_labels(current: BotSettings, new: BotSettings) -> BotSettings:
    """Remember every label the bot has replied under, so its replies under an
    old label (heard back, or from a copy of it) are still never commands."""
    keep = [*current.old_labels, *new.old_labels]
    if current.label.lower() != new.label.lower():
        keep.append(current.label)
    keep = [x for x in keep if x.lower() != new.label.lower()]
    if keep == new.old_labels:
        return new
    return new.model_copy(update={"old_labels": BotSettings(old_labels=keep).old_labels})
