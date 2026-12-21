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
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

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
from app.othex.bot.llm import LlmClient, LlmResult, clean_answer, system_prompt
from app.othex.bot.lookup import TOOLS, Lookups, clean_text, is_clock_question, is_follow_up
from app.othex.bot.meshinfo import MeshInfo
from app.othex.bot.policy import Context
from app.othex.bot.split import MAX_PAYLOAD_BYTES, blen, cap_answer, prefix_bytes
from app.othex.bot.weather import WeatherClient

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


class SendBlocked(Exception):
    """Authorization failed right before a transmission."""

    def __init__(self, decision: str, reason: str) -> None:
        super().__init__(reason)
        self.decision = decision
        self.reason = reason


class GatedRadio:
    """Stand-in for the core app's radio manager, used for bot sends only.

    The core app's send services take the radio manager as a parameter and pass it
    on to their own DM retry task and channel echo-watchdog resend. Every radio
    operation through this wrapper re-runs the bot's authorization once the
    radio lock is held, right before anything is transmitted, so a send that
    waited for the lock, a DM retry or an echo resend stops as soon as the bot
    is switched off, the sender is banned, the command is turned off, and so on.
    """

    def __init__(self, inner: Any, check: Callable[[], tuple[str, str] | None]) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_check", check)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._inner, name, value)

    @asynccontextmanager
    async def radio_operation(self, name: str, *args: Any, **kwargs: Any):
        async with self._inner.radio_operation(name, *args, **kwargs) as mc:
            blocked = self._check()
            if blocked:
                raise SendBlocked(*blocked)
            yield _GatedMeshCore(mc, self._check)


class _GatedMeshCore:
    """The radio handle inside a bot radio operation.

    The core app awaits contact loading, timestamp allocation, channel setup and
    database writes between taking the radio and sending, so every command
    that puts something on the air (``send*``) checks the gate once more right
    before it runs. A refusal raises :class:`SendBlocked` before anything is
    transmitted; the core app's own error path then drops the stored outgoing row
    and releases the timestamp, so the archive stays consistent.
    """

    def __init__(self, inner: Any, check: Callable[[], tuple[str, str] | None]) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_check", check)

    def __getattr__(self, name: str) -> Any:
        if name == "commands":
            return _GatedCommands(self._inner.commands, self._check)
        return getattr(self._inner, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._inner, name, value)


class _GatedCommands:
    def __init__(self, inner: Any, check: Callable[[], tuple[str, str] | None]) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_check", check)

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if not name.startswith("send") or not callable(attr):
            return attr
        check = self._check

        async def gated(*args: Any, **kwargs: Any) -> Any:
            blocked = check()
            if blocked:
                raise SendBlocked(*blocked)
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

        if not readonly.protect_enabled():
            return None
        slots = chanradio._main_slot_map()
    except Exception:  # noqa: BLE001
        return None
    if not slots:
        return None  # slots not read yet; the send guard still refuses
    if ctx.channel_key.upper() in slots:
        return None
    return "channel is not on the radio (protected radio: use Put on radio)"


def _radio_name() -> str | None:
    try:
        from app.services.radio_runtime import radio_runtime

        mc = radio_runtime.meshcore
        info = getattr(mc, "self_info", None) if mc is not None else None
        name = info.get("name") if isinstance(info, dict) else None
        return name or None
    except Exception:  # noqa: BLE001
        return None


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
    prev: tuple[float | None, float | None, float | None]
    llm_day: str | None = None  # set while an LLM call is reserved but not settled
    llm_pending: asyncio.Future | None = None  # reservation write still running
    queued: bool = False  # holds a cooldown-queue place
    attempted: bool = False  # a part reached the radio's send command
    # The LLM failed but a lookup result is the answer: the call stays
    # counted only if that answer is actually sent (see _answer).
    fallback: bool = False
    # A game's change, saved right before the first part goes out (see
    # registry.Staged); the games lock is held until _settle.
    staged: registry.Staged | None = None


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
        self.radio_hardware: Callable[[], str] = _radio_hardware
        self.protected_block: Callable[[Context], str | None] = _protected_block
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
        if not new.enabled:
            self.cancel_outstanding()
        return new

    def cancel_outstanding(self) -> int:
        """Cancel queued or in-progress replies and pending bot DM retries.

        A part that already holds the radio is not cut off mid-command (its
        send runs shielded, so the archive stays consistent); a part still
        waiting for the radio is stopped by the gate in :class:`GatedRadio`.
        The core app's channel echo watchdog cannot be cancelled from here; its
        resend goes through :class:`GatedRadio` too, so it is refused.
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
            if data.get("outgoing"):
                return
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
                return
            command = parse_command(text, is_dm=is_dm, labels=labels, names=names)
            if (
                command is None
                and self.settings is not None
                and not (is_dm and self._first_contact_maybe())
            ):
                return
            # Before the saved settings are loaded (right after a restart) a
            # custom label is not known yet: the handler loads them and parses
            # again with the real labels.
            secondary = SECONDARY_RX.get()
            task = asyncio.create_task(self._handle_safe(data, secondary))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        except Exception:  # noqa: BLE001
            logger.exception("Othex bot hook failed")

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
        return await self.process(ctx)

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
                'radio name has ": " or brackets: channel replies are off until it is renamed',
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
            self.rate.release(ctx, res.at, res.prev)
        pending, res.llm_pending = res.llm_pending, None
        if pending is not None:
            day, res.llm_day = res.llm_day, None
            if not pending.done():
                # Cancelled while the reservation was being written: give it
                # back once the write has finished.
                pending.add_done_callback(lambda f: self._refund_after(f, day, ctx, test))
            elif not pending.cancelled() and pending.exception() is None:
                res.llm_day = day
        if res.llm_day is not None:  # reserved but the LLM was never called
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

        Once the LLM has answered (or failed softly), this owns the reservation:
        it adds the tokens or gives the call back. If the call raises or is
        cancelled, ``res`` still holds it and the caller gives it back.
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
        look = self.lookups.session(mesh=self.mesh, here=self.radio_location(), now=self.wall())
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
        result: LlmResult = await self.llm.ask(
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
        )
        if res is not None:
            res.llm_day = None
        cost = (
            result.tokens_in * s.llm.price_in_per_m + result.tokens_out * s.llm.price_out_per_m
        ) / 1_000_000
        meta = {
            "ok": result.ok,
            "error": result.error,
            "tokens_in": result.tokens_in,
            "tokens_out": result.tokens_out,
            "cost": round(cost, 6),
        }
        if result.ok or result.tokens_in or result.tokens_out:
            await store.add_daily(
                day,
                tokens_in=result.tokens_in,
                tokens_out=result.tokens_out,
                cost=cost,
            )
        meta["lookup"] = list(look.used)
        if getattr(result, "tools_rejected", False):
            meta["tools"] = "rejected"
        best = "" if result.ok else look.best()
        # The ask quota counts answers: a failed call (billed tokens or not,
        # an unfinished thinking block included) is given back unless a lookup
        # answer goes out in its place. Billed tokens are in the daily totals.
        unused = not result.ok
        if unused and best and res is not None and not test:
            # The model used nothing, but a lookup answer goes out instead:
            # the ask stays counted once that answer is sent, and is given
            # back by _settle if it is not (see _answer).
            res.llm_day, res.fallback = day, True
        elif unused:
            # Nothing was used (no key, timeout, HTTP error, bad answer) and
            # nothing else is sent in its place: give it back.
            await self._reserve_llm(day, ctx, test=test, n=-1)
        if not result.ok:
            logger.info("Othex bot ask failed softly: %s", result.error)
            if not best:
                return self._busy(s, ctx), meta
            # The model failed: the best lookup result (a score, a price, the
            # top snippet) is still an answer.
            meta["fallback"] = "lookup"
            answer = self._cap_answer(s, ctx, clean_answer(clean_text(best, 600)))
            if not test:
                self._remember(ctx, question, answer)
            return answer, meta
        text = clean_answer(result.text)
        if text != " ".join(result.text.split()):
            meta["cleaned"] = True
        answer = self._cap_answer(s, ctx, text)
        if answer != " ".join(text.split()):
            meta["trimmed"] = True
        if history:
            meta["follow_up"] = True
        if not test:
            self._remember(ctx, question, answer)
        return answer, meta

    async def _direct(
        self, s: BotSettings, ctx: Context, cmd: Command, *, test: bool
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
            look = self.lookups.session(mesh=self.mesh, here=self.radio_location(), now=self.wall())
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
        if not test:
            self._remember(ctx, cmd.arg, answer)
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
        if ctx.secondary_radio is not None:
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
        if not ctx.is_dm and _same_name(ctx.sender_name, self.radio_name()):
            outcome = Outcome(policy.IGNORED, "sent under the bot's own radio name", cmd.name)
            self._log(ctx, outcome)
            return outcome
        s = await self.get_settings()
        res: _Reservation | None = None
        day = self.day(s)
        try:
            # One lock around decide + reserve: concurrent messages cannot all
            # pass the rate check or the LLM caps before the first one takes
            # its slot.
            async with self._decide_lock:
                outcome = await self.decide(s, ctx, cmd, dry_run=False)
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
                res = _Reservation(at=at, prev=self.rate.snapshot(ctx))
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
                    "bot switched off before sending",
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
            if res is not None:
                await self._settle(ctx, res, test=False)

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
        if res.fallback and sent:
            # A lookup answer stood in for the failed model and went out: the
            # ask stays counted (otherwise _settle gives it back).
            res.llm_day, res.fallback = None, False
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

    def gate_now(self, ctx: Context) -> tuple[str, str] | None:
        """Full authorization with the CURRENT settings, right before a transmission.

        Same rules as :meth:`decide` (switches, read-only, command on,
        conversation on, ban list, allow-lists, quiet hours) but takes no rate
        slot. Runs before each part, once the radio lock is held, and before
        each core DM retry or echo resend of a bot reply.
        """
        s = self.settings
        if self.bots_disabled():
            return (policy.DISABLED, "bots turned off before sending")
        if s is None or not s.enabled:
            return (policy.DISABLED, "master switch turned off before sending")
        if ctx.greeting and not s.onboarding.first_contact:
            return (policy.DISABLED, "greeting new people turned off before sending")
        if self.read_only():
            return (policy.READ_ONLY, "radio is read-only (listen only)")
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
        fallback_day: str | None = None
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
                    blocked = await staged.save()
                    if blocked:
                        return sent, blocked
                    staged.saved = True
                # Shielded: switching the bot off cancels this reply, but never
                # cuts a radio command in half. A send still waiting for the
                # radio lock is refused by GatedRadio instead.
                if res is not None:
                    res.attempted = True
                    if res.fallback and sent == 0:
                        # From here the lookup answer may go out, so it stays
                        # counted even if the reply is cancelled mid-send;
                        # a refusal before anything was sent undoes this.
                        fallback_day, res.llm_day, res.fallback = res.llm_day, None, False
                task = asyncio.ensure_future(self.send(ctx, part))
                self._send_tasks.add(task)
                task.add_done_callback(self._send_done)
                try:
                    await asyncio.shield(task)
                except SendBlocked as exc:
                    # Refused before the radio sent anything.
                    if res is not None and sent == 0:
                        res.attempted = False
                        if fallback_day is not None:
                            res.llm_day, res.fallback = fallback_day, True
                        if staged is not None and staged.saved:
                            await staged.undo()  # the radio refused it: as if never played
                    return sent, (exc.decision, exc.reason)
                except Exception as exc:  # noqa: BLE001
                    detail = getattr(exc, "detail", None) or type(exc).__name__
                    logger.warning("Othex bot send failed: %s", detail)
                    self._last_tx = self.clock()
                    if sent == 0:  # the radio may have sent it anyway
                        self._note_reply_tx(ctx, self.clock())
                    return sent, None
                self._last_tx = self.clock()
                if sent == 0:
                    self._note_reply_tx(ctx, self.clock())
                sent += 1
        finally:
            self._send_lock.release()
        return sent, None

    def _send_done(self, task: asyncio.Task) -> None:
        self._send_tasks.discard(task)
        if not task.cancelled():
            task.exception()  # retrieved here; the awaiting reply logs it if still waiting

    # ---- core send --------------------------------------------------
    async def _core_send(self, ctx: Context, text: str) -> None:
        """Send one part through the core app's send services (not its HTTP routes).

        The services take the radio manager, the DM retry scheduler and the
        retry sleep as parameters, so the bot passes a :class:`GatedRadio`, a
        tracked scheduler and a sleep that re-checks authorization: the core app's
        own DM retries and channel echo resend obey the same gate.
        """
        from fastapi import HTTPException

        from app.event_handlers import track_pending_ack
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
        from app.services.radio_runtime import radio_runtime
        from app.websocket import broadcast_error, broadcast_event

        radio_runtime.require_connected()
        radio = GatedRadio(radio_runtime, lambda: self.gate_now(ctx))
        if ctx.is_dm:
            try:
                contact = await ContactRepository.get_by_key_or_prefix(ctx.sender_key or "")
            except AmbiguousPublicKeyPrefixError:
                contact = None
            if contact is None or len(contact.public_key) < 64:
                raise HTTPException(status_code=404, detail="contact with a full key not found")
            await send_direct_message_to_contact(
                contact=contact,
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
        res = _Reservation(at=0.0, prev=(None, None, None))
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
            await self._settle(ctx, res, test=True)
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
