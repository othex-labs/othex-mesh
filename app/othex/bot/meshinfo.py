"""Mesh facts for the info commands (nodes, repeaters, whois).

Read-only queries over the contacts this server has heard. Each reply is cut
to fit one MeshCore message (see the command budgets in builtin.py).
"""

from __future__ import annotations

import asyncio
import functools
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

REPEATER = 2
ROOM = 3
_COLS = "public_key, name, type, last_seen, direct_path_len, lat, lon"


@dataclass
class Heard:
    name: str
    key: str
    type: int
    last_seen: int | None
    hops: int | None  # None = unknown (flood route), 0 = direct
    # The node's advertised position (for a rough distance in "ask" lookups only).
    lat: float | None = None
    lon: float | None = None


def _db():
    from app.repository import contacts as contacts_repo

    return contacts_repo.db


def _hops(direct_path_len: int | None) -> int | None:
    if direct_path_len is None or direct_path_len < 0:
        return None
    return int(direct_path_len)


def _row(r) -> Heard:
    return Heard(
        name=(r["name"] or "").strip() or r["public_key"][:12],
        key=r["public_key"],
        type=int(r["type"] or 0),
        last_seen=r["last_seen"],
        hops=_hops(r["direct_path_len"]),
        lat=_col(r, "lat"),
        lon=_col(r, "lon"),
    )


def _col(r, name: str):
    try:
        return r[name]
    except (IndexError, KeyError):
        return None


class MeshInfo:
    """Contacts as the info commands see them. Tests swap in a fake."""

    async def counts_since(self, since: int) -> dict[str, int]:
        async with _db().readonly() as conn:
            async with conn.execute(
                """
                SELECT type, COUNT(*) FROM contacts
                WHERE COALESCE(last_seen, last_advert, 0) >= ?
                GROUP BY type
                """,
                (since,),
            ) as cur:
                rows = await cur.fetchall()
        by_type = {int(r[0] or 0): int(r[1]) for r in rows}
        return {
            "total": sum(by_type.values()),
            "repeaters": by_type.get(REPEATER, 0),
            "rooms": by_type.get(ROOM, 0),
        }

    async def recent_repeaters(self, limit: int = 8) -> list[Heard]:
        async with _db().readonly() as conn:
            async with conn.execute(
                """
                SELECT public_key, name, type, last_seen, direct_path_len, lat, lon FROM contacts
                WHERE type = ? AND COALESCE(last_seen, 0) > 0
                ORDER BY last_seen DESC LIMIT ?
                """,
                (REPEATER, limit),
            ) as cur:
                rows = await cur.fetchall()
        return [_row(r) for r in rows]

    async def newest(self, limit: int = 5) -> list[Heard]:
        """The nodes first heard most recently."""
        async with _db().readonly() as conn:
            async with conn.execute(
                f"""
                SELECT {_COLS} FROM contacts
                WHERE first_seen IS NOT NULL ORDER BY first_seen DESC LIMIT ?
                """,
                (limit,),
            ) as cur:
                rows = await cur.fetchall()
        return [_row(r) for r in rows]

    async def busiest_repeaters(self, since: int, limit: int = 5) -> list[tuple[Heard, int]]:
        """Repeaters heard since ``since``, ranked by the adverts heard over the
        advert paths still active since then (each path's count runs since that
        path was first heard; paths gone quiet before ``since`` are left out)."""
        cols = ", ".join(f"c.{c}" for c in _COLS.split(", "))
        async with _db().readonly() as conn:
            async with conn.execute(
                f"""
                SELECT {cols}, SUM(p.heard_count) AS heard FROM contacts c
                JOIN contact_advert_paths p ON p.public_key = c.public_key
                WHERE c.type = ? AND p.last_seen >= ?
                GROUP BY c.public_key ORDER BY heard DESC LIMIT ?
                """,
                (REPEATER, since, limit),
            ) as cur:
                rows = await cur.fetchall()
        return [(_row(r), int(r["heard"] or 0)) for r in rows]

    async def positioned(self, since: int, limit: int = 2000) -> list[Heard]:
        """Contacts heard since ``since`` that advertise a position (for
        "ask meshmap"; the data never leaves the server)."""
        async with _db().readonly() as conn:
            async with conn.execute(
                f"""
                SELECT {_COLS} FROM contacts
                WHERE lat IS NOT NULL AND lon IS NOT NULL AND NOT (lat = 0 AND lon = 0)
                AND COALESCE(last_seen, last_advert, 0) >= ?
                ORDER BY COALESCE(last_seen, last_advert, 0) DESC LIMIT ?
                """,
                (since, limit),
            ) as cur:
                rows = await cur.fetchall()
        return [_row(r) for r in rows]

    async def by_key(self, key: str) -> Heard | None:
        """The contact with this full public key, if we have heard it."""
        key = (key or "").strip().lower()
        if len(key) != 64:
            return None
        async with _db().readonly() as conn:
            async with conn.execute(
                f"SELECT {_COLS} FROM contacts WHERE lower(public_key) = ? LIMIT 1", (key,)
            ) as cur:
                row = await cur.fetchone()
        return _row(row) if row else None

    async def find(self, name: str, limit: int = 5) -> list[Heard]:
        """Contacts named ``name``, or else names starting with it."""
        return await self.find_any([name], [name], limit)

    async def find_any(
        self, names: Sequence[str], starts: Sequence[str], limit: int = 5, marks: str = ""
    ) -> list[Heard]:
        """Contacts with one of ``names`` in any case, or else the same but for accents, or for
        symbols around it. A question that fits two names ("Ada", "Ada Last") gives both, however
        many contacts have the first: up to ``limit``, but one of each name at least. First a
        name written just like that, then in the order asked for. When no contact has any of
        them: the names that start with one of ``starts``. With ``marks``, only a name that has
        them counts, for both."""
        parts = _parts([*names, *starts])
        typed = {n.strip() for n in names}
        rows: list[list[Heard]] = []
        async with _db().readonly() as conn:
            # SQLite only knows upper and lower case of A to Z: it finds the names that may fit
            # (every one with another character in it, too), and the rest is compared here.
            async with conn.execute(
                "SELECT name FROM contacts WHERE name GLOB '*[^ -~]*' OR name LIKE '%  %'"
                + " OR name LIKE ? ESCAPE '\\'" * len(parts)
                + " GROUP BY name ORDER BY MAX(COALESCE(last_seen, 0)) DESC",
                ["%" + re.sub(r"([%_\\])", r"\\\1", part) + "%" for part in parts],
            ) as cur:
                known = [r[0] for r in await cur.fetchall()]
        # beside the event loop, and without the database: there can be many thousands
        fits = await asyncio.to_thread(_fitting, known, names, starts, marks)
        async with _db().readonly() as conn:
            for fit in fits:
                # the newest come first: more names than rows are never needed
                fit = sorted(fit, key=lambda n: n not in typed)[:limit]
                async with conn.execute(
                    f"SELECT {_COLS} FROM contacts WHERE name IN ({', '.join('?' * len(fit))}) "
                    "ORDER BY name = ? DESC, COALESCE(last_seen, 0) DESC LIMIT ?",
                    [*fit, fit[0] if fit[0] in typed else None, limit],
                ) as cur:
                    rows.append([_row(r) for r in await cur.fetchall()])
        found = [h for some in _share(rows, limit) for h in some]
        return sorted(found, key=lambda h: h.name not in typed)

    async def named_in(self, text: str, limit: int = 5) -> list[Heard]:
        """Contacts whose whole name is somewhere in ``text``, the newest first: up to
        ``limit``, but one of each name at least."""
        async with _db().readonly() as conn:
            async with conn.execute(
                "SELECT name FROM contacts WHERE COALESCE(name, '') <> '' "
                "GROUP BY name ORDER BY MAX(COALESCE(last_seen, 0)) DESC"
            ) as cur:
                known = [r[0] for r in await cur.fetchall()]
        names = await asyncio.to_thread(_named_in, known, text)
        rows: list[list[Heard]] = []
        async with _db().readonly() as conn:
            for name in names:
                async with conn.execute(
                    f"SELECT {_COLS} FROM contacts WHERE name = ? "
                    "ORDER BY COALESCE(last_seen, 0) DESC LIMIT ?",
                    [name, limit],
                ) as cur:
                    rows.append([_row(r) for r in await cur.fetchall()])
        return [h for some in _share(rows, limit) for h in some]


# One of these alone in a sentence is no name in it, and neither is a number or a mark, unless
# it is written like one (_as_a_name)
_COMMON_WORDS = (
    "a an the this that these those it its i we you u they he she my our your us me any some "
    "such anyone anybody someone somebody one two from of on in at by to for with via near "
    "around over before after since during within through and or not no was is are were been "
    "do did does has have had when what where last ever first next time times again just now "
    "yet so far ago here there lately recently today yesterday tonight morning afternoon "
    "evening night day week weekend month year hour hear heard hears see seen saw s t m re ve "
    "ll d mesh air radio network "
)
_COMMON = frozenset(_COMMON_WORDS.split())


def _words(text: str) -> str:
    """The words in it alone, for comparing: "A-Team's!" is " a team s "."""
    return " " + " ".join(re.findall(r"[^\W_]+", name_key(text))) + " "


# "a message from Last", "a node called Night", "the repeater 3", "a post by Night"
_CALLED = (
    r"(?<!\w)(?:from|of|called|named|nodes?|repeaters?|contacts?|companions?|rooms?|servers?"
    r"|sensors?|(?:posts?|posted|messages?|sent|written)\s+by)"
)
_QUOTED = r"(?<!\w)[\"'\u201c\u2018\u00ab@\[(]"
_NAMED_WORD = re.compile(rf"{_CALLED}[\W_]+(?:the[\W_]+)?$|{_QUOTED}[\W_]*$")
_NAMED_MARK = re.compile(rf"{_CALLED}\s+(?:the\s+)?$|{_QUOTED}\s*$")
_SENTENCE_STARTS = re.compile(r"(?:^|[.?!:;])\W*$")


def _symbols(text: str) -> set[str]:
    return {c for c in text if unicodedata.category(c)[0] == "S"}


def _flat(text: str) -> tuple[str, list[bool]]:
    """``text`` for comparing, and for each letter of that whether it was a capital."""
    folded = [(_fold(c), c.isupper()) for c in text]
    return "".join(f for f, _ in folded), [up for f, up in folded for _ in f]


def _as_a_name(name: str, text: str, capitals: list[bool], start: int, end: int) -> bool:
    """Is a name that is just a common word, a number or a mark written like a name at this
    place in ``text``: behind "from" or "called", in quotes, first with a colon behind it, with
    one of its own symbols, or with a capital inside a sentence?"""
    before, behind = text[:start], text[end:]
    if not re.search(r"\w", before) and re.match(r"[^\w\s]*:", behind):
        return True  # "Night: when did we last hear it?"
    if not text[start].isalnum():  # a mark
        return bool(_NAMED_MARK.search(before)) and not re.match(r"\w", behind)
    if _NAMED_WORD.search(before):
        return True
    if {before.rstrip()[-1:], behind.lstrip()[:1]} & _symbols(name_key(name)):
        return True
    if not capitals[start] or text[start:end] == "i":
        return False
    return not _SENTENCE_STARTS.search(before) or behind[:1] in (",", ":")


def _named_in(known: Sequence[str], text: str) -> list[str]:
    """The known names that ``text`` has in it as a whole. One that is only there as a part of
    a longer one is not: "Red Hill" is not about Hill, but "Hill and Red Hill" is."""
    plain, words = name_key(text), _words(text)
    flat, capitals = _flat(text)
    hits: list[tuple[list[tuple[int, int]], str]] = []
    for name in known:
        key, sign = _words(name).split(), name_key(name)
        if key:
            if f" {' '.join(key)} " not in words:
                continue
            place = r"(?<![^\W_])(?=(" + r"[\W_]+".join(key) + r")(?![^\W_]))"
            sure = len(key) > 1 or not (key[0] in _COMMON or key[0].isdigit())
        else:  # just symbols; "?" or "-" alone is part of the sentence
            if not sign or sign not in plain:
                continue
            place = "(?=(" + r"\s+".join(map(re.escape, sign.split())) + "))"
            sure = bool(_symbols(sign))
        spans = [m.span(1) for m in re.finditer(place, flat)]
        hits.append(
            ([s for s in spans if sure or _as_a_name(name, flat, capitals, *s)], name),
        )
    every = {span for spans, _ in hits for span in spans}

    def within(start: int, end: int) -> bool:
        return any(a <= start and end <= b and b - a > end - start for a, b in every)

    return [name for spans, name in hits if any(not within(*span) for span in spans)]


def _parts(names: Sequence[str]) -> list[str]:
    """What a name of plain ASCII must have in it to be one of ``names``, or to start so."""
    keys = {key for n in names if (key := _core_key(n))}
    plain = sorted((k for k in keys if k.isascii()), key=len)
    return [k for n, k in enumerate(plain) if not any(p in k for p in plain[:n])]


def _fitting(
    known: Sequence[str], names: Sequence[str], starts: Sequence[str], marks: str = ""
) -> list[list[str]]:
    """The known names that fit, in a list for each name asked for that has any: spelled like
    it in any case, else the same but for accents, else but for symbols around it. Only
    names with ``marks`` in them count, when there are any."""
    if sure := name_key(marks):
        known = [n for n in known if sure in name_key(n)]
    alike: dict[str, tuple[list[str], list[str]]] = {}  # asked for ("Hill!", "Hill"), known
    for name in names:
        if key := _core_key(name):
            alike.setdefault(key, ([], []))[0].append(name)
    for name in known:
        if group := alike.get(_core_key(name)):
            group[1].append(name)
    fits: list[tuple[int, list[str]]] = []
    for asked, near in alike.values():
        for way in (_spelled, name_key, _core_key):  # the closest one counts for all of them
            by: dict[str, list[str]] = {way(n): [] for n in asked}
            for name in near:
                by.get(way(name), []).append(name)
            hits = [(names.index(n), by.pop(way(n))) for n in asked if way(n) in by]
            if any(some for _, some in hits):
                fits += [hit for hit in hits if hit[1]]
                break
    if fits:
        return [fit for _, fit in sorted(fits, key=lambda f: f[0])]
    begin = dict.fromkeys(k for n in starts if (k := name_key(n)))
    begun = ([n for n in known if name_key(n).startswith(k)] for k in begin)
    return [fit for fit in begun if fit][:1]


def _share(rows: list[list[Heard]], limit: int) -> list[list[Heard]]:
    """The first of every list, then the second ones, up to ``limit`` (or one of each)."""
    kept: list[list[Heard]] = [[] for _ in rows]
    for nth in range(limit):
        for some, keep in zip(rows, kept, strict=True):
            if nth < len(some) and (nth == 0 or sum(map(len, kept)) < limit):
                keep.append(some[nth])
    return kept


def _spelled(name: str) -> str:
    return " ".join(name.lower().split())


@functools.lru_cache(maxsize=20_000)
def _core_key(name: str) -> str:
    """Alike for names that differ in case, accents and the symbols around them at most."""
    key = name_key(name)
    return bare_key(key) or key


@functools.lru_cache(maxsize=20_000)
def name_key(name: str) -> str:
    """A name for comparing: any case, any spacing, with or without accents."""
    return " ".join(_fold(name).split())


def _fold(text: str) -> str:
    if not text.isascii():
        parts = unicodedata.normalize("NFKD", unicodedata.normalize("NFKD", text).casefold())
        text = "".join(c for c in parts if unicodedata.category(c) not in ("Mn", "Me", "Cf"))
    return text.lower()


def bare_key(key: str) -> str:
    """Such a name without what stands around it (an emoji, a dot)."""
    if key and key[0].isalnum() and key[-1].isalnum():
        return key
    return re.sub(r"^[\W_]+|[\W_]+$", "", key)


def ago(seconds_ago: float | None) -> str:
    if seconds_ago is None:
        return "never"
    s = max(0, int(seconds_ago))
    if s < 60:
        return "now"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def hops_text(hops: int | None) -> str:
    if hops is None:
        return "hops unknown"
    if hops == 0:
        return "direct"
    return f"{hops} hop" + ("" if hops == 1 else "s")
