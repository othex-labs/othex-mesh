"""Which region and path hash size a connected radio really uses.

A copy of a channel message is the same packet only when both are what they were for the
first send. The saved settings do not tell: a write can fail or stay unanswered, and one
radio may hold an older region than the settings say. So every write and every read of
the two is noted on the connection it went through; a new connection starts unknown,
and never counts as the one before, whatever it reports (the radio may have restarted).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

REGION, PATH = "region", "path"


class _Unknown:
    """A value nobody read or wrote on this connection. Equal only to itself."""


class _Unsure(_Unknown):
    """A write whose outcome is not known."""


def _seen(mc: Any) -> dict[str, Any]:
    """Kept on the connection itself, also when ``mc`` is a wrapper made for one operation
    (the bot's): attributes read and set on that one reach the connection."""
    seen = getattr(mc, "_othex_on_air", None)
    if not isinstance(seen, dict):
        seen = {}
        mc._othex_on_air = seen
    return seen


def writing(mc: Any, what: str) -> Any:
    """Call before a write: until its answer is noted, the value is not certain.
    Returns what was there, to note again when the radio refuses the write."""
    before = _seen(mc).get(what)
    if before is None:  # a blank region is a value too
        before = _Unknown()
    _seen(mc)[what] = _Unsure()
    return before


def note(mc: Any, what: str, value: Any) -> None:
    """The radio took this value, or said that it uses it."""
    _seen(mc)[what] = value


def now(mc: Any) -> tuple[Any, Any, Any]:
    """The region and path size of a packet sent now, and the connection it goes through."""
    seen = _seen(mc)
    return (
        seen.setdefault(REGION, _Unknown()),
        seen.setdefault(PATH, _Unknown()),
        seen.setdefault("link", _Unknown()),
    )


def difference(first: tuple[Any, ...], again: tuple[Any, ...]) -> str | None:
    """Why a packet sent now is not surely the same as the first; None when it is."""
    if any(isinstance(value, _Unsure) for value in (*first, *again)):
        return "the radio did not confirm its region or path settings"
    return None if first == again else "the region, the path settings or the connection changed"


def hopeless(first: tuple[Any, ...], mc: Any) -> str | None:
    """Why no copy can go out on this connection, however it is prepared; None when one may."""
    if first[2] != now(mc)[2]:
        return "the radio connected again since"
    return difference(first, first)


def unsure(mc: Any, what: str) -> bool:
    """Was it written without a clear answer?"""
    return isinstance(_seen(mc).get(what), _Unsure)


def settings_written(mc: Any) -> None:
    """Call before the radio's settings are written: what the app read before (its name
    too) may be old from now on, until ``settings_read``. A newer self info alone does not
    tell: some of the library's own writes read it first, before they change anything."""
    _seen(mc)["settings"] = True


def settings_read(mc: Any) -> None:
    _seen(mc).pop("settings", None)


def settings_unread(mc: Any) -> bool:
    """Has the radio not been read since its settings were written?"""
    return _seen(mc).get("settings") is True


@contextmanager
def putting_back(mc: Any) -> Iterator[None]:
    """While a send puts the radio's own region or path size back. That has to work also for a bot
    that was blocked meanwhile (see app.othex.bot.engine)."""
    seen = _seen(mc)
    seen["putting back"] = True
    try:
        yield
    finally:
        seen.pop("putting back", None)


def is_putting_back(mc: Any) -> bool:
    return _seen(mc).get("putting back") is True


def holds(mc: Any, what: str, value: Any) -> bool:
    """Did the radio confirm on this connection that it uses ``value``?"""
    return _seen(mc).get(what) == value


def differs(mc: Any, what: str, value: Any) -> bool:
    """Must ``value`` be written before a send that needs it, whatever the settings say?"""
    have = _seen(mc).get(what)
    if have is None or (isinstance(have, _Unknown) and not isinstance(have, _Unsure)):
        return False
    return have != value
