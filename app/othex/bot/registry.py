"""The Othex bot command registry.

Every command is declared once with :func:`command`: its name, a short help
line, who may use it, the byte budget its reply must fit, and whether it is on
by default. The settings (``config.COMMANDS``), the parser, the help reply, the
page and the per-command stats all read this one list.

Commands in a ``group`` share one switch: the group's own command (the
games set is switched on and off with ``games``).

The registry only describes commands; it never decides whether one may run.
Every command still goes through the engine's gates (server switch, master
switch, listen-only, command toggle, conversation toggle, ban list, access
rules, stale check, quiet hours, rate limits) before anything is sent.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

Who = Literal["all", "admin"]

# One MeshCore message carries 155 bytes (split.MAX_PAYLOAD_BYTES); a channel reply also carries the
# "name: " prefix. Budgets are for the reply text itself.
ONE_MESSAGE = 120


@dataclass(frozen=True)
class CommandSpec:
    name: str
    usage: str  # how to type it, e.g. "whois <name>"
    help: str  # one plain line for the page
    who: Who = "all"
    budget: int = ONE_MESSAGE  # max reply bytes (the splitter still caps at 3 parts)
    default_on: bool = True
    aliases: tuple[str, ...] = ()
    # Admin commands only ever run from a direct message, and must be typed
    # with a ! or / prefix so ordinary words ("on my way") never match.
    dm_only: bool = False
    needs_prefix: bool = False
    group: str | None = None  # the command whose switch this one shares
    # Takes no words after it: "!work hard" is someone talking, not a command.
    no_args: bool = False
    handler: Callable[..., Awaitable[Any]] | None = field(default=None, compare=False)


REGISTRY: dict[str, CommandSpec] = {}
_ALIASES: dict[str, str] = {}


def command(
    name: str,
    *,
    usage: str | None = None,
    help: str,  # noqa: A002 - the word the brief uses
    who: Who = "all",
    budget: int = ONE_MESSAGE,
    default_on: bool = True,
    aliases: tuple[str, ...] = (),
    group: str | None = None,
    prefix: bool = False,
    no_args: bool = False,
) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    """Register a bot command handler.

    The handler is ``async def handler(call) -> str | tuple[str, dict | None]``
    (see ``engine.CommandCall``). Admin commands are DM-only and need a prefix;
    ``prefix`` asks for one on any command. ``group`` names the command whose
    switch this one shares.
    """
    if name in REGISTRY or name in _ALIASES:
        raise ValueError(f"bot command {name!r} registered twice")
    if budget < 16 or budget > 480:
        raise ValueError("budget must be 16..480 bytes")

    def deco(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        admin = who == "admin"
        REGISTRY[name] = CommandSpec(
            name=name,
            usage=usage or name,
            help=help,
            who=who,
            budget=budget,
            default_on=default_on,
            aliases=aliases,
            dm_only=admin,
            needs_prefix=admin or prefix,
            group=group,
            no_args=no_args,
            handler=fn,
        )
        for alias in aliases:
            _ALIASES[alias] = name
        return fn

    return deco


def _loaded() -> None:
    """Make sure the built-in commands are registered (import order safe)."""
    if not REGISTRY:
        import app.othex.bot.builtin  # noqa: F401


def names() -> tuple[str, ...]:
    _loaded()
    return tuple(REGISTRY)


def spec(name: str) -> CommandSpec | None:
    _loaded()
    return REGISTRY.get(name)


def resolve(word: str) -> str | None:
    """Command name for a typed word or alias, or None."""
    _loaded()
    name = _ALIASES.get(word, word)
    return name if name in REGISTRY else None


def switch(name: str) -> str:
    """The settings key that turns ``name`` on: its group's, or its own."""
    s = spec(name)
    return s.group if s is not None and s.group else name


def is_on(commands: dict[str, bool], name: str) -> bool:
    """Is ``name`` switched on in ``commands`` (the settings' switches)?"""
    return bool(commands.get(switch(name)))


def defaults() -> dict[str, bool]:
    """One switch per command, or per group (no key for a group's members)."""
    _loaded()
    return {name: s.default_on for name, s in REGISTRY.items() if s.group in (None, name)}


def describe() -> list[dict]:
    """The registry for the page (no handlers)."""
    _loaded()
    return [
        {
            "name": s.name,
            "usage": s.usage,
            "help": s.help,
            "who": s.who,
            "budget": s.budget,
            "default_on": s.default_on,
            "aliases": list(s.aliases),
            "dm_only": s.dm_only,
            "needs_prefix": s.needs_prefix,
            "group": s.group,
        }
        for s in REGISTRY.values()
    ]


@dataclass
class Staged:
    """A change a handler worked out (a game's coins) but has not saved.

    The engine saves it right before the reply's first part goes to the radio,
    once every gate has passed, and undoes it if the radio then refuses that
    part; a reply that is never sent never saves it. ``save`` may refuse with
    a (decision, reason) of its own. ``release`` (the games lock, held since the
    handler read the player) runs exactly once, after the reply is done.
    """

    save: Callable[[], Awaitable[tuple[str, str] | None]]
    undo: Callable[[], Awaitable[None]]
    release: Callable[[], None]
    saved: bool = False
    ended: bool = False

    def end(self) -> None:
        if not self.ended:
            self.ended = True
            self.release()


@dataclass
class CommandCall:
    """What a handler gets: the engine, the settings in force and the message.

    ``test`` is True for the test console and the draft simulation: handlers
    must not change anything then (no pause, no mute), only say what they would
    do. ``note`` is shown in the activity log next to the reply.
    """

    engine: Any
    settings: Any
    ctx: Any
    cmd: Any
    test: bool = False
    use_llm: bool = False
    llm_day: str | None = None
    res: Any = None
    admin: bool = False
    note: str = ""
    # Bytes one radio message holds for this reply: 155 minus the radio's name
    # prefix, the part mark the splitter keeps and the "@[sender] " mention of
    # a channel reply.
    room: int = 121
    # Set by a handler whose change waits for the reply to go out (games).
    staged: Staged | None = None

    def one_message(self, budget: int) -> int:
        """``budget``, made smaller if needed so the reply stays one message."""
        return max(min(budget, self.room), 40)
