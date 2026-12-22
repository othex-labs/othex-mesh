"""The built-in Othex bot commands, declared through the registry.

Order here is the order in the help reply and on the page.

Handlers only build reply text. Whether a command may run at all (and where
the reply may go) is decided by the engine's gates before the handler runs,
and checked again right before every transmission.
"""

from __future__ import annotations

from app.othex.bot import registry
from app.othex.bot.commands import (
    HELP_EXTRAS,
    HELP_MAX,
    HELP_MORE,
    HELP_TOPICS,
    fit_fixed,
    path_info,
    reply_ask_help,
    reply_help,
    reply_help_for,
    reply_help_topic,
    reply_path,
    reply_ping,
    reply_test,
)
from app.othex.bot.meshinfo import ago, hops_text
from app.othex.bot.registry import CommandCall, command
from app.othex.bot.split import ELLIPSIS, _safe_cut, blen

INFO_BUDGET = 120  # fits one message even behind a 31-byte channel name prefix
ADMIN_BUDGET = 150  # admin replies go by DM only (no name prefix)
MUTE_MAX_MINUTES = 1440


def fit(text: str, budget: int) -> str:
    """Cut ``text`` to ``budget`` UTF-8 bytes (with an ellipsis) at a safe point."""
    text = " ".join((text or "").split())
    if blen(text) <= budget:
        return text
    cut = _safe_cut(text, budget - len(ELLIPSIS))
    return text[:cut].rstrip(" ,|") + ELLIPSIS


def _join_fitting(head: str, items: list[str], budget: int, sep: str = ", ") -> str:
    """``head`` plus as many whole items as fit in ``budget`` bytes."""
    out = head
    for i, item in enumerate(items):
        candidate = out + (sep if i else "") + item
        more = len(items) - i - 1
        tail = f" +{more}" if more else ""
        if blen(candidate + tail) > budget:
            rest = len(items) - i
            return fit(out + f" +{rest}", budget)
        out = candidate
    return out


# ---------------------------------------------------------------- everyone
@command("ping", help="Answers pong with the hop count and signal.", budget=120)
async def _ping(call: CommandCall) -> str:
    return reply_ping(path_info(call.ctx.paths))


async def _sender_away(call: CommandCall) -> str:
    """ "about 40 mi": how far the sender's advertised position is from our
    radio, in 5-mile steps ("" when either position is unknown)."""
    from app.othex.bot.keywords import _km, _rough

    here = call.engine.radio_location()
    if not here:
        return ""
    ctx = call.ctx
    try:
        row = await call.engine.mesh.by_key(ctx.sender_key) if ctx.sender_key else None
        if row is None and ctx.sender_name:
            name = ctx.sender_name.strip().lower()
            rows = [
                r for r in await call.engine.mesh.find(ctx.sender_name) if r.name.lower() == name
            ]
            row = rows[0] if len(rows) == 1 else None
    except Exception:  # noqa: BLE001 - a distance is a nice-to-have
        return ""
    if row is None or row.lat is None or row.lon is None or (row.lat, row.lon) == (0, 0):
        return ""
    return _rough(_km(here[0], here[1], row.lat, row.lon))


@command(
    "test",
    help="Echoes hops, distance, signal and the route the message took.",
    budget=320,
    aliases=("t",),
)
async def _test(call: CommandCall) -> str:
    away = await _sender_away(call)
    return reply_test(path_info(call.ctx.paths), away, call.one_message(320))


@command("path", help="Shows the hops the message came through.", budget=320)
async def _path(call: CommandCall) -> str:
    room = call.one_message(320)
    return fit(reply_path(path_info(call.ctx.paths), room), room)


@command("help", help="Lists the commands that are on.", budget=320, aliases=("?",))
async def _help(call: CommandCall) -> str | list[str]:
    # One radio message: the commands that are on, then "!games" (games on)
    # and "help ask for extras" (ask on) or "help <cmd> for more". "help ask"
    # (what ask does and every keyword) is two messages; "help wx" and the
    # other topic pages (ask on), "help games" and "help <cmd>" are one each.
    from app.othex.bot.games import games_line

    s = call.settings
    room = call.one_message(HELP_MAX)
    games_on = registry.is_on(s.commands, "games")
    ask_on = registry.is_on(s.commands, "ask")
    arg = call.cmd.arg
    if arg in HELP_TOPICS:
        if ask_on:
            return reply_help_topic(arg, room)
        arg = registry.resolve(arg) or ""  # "help wx" with ask off: weather's usage
    if arg:
        if arg == "ask" and ask_on:
            return reply_ask_help(s, room)
        if arg == "games" and games_on:
            return games_line(room)
        one = reply_help_for(s, arg, admin=call.admin, room=room)
        if one is not None:
            return fit(one, room)
    if getattr(call.ctx, "greeting", False):
        # A first-contact welcome: the operator's intro first, then the list.
        return reply_help(s, admin=call.admin, room=room)
    more = ("!games",) if games_on else ()
    last = HELP_EXTRAS if ask_on else HELP_MORE
    return reply_help(s, admin=call.admin, room=room, more=(*more, last))


@command(
    "weather",
    usage="weather <place>",
    help="Current weather for a place.",
    budget=160,
    aliases=("wx",),
)
async def _weather(call: CommandCall) -> str:
    return await call.engine.look_up_weather(call.settings, call.ctx, call.cmd.arg, test=call.test)


@command(
    "ask",
    usage="ask <question>",
    help=(
        "A live web answer from the language model (counts toward the daily caps). "
        "Math, conversions, times, dates, the moon, jokes, dice, spot prices and "
        "market quotes are answered directly and never count."
    ),
    budget=480,
    default_on=False,
)
async def _ask(call: CommandCall):
    if not call.cmd.arg:
        # One part under the real byte budget: the shorter wording if needed
        # (the "bot: " mark in front makes it a reply either way).
        return fit_fixed(
            [
                "ask <question>, e.g. ask what is meshcore",
                "ask <question>",
            ],
            call.room,
        ), None
    if getattr(call.cmd, "direct", ""):
        return await call.engine._direct(
            call.settings, call.ctx, call.cmd, test=call.test, res=call.res
        )
    if not call.use_llm or call.llm_day is None:
        return "(the LLM was not called; tick 'use LLM' to try it)", None
    return await call.engine._ask(
        call.settings, call.ctx, call.cmd.arg, test=call.test, day=call.llm_day, res=call.res
    )


@command("nodes", help="How many nodes were heard in the last 24 hours.", budget=INFO_BUDGET)
async def _nodes(call: CommandCall) -> str:
    since = int(call.engine.wall()) - 86400
    c = await call.engine.mesh.counts_since(since)
    if not c["total"]:
        return "nodes: none heard in 24 h"
    extra = []
    if c["repeaters"]:
        extra.append(f"{c['repeaters']} repeater" + ("" if c["repeaters"] == 1 else "s"))
    if c["rooms"]:
        extra.append(f"{c['rooms']} room" + ("" if c["rooms"] == 1 else "s"))
    text = f"nodes: {c['total']} heard in 24 h"
    return fit(text + (f" ({', '.join(extra)})" if extra else ""), call.one_message(INFO_BUDGET))


@command("repeaters", help="The repeaters heard most recently.", budget=INFO_BUDGET)
async def _repeaters(call: CommandCall) -> str:
    rows = await call.engine.mesh.recent_repeaters(8)
    if not rows:
        return "repeaters: none heard yet"
    now = call.engine.wall()
    items = [
        f"{r.name} {ago(now - r.last_seen if r.last_seen else None).replace(' ago', '')}"
        for r in rows
    ]
    return _join_fitting("repeaters: ", items, call.one_message(INFO_BUDGET))


@command(
    "whois",
    usage="whois <name>",
    help="Short key, last heard and hops for a node name.",
    budget=INFO_BUDGET,
)
async def _whois(call: CommandCall) -> str:
    name = call.cmd.arg.strip()
    if not name:
        return "whois: add a name, e.g. whois Hilltop"
    rows = await call.engine.mesh.find(name[:32])
    if not rows:
        return fit(f"whois: no node called {name}", call.one_message(INFO_BUDGET))
    now = call.engine.wall()
    if len(rows) == 1:
        r = rows[0]
        seen = ago(now - r.last_seen if r.last_seen else None)
        # "whois: " first: "whois Ada: ..." would parse as another whois command.
        text = f"whois: {r.name} {r.key[:12]} | heard {seen} | {hops_text(r.hops)}"
        return fit(text, call.one_message(INFO_BUDGET))
    items = [f"{r.name} {r.key[:8]}" for r in rows]
    return _join_fitting(f"whois: {len(rows)} match: ", items, call.one_message(INFO_BUDGET))


# ---------------------------------------------------------------- admins (DM only)
def _clock(call: CommandCall, at: float) -> str:
    from app.othex.bot import policy

    local = policy.local_now(call.settings, at)
    return local.strftime("%H:%M")


def pause_text(call: CommandCall) -> str:
    s = call.settings
    if not s.paused:
        return ""
    if not s.paused_until:
        return "paused"
    if s.paused_until <= call.engine.wall():
        return ""
    return f"muted till {_clock(call, s.paused_until)}"


@command(
    "status",
    usage="!status",
    help="Admins: is the bot answering, and why not.",
    who="admin",
    budget=ADMIN_BUDGET,
)
async def _status(call: CommandCall) -> str:
    from app.othex.bot import policy

    s = call.settings
    bits = ["bot on"]
    paused = pause_text(call)
    if paused:
        bits.append(paused)
    if s.quiet.enabled:
        now_quiet = policy.in_quiet_hours(s, policy.local_now(s, call.engine.wall()))
        bits.append(f"quiet {s.quiet.start}-{s.quiet.end}" + (" (now)" if now_quiet else ""))
    channels = sum(1 for r in s.channels.values() if r.enabled)
    bits.append(f"{channels} ch, DM {'on' if s.dm_enabled else 'off'}")
    on = [
        n
        for n, spec in registry.REGISTRY.items()
        if spec.who == "all" and registry.is_on(s.commands, n)
    ]
    bits.append(f"{len(on)} cmds")
    return fit(" | ".join(bits), ADMIN_BUDGET)


@command(
    "stats",
    usage="!stats",
    help="Admins: today's answered, skipped and LLM use.",
    who="admin",
    budget=ADMIN_BUDGET,
)
async def _stats(call: CommandCall) -> str:
    from app.othex.bot import store

    day = call.engine.day(call.settings)
    per = await store.command_stats(day)
    heard = sum(v["heard"] for v in per.values())
    answered = sum(v["answered"] for v in per.values())
    skipped = sum(v["skipped"] for v in per.values())
    failed = sum(v["failed"] for v in per.values())
    llm = await store.llm_calls_on(day, store.GLOBAL)
    text = (
        f"today: {heard} heard, {answered} answered, {skipped} skipped"
        + (f", {failed} failed" if failed else "")
        + f" | LLM {llm}/{call.settings.limits.llm_global_daily}"
    )
    top = sorted(per.items(), key=lambda kv: -kv[1]["answered"])
    top_items = [f"{n} {v['answered']}" for n, v in top if v["answered"]][:3]
    if top_items:
        text += " | top " + ", ".join(top_items)
    return fit(text, ADMIN_BUDGET)


async def _set_pause(call: CommandCall, paused: bool, until: int) -> bool:
    """Change the pause, rechecking the sender against the CURRENT settings.

    The admin check in decide() ran before this waited for the settings lock;
    an operator may have removed the admin (or switched the bot or the command
    off) in between. Then nothing changes. Returns True when it changed.
    """
    from app.othex.bot import policy

    done = False

    def change(s):
        nonlocal done
        if not (
            s.enabled
            and registry.is_on(s.commands, call.cmd.name)
            and policy.where_enabled(s, call.ctx)[0]
            and policy.is_admin(s, call.ctx)
        ):
            return s
        done = True
        return s.model_copy(update={"paused": paused, "paused_until": until})

    await call.engine.update_settings(change)
    if not done:
        call.note = "admin rights or settings changed; nothing changed"
    return done


@command(
    "off",
    usage="!off",
    help="Admins: pause the bot until !on (the master switch stays as it is).",
    who="admin",
    budget=ADMIN_BUDGET,
)
async def _off(call: CommandCall) -> str:
    if call.test:
        call.note = "test: nothing changed"
        return "bot paused; send !on to resume"
    if not await _set_pause(call, True, 0):
        return "not allowed"
    return "bot paused; send !on to resume"


@command(
    "on",
    usage="!on",
    help="Admins: lift a pause or mute. Never turns the master switch on.",
    who="admin",
    budget=ADMIN_BUDGET,
)
async def _on(call: CommandCall) -> str:
    was = pause_text(call)
    if not was:
        return "bot is not paused"
    if call.test:
        call.note = "test: nothing changed"
        return "bot resumed"
    if not await _set_pause(call, False, 0):
        return "not allowed"
    return "bot resumed"


@command(
    "mute",
    usage="!mute <minutes>",
    help="Admins: pause the bot for 1 to 1440 minutes.",
    who="admin",
    budget=ADMIN_BUDGET,
)
async def _mute(call: CommandCall) -> str:
    raw = call.cmd.arg.strip().lower().removesuffix("m").removesuffix("min").strip()
    try:
        minutes = int(raw)
    except ValueError:
        minutes = 0
    if not 1 <= minutes <= MUTE_MAX_MINUTES:
        return f"mute: add minutes 1-{MUTE_MAX_MINUTES}, e.g. !mute 30"
    until = int(call.engine.wall()) + minutes * 60
    reply = f"bot muted {minutes} min, till {_clock(call, until)}"
    if call.test:
        call.note = "test: nothing changed"
        return reply
    if not await _set_pause(call, True, until):
        return "not allowed"
    return reply


def first_contact_text(settings) -> str:
    return reply_help(settings)


# The games register after the built-ins (their order on the page and in help).
from app.othex.bot import games as _games  # noqa: E402, F401
