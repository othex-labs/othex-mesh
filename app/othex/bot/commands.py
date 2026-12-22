"""Command parsing and the plain (non-network) command replies."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.othex.bot import registry
from app.othex.bot.instant import direct_kind
from app.othex.bot.lookup import is_mesh_question

if TYPE_CHECKING:
    from app.othex.bot.config import BotSettings

PREFIXES = ("!", "/")
# The default "Bot name" (settings.label). Replies carry only the
# "bot: " mark since 1.1.5; texts starting with the label, a kept old label
# or "Othex bot:" (help replies up to 1.1.4) are still never commands.
DEFAULT_LABEL = "Othex bot"
HELP_PREFIX = DEFAULT_LABEL + ": "
# The last pointer in a bare "help" reply: "help ask for extras" when ask is
# on (the ask keywords and the topic pages), else "help <cmd> for more".
HELP_MORE = "help <cmd> for more"
HELP_EXTRAS = "help ask for extras"
HELP_MAX = 135  # characters in each help message (and never more than its room)
# No ":" here: "weather: no place called X" is a bot reply, not a command.
# With ":" stripped, two bots on one channel answered each other forever.
_TRAILING = ",.!?"

# The one exception is ask, typed every natural way: "ask x", "Ask: x",
# "ask - x", "ask, x", "ask? x", "!ask x", "/ask:x", behind a mention of this
# bot ("@[Name] ask x", "@Name ask x") or a lead word ("command ask x",
# "cmd ask x", "name ask x", "hey name ask x"). A bare "ask" in any of these
# forms gets the usage reply. This bot never sends a part that parses as ask
# (see marked_parts), and the two "ask: ..." replies of 1.1 bots stay replies.
_ASK = re.compile(r"^[!/]?\s*ask(?:$|[\s:,.?-]+(?P<arg>.*)$)", re.IGNORECASE | re.DOTALL)
_ASK_COLON = re.compile(r"^[!/]?\s*ask\s*:", re.IGNORECASE)
# "ask wx X", "ask weather X", "ask forecast X": the weather command for X.
# A day or time later than now: the weather command only has today.
_LATER = re.compile(
    r"\b(?:tomorrow|tmrw|tonight|overnight|weekend|week|next|later|hourly|"
    r"tue|tues|wed|thu|thur|thurs|fri|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?|\d+[\s-]*days?)\b",
    re.I,
)
# "wether" and friends: the common misspellings route too ("whether" is a word).
_ASK_WEATHER = re.compile(
    r"^(?:wx|weather|forecast|wether|weathr|wheather|wheater|weahter|waether)"
    r"(?:$|[\s:,.?-]+(?P<arg>.*)$)",
    re.I | re.S,
)
# "ask temp 33602", "ask temperature in 33603?": a ZIP code after a temperature
# word is a place, never a number to read back. Anything else ("temperature of
# the sun") stays a question.
_ASK_TEMP = re.compile(
    r"^(?:temps?|temperatures?)[\s:,.-]+(?:(?:in|for|at|near)\s+)?(?P<arg>\d{5}(?:-\d{4})?)\s*\??$",
    re.I,
)
_PLACE_LEAD = re.compile(r"^(?:in|for|at|near)\s+", re.I)
_LEGACY_ASK_REPLY = re.compile(
    r"^ask: (?:no answer right now|add a question, e\.g\. )", re.IGNORECASE
)
_MENTION = re.compile(r"^@(?:\[(?P<bracket>[^\]]{1,40})\]|(?P<plain>[^\s,:]{1,40}))[\s,:]*")
_LEAD_WORD = re.compile(r"^(?:command|cmd)\b[\s,:]*", re.IGNORECASE)
_GREETING = re.compile(r"^(?:hey|hi|hello|ok|okay|yo)\b[\s,]*", re.IGNORECASE)
_NAME_JUNK = re.compile(r"[^\w\s-]", re.UNICODE)

# Texts shaped like a bot's reply (this bot's own formats, and the usual
# "pong" / "ack" answers of other mesh bots) are never treated as commands.
# "(2/3) " marks a reply's later parts; "bot on" ... are the admin replies;
# "acme-bot: ..." is another bot's help with its own one-word label.
_BOT_REPLY = re.compile(
    r"^(?:pong\b|ack\b|othex bot:|[a-z][a-z0-9_-]{0,30}: |[^:]{1,80}: -?\d+[FC], "
    r"|\(\d+/\d+\) |bot (?:on|paused|resumed|muted|is not paused)\b)",
    re.IGNORECASE,
)

# Every first part goes out behind this reserved mark, right after the
# optional "@[sender] " mention, whatever the text is (a label, a lookup
# result, a model answer that reads "ask: ..."); later parts go out behind
# "(2/3) ". Both fit in PART_MARK_BYTES, which every part is split to leave.
# The parser rejects both marks (after any mention) before it looks for a
# name, a lead word or a command, so no bot's reply can ever be a command.
REPLY_MARK = "bot: "
PART_MARK_BYTES = 6
# A handler may return several messages (a list); the engine joins them with
# this break and sends each one as its own radio message, with its own
# mention and mark. Handler text never keeps a newline (fit() folds
# whitespace), so the break only ever comes from such a list.
MESSAGE_BREAK = "\n"
_RESERVED = re.compile(r"^(?:bot\s*:|\(\d+/\d+\)\s)", re.IGNORECASE)
# The same marks behind ANY "...: " or "...] " near the start. The channel
# decoder splits "<sender>: <text>" at the first ": " and gives up on names
# with brackets, so a bot named "Alpha: Ask" arrives from "Alpha" as
# "Ask: @[Ada] bot: pong", and one named "Ping [A]" arrives with no sender as
# "Ping [A]: @[Ada] bot: pong". Neither may ever read as a command.
_MARK_INSIDE = re.compile(r"(?:: |\] )(?:bot\s*:|\(\d+/\d+\)\s)", re.IGNORECASE)
MARK_SEARCH_CHARS = 160


def reply_labels(s: BotSettings | None) -> tuple[str, ...]:
    """The current label, every earlier one, and "Othex bot" (always)."""
    labels = [s.label, *s.old_labels] if s is not None else []
    labels.append(DEFAULT_LABEL)
    out: list[str] = []
    for label in labels:
        if label and label.lower() not in (x.lower() for x in out):
            out.append(label)
    return tuple(out)


def _starts_with_label(text: str, labels: tuple[str, ...] | list[str]) -> bool:
    low = text.lower()
    return any(low.startswith(label.lower() + ":") for label in (*labels, DEFAULT_LABEL))


def is_marked_reply(text: str, labels: tuple[str, ...] | list[str] = ()) -> bool:
    """True for a reply by its marks: the reserved "bot: " or "(2/3) " mark,
    a current or earlier label ("Othex Ask: ...") or a 1.1 "ask: no answer
    right now", at the start or right after one or more "@[Name] " mentions
    (of anyone), or a reserved mark behind any ": " or "] " near the start
    (a sender name the decoder split wrongly, see ``_MARK_INSIDE``).
    Checked before any name, alias or lead word is stripped, so
    a label like "Othex Ask" can never lose "Othex" and read as "Ask: ..."."""
    text = (text or "").strip()
    if _MARK_INSIDE.search(text[:MARK_SEARCH_CHARS]):
        return True
    for _ in range(4):
        if _RESERVED.match(text) or _starts_with_label(text, labels):
            return True
        if _LEGACY_ASK_REPLY.match(text):
            return True
        m = _MENTION.match(text)
        if not m:
            return False
        text = text[m.end() :].strip()
    return False


def _name_key(name: str) -> str:
    return " ".join(_NAME_JUNK.sub("", name or "").lower().split())


def _name_keys(names: tuple[str, ...] | list[str]) -> list[str]:
    """Names this bot answers to: each name without emoji, and its first word
    ("acme-bot" also answers to "acme", an explicit short name). Longest first."""
    keys: set[str] = set()
    for name in names:
        key = _name_key(name)
        if not key:
            continue
        keys.add(key)
        first = re.split(r"[\s_-]+", key)[0]
        if len(first) >= 3:
            keys.add(first)
    return sorted(keys, key=len, reverse=True)


def _mention_is_us(name: str, keys: list[str]) -> bool:
    """The WHOLE mention is one of our names or a name's first word: "@[Acme]"
    reaches "Acme One", "@[Acme Two]" does not."""
    key = _name_key(name)
    return bool(key) and key in keys


def _name_lead(text: str, keys: list[str]) -> int:
    """Length of a leading "<name> " / "<name>, " (never "<name>: "), or 0."""
    low = text.lower()
    for key in keys:
        if low.startswith(key):
            rest = text[len(key) :]
            m = re.match(r"[\s,]+", rest)
            if m and ":" not in m.group(0):
                return len(key) + m.end()
    return 0


def _strip_leads(text: str, names: tuple[str, ...] | list[str]) -> str:
    """Drop "@[Name] ", "@Name ", "command ", "cmd ", "<name> " and
    "hey <name> " in front of a command (only names of this bot)."""
    keys = _name_keys(names)
    for _ in range(4):
        m = _MENTION.match(text)
        if m:
            if not _mention_is_us(m["bracket"] or m["plain"], keys):
                return text  # someone else is addressed
            text = text[m.end() :]
            continue
        m = _LEAD_WORD.match(text)
        if m:
            text = text[m.end() :]
            continue
        n = _name_lead(text, keys)
        if n:
            text = text[n:]
            continue
        m = _GREETING.match(text)
        if m and (_MENTION.match(text[m.end() :]) or _name_lead(text[m.end() :], keys)):
            text = text[m.end() :]
            continue
        break
    return text


def _ask_arg(text: str, names: tuple[str, ...] | list[str] = ()) -> str | None:
    """The question of an ask in any of its forms ("" for a bare ask), else None."""
    if _LEGACY_ASK_REPLY.match(text):
        return None
    m = _ASK.match(_strip_leads(text, names))
    if m is None:
        return None
    return (m["arg"] or "").strip()


def looks_like_bot_reply(
    text: str,
    labels: tuple[str, ...] | list[str] = (),
    names: tuple[str, ...] | list[str] = (),
) -> bool:
    """True for text shaped like a bot's reply (ours or another bot's).

    An ask in any form ("ask: x", "cmd: ask x", "@[Bot] ask x") is a
    command, never a reply. A reply that opens with "@[Someone] " (how bots
    address the sender on a channel) is judged by what follows the mention.
    """
    text = (text or "").strip()
    if is_marked_reply(text, labels):
        return True
    if _ASK_COLON.match(text) or _ask_arg(text, (*labels, *names)) is not None:
        return False  # an ask is the ask command
    if _BOT_REPLY.match(text):
        return True
    m = _MENTION.match(text)
    if m and m["bracket"] is not None:
        rest = text[m.end() :].strip()
        if rest and (_starts_with_label(rest, labels) or _BOT_REPLY.match(rest)):
            return True
    return False


_MENTION_JUNK = re.compile(r"[\[\]\x00-\x1f\x7f]")
MENTION_NAME_BYTES = 31  # a MeshCore node name is at most 31 bytes


def mention_for(sender_name: str | None) -> str:
    """ "@[Ada] ": how a channel reply addresses its sender ("" if unknown)."""
    from app.othex.bot.split import _safe_cut

    name = " ".join(_MENTION_JUNK.sub("", sender_name or "").split())
    if not name:
        return ""
    name = name[: _safe_cut(name, MENTION_NAME_BYTES)].rstrip()
    return f"@[{name}] " if name else ""


def marked_parts(
    text: str,
    *,
    prefix: int,
    labels: tuple[str, ...] | list[str] = (),
    mention: str = "",
) -> list[str]:
    """Split a reply into radio-sized parts that no bot takes as a command.

    Every part is transmitted on its own, so each one carries a reserved
    mark no matter what it says: the first gets "bot: " (right after the
    mention), later parts "(2/3) ". Nothing in the text (a label, a lookup
    result, a model answer reading "ask: ...") can drop the mark. The marks
    are counted in the byte budget (``prefix`` is what the radio adds in
    front). ``mention`` ("@[Ada] ", channel replies only) goes in front of
    the first part and is counted in that part's budget. ``labels`` is kept
    for callers; it no longer changes the marking.
    """
    from app.othex.bot.split import _WS, MAX_PARTS, blen, split_reply

    room = prefix + PART_MARK_BYTES
    parts = split_reply(text, prefix=room)
    if mention and parts:
        clean = _WS.sub(" ", text or "").strip()
        first = split_reply(clean, prefix=room + blen(mention))[0]
        if clean.startswith(first):
            rest = clean[len(first) :].strip()
            parts = [first, *split_reply(rest, prefix=room, max_parts=MAX_PARTS - 1)]
        else:  # not expected: fall back to the smaller budget for every part
            parts = split_reply(text, prefix=room + blen(mention))
    total = len(parts)
    out = []
    for i, part in enumerate(parts, 1):
        if i > 1:
            out.append(f"({i}/{total}) {part}")
        else:
            out.append(mention + REPLY_MARK + part)
    return out


def fit_fixed(choices: list[str], room: int | None) -> str:
    """The first of ``choices`` that fits ``room`` bytes (one radio message
    after the name prefix, the mention and the mark), else the last one."""
    from app.othex.bot.split import blen

    for text in choices:
        if room is None or blen(text) <= room:
            return text
    return choices[-1]


@dataclass
class Command:
    name: str
    arg: str
    # An ask answered without the LLM (see instant.direct_kind): "about",
    # "instant", "prices" or "quote". It never counts toward the daily ask caps.
    direct: str = ""


def parse_command(
    text: str,
    *,
    is_dm: bool = False,
    labels: tuple[str, ...] | list[str] = (),
    names: tuple[str, ...] | list[str] = (),
) -> Command | None:
    """Return the command at the start of ``text`` (bare word or ``!word``).

    Admin commands only parse in a direct message and only with a ``!`` or
    ``/`` prefix, so channel chatter like "on my way" is never a command.
    ``labels`` are this bot's reply labels (texts starting "<label>:" are its
    replies, as help was up to 1.1.4); ``names`` are what people call it in front of "ask".
    """
    text = (text or "").strip()
    if not text or is_marked_reply(text, labels):
        return None
    arg = _ask_arg(text, (*labels, *names))
    if arg is not None:
        route = _ASK_WEATHER.match(arg) or _ASK_TEMP.match(arg)
        if route and _LATER.search(route["arg"] or ""):
            route = None  # "weather Orlando tomorrow": a forecast, asked
        if route and not (route["arg"] or "").strip(" ?!.,"):
            route = None  # "ask weather?": no place, so the model answers for here
        if route and is_mesh_question(arg):
            route = None  # "ask weather near Hill on the mesh": no site is asked for it
        if route and registry.resolve("weather"):
            # "ask wx 33603", "ask weather Miami", "ask forecast Tampa" and
            # "ask temp 33602" are the weather command (no LLM, no LLM quota).
            place = _PLACE_LEAD.sub("", (route["arg"] or "").strip())
            return Command(name="weather", arg=place)
        name = registry.resolve("ask")
        return Command(name=name, arg=arg, direct=direct_kind(arg)) if name else None
    if looks_like_bot_reply(text, labels, names):
        return None
    prefixed = text[0] in PREFIXES
    if prefixed:
        text = text[1:].lstrip()
    word, _, rest = text.partition(" ")
    word = word.lower().rstrip(_TRAILING) if word not in ("?",) else word
    name = registry.resolve(word)
    if name is None:
        return None
    spec = registry.REGISTRY[name]
    if spec.dm_only and not is_dm:
        return None
    if spec.needs_prefix and not prefixed:
        return None
    if spec.no_args and rest.strip():
        return None  # "!work [Mobile]: hello", "!top of the hill": talk, not a command
    if name == "help":
        # Only a bare "help" or "help <command>": "help me my node is down"
        # is someone talking, not a command.
        about = rest.strip().rstrip(_TRAILING).strip()
        if not about:
            return Command(name=name, arg="")
        if about.lower() in HELP_TOPICS:
            # "help wx", "help money": an ask topic page, typed bare only
            # ("help !money" is the !money game's usage). With ask off the
            # engine turns it back into a command's help or nothing
            # (see Engine.command_for).
            return Command(name=name, arg=about.lower())
        target = registry.resolve(about.lower().lstrip("!/"))
        if " " in about or target is None:
            return None
        return Command(name=name, arg=target)
    return Command(name=name, arg=rest.strip())


@dataclass
class PathInfo:
    hops: int | None
    hop_ids: list[str]
    snr: float | None
    rssi: int | None = None


def path_info(paths: list | None) -> PathInfo:
    """Read hop count, hop ids and last-hop SNR from the first heard path."""
    if not paths:
        return PathInfo(None, [], None)
    first = paths[0]
    if hasattr(first, "model_dump"):
        first = first.model_dump()
    if not isinstance(first, dict):
        return PathInfo(None, [], None)
    hex_path = (first.get("path") or "").strip()
    hops = first.get("path_len")
    if hops is None:
        hops = len(hex_path) // 2  # legacy rows: 1-byte hops
    hop_ids: list[str] = []
    if hops and hex_path and len(hex_path) % (2 * hops) == 0:
        width = len(hex_path) // hops
        hop_ids = [hex_path[i : i + width].lower() for i in range(0, len(hex_path), width)]
    snr = first.get("snr")
    rssi = first.get("rssi")
    return PathInfo(
        int(hops),
        hop_ids,
        float(snr) if snr is not None else None,
        int(rssi) if isinstance(rssi, (int, float)) else None,
    )


def _hops_text(info: PathInfo) -> str:
    if info.hops is None:
        return "path unknown"
    if info.hops == 0:
        return "direct, 0 hops"
    return f"{info.hops} hop" + ("" if info.hops == 1 else "s")


def _snr_text(info: PathInfo) -> str:
    return f"SNR {info.snr:g} dB" if info.snr is not None else ""


def reply_ping(info: PathInfo) -> str:
    bits = ["pong", _hops_text(info), _snr_text(info)]
    return " | ".join(b for b in bits if b)


def reply_test(info: PathInfo, away: str = "", room: int | None = None) -> str:
    """ "ack | 8 hops, about 40 mi | SNR -4.75 dB | RSSI -112 dBm | 69,84,...":
    hops (and a rough distance), signal, then the route. The "@[sender] "
    mention in front already names the sender, so the text does not repeat
    it. RSSI 0 is unknown and left out. A long route keeps its first and
    last two hops so the reply stays one radio message."""
    from app.othex.bot.split import _safe_cut, blen

    lead = _hops_text(info) + (f", {away}" if away else "")
    head = ["ack", lead, _snr_text(info)]
    if info.rssi:  # 0 means the radio did not measure it
        head.append(f"RSSI {info.rssi} dBm")
    head = [b for b in head if b]
    ids = info.hop_ids
    routes = [",".join(ids)] if ids else []
    if len(ids) > 4:
        routes.append(",".join(ids[:2]) + ",…," + ",".join(ids[-2:]))
    for route in routes:
        text = " | ".join([*head, route])
        if room is None or blen(text) <= room:
            return text
    if room is None:
        return " | ".join(head)
    # No room for a route: drop RSSI, then SNR, then cut what is left.
    while len(head) > 2 and blen(" | ".join(head)) > room:
        head.pop()
    text = " | ".join(head)
    if blen(text) > room:
        text = text[: _safe_cut(text, room)].rstrip(" |,")
    return text


def reply_path(info: PathInfo, room: int | None = None) -> str:
    """ "path: a1 > b2 (2 hops)". With ``room`` (bytes) a long route loses
    hops from the middle ("a1 > ... > f6"), keeping the ends and the count."""
    from app.othex.bot.split import ELLIPSIS, blen

    if info.hops is None:
        return "path: unknown"
    if info.hops == 0:
        return "path: direct (0 hops)"
    if not info.hop_ids:
        return f"path: {_hops_text(info)}"
    ids = list(info.hop_ids)
    text = f"path: {' > '.join(ids)} ({_hops_text(info)})"
    while room is not None and blen(text) > room and len(ids) > 2:
        del ids[len(ids) // 2]
        half = len(ids) // 2
        shown = [*ids[:half], ELLIPSIS, *ids[half:]]
        text = f"path: {' > '.join(shown)} ({_hops_text(info)})"
    return text


def reply_help_for(
    s: BotSettings, name: str, *, admin: bool = False, room: int | None = None
) -> str | None:
    """ "ask <question> - live web answer, 135 chars": one command's usage.

    A command that is off says so before its description ("(off) - ..."), so
    trimming never hides it. With ``room`` (bytes) the description loses
    whole words from the end until it fits. None for a command the asker may
    not use (they get the list instead).
    """
    from app.othex.bot.split import blen

    spec = registry.REGISTRY.get(name)
    if spec is None or (spec.who != "all" and not admin):
        return None
    if name == "ask":
        what = f"live web answer, {s.llm.answer_max_chars} chars"
    else:
        what = spec.help.rstrip(".")
        what = what[:1].lower() + what[1:]
    off = "" if registry.is_on(s.commands, name) else " (off)"
    head = f"{spec.usage}{off} - "
    words = what.split()
    text = head + what
    while room is not None and len(words) > 1 and blen(text) > room:
        words.pop()
        text = head + " ".join(words).rstrip(",;:(") + "..."
    return text


def reply_help(
    s: BotSettings,
    *,
    admin: bool = False,
    room: int | None = None,
    more: tuple[str, ...] = (),
) -> str:
    """The help reply: the operator's short intro (if any), then the commands on.

    No bot name in front: the "bot: " mark every sent part starts with
    already tells other bots it is a reply, so an intro like "Help is
    available" never parses as help once sent (this text alone, without
    the mark, may).
    Admin commands are listed only to admins; the games are one "!games"
    pointer. ``more`` are pointers put after the list ("!games", "help <cmd>
    for more"); with them the list is command names only, without "help"
    itself. With ``room`` (bytes)
    the reply stays one radio message: a long intro is left out, then
    commands from the end, then the pointers.
    """
    from app.othex.bot.split import blen

    on = [
        spec.usage
        for name, spec in registry.REGISTRY.items()
        if s.commands.get(name) and (spec.who == "all" or admin) and not spec.group
    ]
    if more:
        # The short form: command names only, no label ("bot: " in front
        # already marks it as a bot reply), "help" itself left out.
        on = [u.split()[0] for u in on if u != "help"]
    tail = "".join(f" | {m}" for m in more)
    intro = (s.onboarding.text or "").strip()
    head = ""
    if not on:
        # Nothing to list: the intro and "!games" if they fit, never
        # "help <cmd> for more" or "help ask for extras" (ask is off).
        ptrs = " | ".join(m for m in more if m not in (HELP_MORE, HELP_EXTRAS))
        for text in (f"{intro} | {ptrs}" if intro and ptrs else intro, ptrs):
            if text and (room is None or blen(text) <= room):
                return text
        return "no commands on"
    if intro:
        text = f"{head}{intro} Try: " + ", ".join(on) + tail
        if room is None or blen(text) <= room:
            return text

    def text_of(cmds: list[str], t: str) -> str:
        return head + ", ".join(cmds) + t

    while room is not None and len(on) > 1 and blen(text_of(on, tail)) > room:
        on.pop()
    if room is not None and blen(text_of(on, tail)) > room:
        tail = ""
    return text_of(on, tail)


# Every ask extra, as "help ask" lists it: the shortest real form of each
# keyword ("holiday", "dbm"), in this order. Each one answers without the
# LLM (tests/othex/test_bot_keywords.py asks every one).
ASK_KEYWORDS = (
    "tide",
    "sun",
    "uv",
    "air",
    "quake",
    "storms",
    "kp",
    "solar",
    "bands",
    "launch",
    "iss",
    "flight",
    "call",
    "define",
    "wiki",
    "score",
    "meshmap",
    "distance",
    "los",
    "fresnel",
    "wavelength",
    "grid",
    "dbm",
    "crypto",
    "metals",
    "stock",
    "market",
    "rates",
    "oil",
    "time",
    "convert",
    "holiday",
    "joke",
    "moon",
)

# "help <topic>" (only while ask is on): one radio message of real ask forms
# each. A short room drops whole items from the end (", " or " | "), never
# part of a word. The one source for the bot, the docs and the tests.
HELP_TOPICS: dict[str, str] = {
    "wx": "ask tide, sun, uv, air, quake in <place> | storms, kp, solar, bands"
    " | e.g. ask sun in Miami",
    "look": "ask launch, iss, flight AA100, call W1AW, define <word>, wiki <topic>,"
    " score <US team>, meshmap, distance A to B",
    "radio": "ask los 30 6, fresnel 10, wavelength 915, grid <locator or lat lon>,"
    " dbm 30, 5 w to dbm",
    "money": "ask crypto, metals, stock TSLA, market, rates, oil, 100 usd in eur",
    "misc": "ask time Tokyo, 72f in c, 15% of 80, days until christmas, holidays, joke, moon",
}
HELP_TOPICS_POINTER = "help " + ", ".join(HELP_TOPICS)  # "help wx, look, radio, ..."
_PAGE_ITEM = re.compile(r", | \| ")


def reply_help_topic(name: str, room: int | None) -> str:
    """ "help wx" and the other topic pages: whole items from the end are left
    out until the page fits ``room`` bytes (one radio message)."""
    from app.othex.bot.split import blen

    text = HELP_TOPICS[name]
    limit = HELP_MAX if room is None else min(room, HELP_MAX)
    while blen(text) > limit:
        cuts = list(_PAGE_ITEM.finditer(text))
        if not cuts:
            break
        text = text[: cuts[-1].start()]
    return text


def reply_ask_help(s: BotSettings, room: int | None) -> list[str]:
    """ "help ask": what ask does, then EVERY ask keyword, in two radio
    messages, each fitted to ``room`` (one message) and at most HELP_MAX.

    The keywords fill the first message and go on in the second, which ends
    with the topic pages ("| help wx, look, radio, money, misc"). When the
    room is short the pointer is left out first; a keyword is never left out:
    a very short room (long radio and sender names) takes a third message,
    with the pointer at its end if it fits.
    """
    from app.othex.bot.split import blen

    limit = HELP_MAX if room is None else min(room, HELP_MAX)
    out: list[str] = []
    cur = f"ask anything, {s.llm.answer_max_chars} chars | extras:"
    for word in ASK_KEYWORDS:
        if blen(f"{cur} {word}") <= limit:
            cur = f"{cur} {word}"
        else:
            out.append(cur)
            cur = word
    tail = f" | {HELP_TOPICS_POINTER}"
    if blen(cur + tail) <= limit:
        cur += tail
    out.append(cur)
    return out
