"""Mesh facts for the info commands (nodes, repeaters, whois).

Read-only queries over the contacts this server has heard. Each reply is cut
to fit one MeshCore message (see the command budgets in builtin.py).
"""

from __future__ import annotations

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
        """Contacts named ``name`` (any case); if none, names starting with it."""
        name = name.strip()
        if not name:
            return []
        sql = """
            SELECT public_key, name, type, last_seen, direct_path_len, lat, lon FROM contacts
            WHERE {cond} ORDER BY COALESCE(last_seen, 0) DESC LIMIT ?
        """
        async with _db().readonly() as conn:
            async with conn.execute(
                sql.format(cond="name = ? COLLATE NOCASE"), (name, limit)
            ) as cur:
                rows = await cur.fetchall()
            if not rows:
                like = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                async with conn.execute(
                    sql.format(cond="name LIKE ? ESCAPE '\\'"), (like + "%", limit)
                ) as cur:
                    rows = await cur.fetchall()
        return [_row(r) for r in rows]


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
