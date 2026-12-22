"""Access rules, quiet hours and rate limits for the Othex bot.

Rate limits follow meshcore-bot's order: global gap between replies, per-user
gap, per-channel gap, bot transmit spacing (+ tx delay, applied by the send
worker), a short cooldown queue for replies that are about to clear the global
gap, then the per-user and global daily LLM caps.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, tzinfo
from datetime import time as dtime

from app.othex.bot.config import BotSettings

# Decisions shown in the live log.
REPLIED = "replied"
QUEUED = "queued"
RATE_LIMITED = "rate-limited"
BANNED = "banned"
QUIET = "quiet"
DISABLED = "disabled"
READ_ONLY = "read-only"
DENIED = "denied"
STALE = "stale"
ERROR = "error"
IGNORED = "ignored"  # room-server posts, DMs only a secondary radio received

MAX_QUEUED = 3


@dataclass
class Context:
    """Who sent what, where."""

    text: str
    is_dm: bool
    sender_name: str | None
    sender_key: str | None  # lowercase hex, may be None on channels
    channel_key: str | None  # uppercase hex for channels
    channel_name: str | None
    paths: list | None = None
    sender_timestamp: int | None = None
    received_at: int | None = None
    # A room-server post (signed, relayed by a room): never answered by DM.
    room_post: bool = False
    # Set when only a secondary radio's own identity received this DM.
    secondary_radio: int | None = None
    # The user's own other radio that sent this (its id in "My radios").
    own_radio: int | None = None
    # Internal command for a message that is not typed as one (the first-contact
    # welcome answers a plain DM as "help"). The send gate uses this, too.
    command: str | None = None
    # A first-contact welcome (a plain DM answered as "help"): every send gate
    # also requires "Greet new people" to still be on.
    greeting: bool = False
    # Why its reply stays unsent: something it needs was switched off while it waited.
    refused: tuple[str, str] | None = None

    @property
    def user_id(self) -> str:
        if self.sender_key:
            return f"key:{self.sender_key.lower()}"
        return f"name:{(self.sender_name or '?').strip().lower()}"


def _key_match(key: str | None, entries: list[str]) -> bool:
    if not key:
        return False
    key = key.lower()
    return any(key.startswith(entry) for entry in entries if entry)


def is_admin(s: BotSettings, ctx: Context) -> bool:
    """Key-based admin rights apply to direct messages only.

    A DM is encrypted to our key by the sender's key, so its sender key is
    authenticated. A channel sender's key is only inferred by the core app from a
    matching contact name, which anyone can copy, so channel senders never get
    admin rights (only the weak name rules apply to them).
    """
    key = (ctx.sender_key or "").lower()
    # Exact full-key match only (admins are stored as full 64-hex keys).
    return ctx.is_dm and len(key) == 64 and key in s.admins


def is_banned(s: BotSettings, ctx: Context) -> bool:
    if is_admin(s, ctx):
        return False
    if _key_match(ctx.sender_key, s.ban_keys):
        return True
    name = (ctx.sender_name or "").strip().lower()
    return bool(name) and any(name.startswith(p.lower()) for p in s.ban_names)


def is_private_channel(s: BotSettings, channel_key: str | None) -> bool:
    key = s.private_channel.key_hex
    return bool(key and channel_key and channel_key.upper() == key.upper())


def channel_enabled(s: BotSettings, channel_key: str | None) -> bool:
    if not channel_key:
        return False
    rule = s.channels.get(channel_key.upper())
    return bool(rule and rule.enabled)


def where_enabled(s: BotSettings, ctx: Context) -> tuple[bool, str]:
    """Is the bot switched on for this conversation?"""
    if ctx.is_dm and ctx.own_radio is not None:
        return (True, "")  # the user's own radios reach the bot with DMs off, too
    if ctx.is_dm:
        return (s.dm_enabled, "" if s.dm_enabled else "direct messages are off")
    if channel_enabled(s, ctx.channel_key):
        return (True, "")
    return (False, "channel not enabled")


def access(s: BotSettings, ctx: Context) -> tuple[bool, str]:
    """Allow-list rules (after the ban list)."""
    if is_admin(s, ctx):
        return (True, "admin")
    if ctx.is_dm and ctx.own_radio is not None:
        return (True, "one of your own radios")
    if ctx.is_dm:
        if s.dm_open:
            return (True, "open DMs")
        if _key_match(ctx.sender_key, s.dm_allow):
            return (True, "DM allow-list")
        return (False, "sender not on the DM allow-list")
    if is_private_channel(s, ctx.channel_key):
        return (True, "private bot channel")
    if s.name_allow_enabled:
        name = (ctx.sender_name or "").strip().lower()
        if name and name in {n.lower() for n in s.name_allow}:
            return (True, "name allow-list (weak)")
        return (False, "sender name not on the allow-list")
    return (True, "enabled channel")


def paused_reason(s: BotSettings, wall: float) -> str:
    """Why an admin pause or mute is holding the bot, or "" when it is not."""
    if not s.paused:
        return ""
    if not s.paused_until:
        return "paused by an admin (!on resumes)"
    if wall < s.paused_until:
        return "muted by an admin"
    return ""


def _parse_hhmm(value: str) -> dtime:
    hh, mm = value.split(":")
    return dtime(int(hh), int(mm))


def in_quiet_hours(s: BotSettings, now_local: datetime) -> bool:
    if not s.quiet.enabled:
        return False
    start = _parse_hhmm(s.quiet.start)
    end = _parse_hhmm(s.quiet.end)
    t = now_local.time().replace(second=0, microsecond=0)
    if start == end:
        return False
    if start < end:
        return start <= t < end
    return t >= start or t < end  # window wraps midnight


def next_quiet_change(s: BotSettings, wall: float) -> tuple[float, bool] | None:
    """(epoch seconds of the next quiet-hours edge, quiet after it), or None if off."""
    if not s.quiet.enabled or s.quiet.start == s.quiet.end:
        return None
    from datetime import timedelta

    now = local_now(s, wall)
    best: tuple[datetime, bool] | None = None
    for hhmm, quiet_after in ((s.quiet.start, True), (s.quiet.end, False)):
        t = _parse_hhmm(hhmm)
        for add in (0, 1):
            day = (now + timedelta(days=add)).date()
            edge = now.replace(
                year=day.year,
                month=day.month,
                day=day.day,
                hour=t.hour,
                minute=t.minute,
                second=0,
                microsecond=0,
            )
            if edge > now:
                if best is None or edge < best[0]:
                    best = (edge, quiet_after)
                break
    if best is None:
        return None
    return best[0].timestamp(), best[1]


def local_now(s: BotSettings, wall: float) -> datetime:
    tz: tzinfo | None = None
    if s.timezone:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(s.timezone)
    if tz is None:
        return datetime.fromtimestamp(wall).astimezone()
    return datetime.fromtimestamp(wall, tz)


@dataclass
class RateVerdict:
    decision: str  # REPLIED, QUEUED or RATE_LIMITED
    reason: str = ""
    wait: float = 0.0  # seconds until a queued reply may go


class RateState:
    """In-memory reply timestamps (monotonic seconds).

    The global gap is kept as a list of reserved reply times, not one "last"
    time: a reply queued on one channel (by that channel's own gap) holds only
    its own slot, so another channel's reply fits in before it, as long as it
    keeps the global gap to every reserved slot.
    """

    def __init__(self) -> None:
        # Sorted reply times. All of them are kept for a while, not only the last: when a
        # reply is given back, the gaps count from whichever others are left.
        self.global_slots: list[float] = []
        self.user_slots: dict[str, list[float]] = {}
        self.channel_slots: dict[str, list[float]] = {}
        self.queued_users: set[str] = set()
        # Built replies waiting for their send-time gap (see the engine's
        # _acquire_send_slot): they share the MAX_QUEUED bound with the
        # admission queue, so the two waits together stay bounded.
        self.send_waiting = 0

    @property
    def last_global(self) -> float | None:
        """The latest reserved reply time (None: no reply yet)."""
        return self.global_slots[-1] if self.global_slots else None

    @last_global.setter
    def last_global(self, value: float | None) -> None:
        self.global_slots = [] if value is None else [value]

    def _global_time(self, start: float, gap: float) -> float:
        """The earliest time at or after ``start`` that keeps ``gap`` to every
        reserved reply."""
        t = start
        for r in self.global_slots:
            if t <= r - gap:
                break
            if t < r + gap:
                t = r + gap
        return t

    def check(self, s: BotSettings, ctx: Context, now: float, *, admin: bool) -> RateVerdict:
        lim = s.limits
        channel_wait = 0.0
        gap = 0.0
        if not admin:
            theirs = self.user_slots.get(ctx.user_id)
            if theirs and now - theirs[-1] < lim.per_user_seconds:
                return RateVerdict(RATE_LIMITED, f"per-user limit ({lim.per_user_seconds:g} s)")
            if ctx.channel_key and not ctx.is_dm:
                rule = s.channels.get(ctx.channel_key.upper())
                gap = (
                    rule.limit_seconds
                    if rule and rule.limit_seconds is not None
                    else lim.per_channel_seconds
                )
                here = self.channel_slots.get(ctx.channel_key.upper())
                if here:
                    channel_wait = here[-1] + gap - now
        # A channel gap queues like the global one (two people asking seconds
        # apart both get a reply), within the same queue limits. Only this
        # channel's own gap and the global gap to each reserved reply count:
        # another channel's queued reply never delays this one by its gap.
        start = now + max(0.0, channel_wait)
        wait = self._global_time(start, lim.global_seconds) - now
        global_wait = wait if wait > max(0.0, channel_wait) else 0.0
        if wait > 0:
            if (
                wait <= lim.cooldown_queue_seconds
                and len(self.queued_users) + self.send_waiting < MAX_QUEUED
                and ctx.user_id not in self.queued_users
            ):
                return RateVerdict(QUEUED, f"queued {wait:.1f} s", wait=wait)
            if channel_wait >= global_wait:
                return RateVerdict(RATE_LIMITED, f"per-channel limit ({gap:g} s)")
            return RateVerdict(RATE_LIMITED, f"global limit ({lim.global_seconds:g} s)")
        return RateVerdict(REPLIED)

    def release(self, ctx: Context, at: float) -> None:
        """Undo a :meth:`commit` for a reply that never reached the radio."""
        if at in self.global_slots:
            self.global_slots.remove(at)
        for slots, who in self._own_slots(ctx):
            times = slots.get(who, [])
            if at in times:
                times.remove(at)
                if not times:
                    del slots[who]

    def commit(self, s: BotSettings, ctx: Context, at: float) -> None:
        """Reserve the slot for a reply that will go out at ``at``."""
        old = at - max(s.limits.global_seconds, 600.0)
        self.global_slots = _with_time(self.global_slots, at, old)
        for slots, who in self._own_slots(ctx):
            slots[who] = _with_time(slots.get(who, []), at, old)
        if len(self.user_slots) > 5000:
            cutoff = at - 86400
            self.user_slots = {k: v for k, v in self.user_slots.items() if v[-1] > cutoff}

    def _own_slots(self, ctx: Context) -> list[tuple[dict[str, list[float]], str]]:
        own = [(self.user_slots, ctx.user_id)]
        if ctx.channel_key and not ctx.is_dm:
            own.append((self.channel_slots, ctx.channel_key.upper()))
        return own


def _with_time(times: list[float], at: float, old: float) -> list[float]:
    """``times`` and ``at``, without the ones before ``old`` but for the newest of those:
    it is the last reply again when all later ones are given back."""
    past = [t for t in times if t <= old]
    return sorted(past[-1:] + [t for t in times if t > old] + [at])
