"""Persistence for the Othex bot: settings blob + daily counters.

The tables are created on first use with ``CREATE TABLE IF NOT EXISTS``
instead of a numbered migration in ``app/migrations``: an Othex migration would
bump SQLite ``user_version`` and silently skip the next core migration
with the same number. These tables are Othex-only and never touched by the core app.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time

import app.database as _database
from app.othex.bot.config import BotSettings, clean_stored

logger = logging.getLogger(__name__)

# Tests point this at their own Database; None = the app's global db.
db = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS othex_bot_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    data TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS othex_bot_daily (
    day TEXT NOT NULL,
    subject TEXT NOT NULL,
    triggers INTEGER NOT NULL DEFAULT 0,
    replies INTEGER NOT NULL DEFAULT 0,
    llm_calls INTEGER NOT NULL DEFAULT 0,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (day, subject)
);
CREATE TABLE IF NOT EXISTS othex_bot_command_daily (
    day TEXT NOT NULL,
    command TEXT NOT NULL,
    heard INTEGER NOT NULL DEFAULT 0,
    answered INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, command)
);
CREATE TABLE IF NOT EXISTS othex_bot_log (
    id INTEGER PRIMARY KEY,
    at INTEGER NOT NULL,
    kind TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_othex_bot_log_at ON othex_bot_log(at);
CREATE TABLE IF NOT EXISTS othex_bot_seen (
    sender_key TEXT PRIMARY KEY,
    first_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS othex_bot_players (
    player TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    coins INTEGER NOT NULL,
    data TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
"""

# The activity log keeps at most this many rows and this many days.
LOG_KEEP_ROWS = 2000
LOG_KEEP_DAYS = 14
# Prune after every N new rows (1 in tests).
LOG_PRUNE_EVERY = 50
LOG_KINDS = ("answered", "skipped", "failed", "test", "queued")
_log_since_prune = 0

_ready_for: object | None = None
GLOBAL = "*"


def _db():
    return db if db is not None else _database.db


async def _ensure(conn) -> None:
    global _ready_for
    if _ready_for is conn:
        return
    await conn.executescript(_SCHEMA)
    await _scrub_stored_log(conn)
    _ready_for = conn


# ---------------------------------------------------------------- channel ids
def channel_id(key: str | None) -> str | None:
    """A short, non-reversible id for a channel key (first 8 hex of its SHA-256).

    The activity log stores and shows this instead of the key: a private
    channel's key is its secret.
    """
    if not key:
        return None
    raw = key.strip()
    try:
        data = bytes.fromhex(raw)
    except ValueError:
        data = raw.upper().encode()
    return hashlib.sha256(data).hexdigest()[:8]


def channel_label(name: str | None, key: str | None) -> str:
    return name or f"Channel {channel_id(key) or '?'}"


def scrub_entry(entry: dict) -> dict:
    """An activity entry without the channel key (kept as a short id)."""
    if "channel_key" not in entry:
        return entry
    out = dict(entry)
    key = out.pop("channel_key") or None
    if key and not out.get("channel_id"):
        out["channel_id"] = channel_id(key)
    where = out.get("where") or ""
    if key and where.upper() in (key.upper(), key.upper()[:8]):
        # 1.1 before this fix showed the first 8 hex of the key when the
        # channel had no name.
        out["where"] = channel_label(None, key)
    return out


async def _scrub_stored_log(conn) -> None:
    """Migration: rewrite saved activity rows that still hold a channel key."""
    async with conn.execute(
        "SELECT id, data FROM othex_bot_log WHERE data LIKE '%\"channel_key\"%'"
    ) as cur:
        rows = await cur.fetchall()
    for row_id, data in rows:
        try:
            entry = json.loads(data)
        except ValueError:
            continue
        if not isinstance(entry, dict) or "channel_key" not in entry:
            continue
        async with conn.execute(
            "UPDATE othex_bot_log SET data = ? WHERE id = ?",
            (json.dumps(scrub_entry(entry)), row_id),
        ):
            pass


async def load_settings() -> BotSettings:
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute("SELECT data FROM othex_bot_settings WHERE id = 1") as cur:
            row = await cur.fetchone()
    if not row:
        return BotSettings()
    try:
        return BotSettings.model_validate(clean_stored(json.loads(row[0])))
    except Exception:  # noqa: BLE001
        logger.warning("Othex bot settings unreadable; using defaults (bot off)")
        return BotSettings()


async def save_settings(settings: BotSettings) -> None:
    blob = settings.model_dump_json()
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute(
            """
            INSERT INTO othex_bot_settings (id, data, updated_at) VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at
            """,
            (blob, int(time.time())),
        ):
            pass


async def add_daily(
    day: str,
    subject: str = GLOBAL,
    *,
    triggers: int = 0,
    replies: int = 0,
    llm_calls: int = 0,
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost: float = 0.0,
) -> None:
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute(
            """
            INSERT INTO othex_bot_daily
                (day, subject, triggers, replies, llm_calls, tokens_in, tokens_out, cost)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(day, subject) DO UPDATE SET
                triggers = triggers + excluded.triggers,
                replies = replies + excluded.replies,
                llm_calls = llm_calls + excluded.llm_calls,
                tokens_in = tokens_in + excluded.tokens_in,
                tokens_out = tokens_out + excluded.tokens_out,
                cost = cost + excluded.cost
            """,
            (day, subject, triggers, replies, llm_calls, tokens_in, tokens_out, cost),
        ):
            pass


async def add_llm_calls(day: str, subjects: list[str], n: int) -> None:
    """Take (n=1) or give back (n=-1) one LLM call for every subject, in ONE transaction."""
    async with _db().tx() as conn:
        await _ensure(conn)
        for subject in subjects:
            async with conn.execute(
                """
                INSERT INTO othex_bot_daily (day, subject, llm_calls) VALUES (?, ?, ?)
                ON CONFLICT(day, subject) DO UPDATE SET llm_calls = llm_calls + excluded.llm_calls
                """,
                (day, subject, n),
            ):
                pass


async def llm_calls_on(day: str, subject: str) -> int:
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute(
            "SELECT llm_calls FROM othex_bot_daily WHERE day = ? AND subject = ?",
            (day, subject),
        ) as cur:
            row = await cur.fetchone()
    return int(row[0]) if row else 0


async def daily_totals(days: int = 7) -> list[dict]:
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute(
            """
            SELECT day, triggers, replies, llm_calls, tokens_in, tokens_out, cost
            FROM othex_bot_daily WHERE subject = ? ORDER BY day DESC LIMIT ?
            """,
            (GLOBAL, days),
        ) as cur:
            rows = await cur.fetchall()
    return [
        {
            "day": r[0],
            "triggers": r[1],
            "replies": r[2],
            "llm_calls": r[3],
            "tokens_in": r[4],
            "tokens_out": r[5],
            "cost": round(float(r[6]), 6),
        }
        for r in rows
    ]


# ---------------------------------------------------------------- per-command stats
_STAT_FIELDS = ("heard", "answered", "skipped", "failed")


async def add_command_stat(day: str, command: str, field: str, n: int = 1) -> None:
    if field not in _STAT_FIELDS:
        raise ValueError(field)
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute(
            f"""
            INSERT INTO othex_bot_command_daily (day, command, {field}) VALUES (?, ?, ?)
            ON CONFLICT(day, command) DO UPDATE SET {field} = {field} + excluded.{field}
            """,
            (day, command, n),
        ):
            pass


async def command_stats(day: str) -> dict[str, dict[str, int]]:
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute(
            "SELECT command, heard, answered, skipped, failed "
            "FROM othex_bot_command_daily WHERE day = ?",
            (day,),
        ) as cur:
            rows = await cur.fetchall()
    return {r[0]: dict(zip(_STAT_FIELDS, (r[1], r[2], r[3], r[4]), strict=True)) for r in rows}


async def command_days(days: int = 7) -> list[dict]:
    """Answered / skipped / failed per day (all commands), newest first."""
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute(
            """
            SELECT day, SUM(heard), SUM(answered), SUM(skipped), SUM(failed)
            FROM othex_bot_command_daily GROUP BY day ORDER BY day DESC LIMIT ?
            """,
            (days,),
        ) as cur:
            rows = await cur.fetchall()
    return [
        {"day": r[0], "heard": r[1], "answered": r[2], "skipped": r[3], "failed": r[4]}
        for r in rows
    ]


# ---------------------------------------------------------------- activity log
def log_kind(entry: dict) -> str:
    from app.othex.bot import policy

    if entry.get("test"):
        return "test"
    decision = entry.get("decision")
    if decision == policy.REPLIED:
        return "answered"
    if decision == policy.QUEUED:
        return "queued"
    if decision == policy.ERROR:
        return "failed"
    return "skipped"


async def add_log(entry: dict) -> None:
    """Write one activity entry; prune the table now and then."""
    global _log_since_prune
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute(
            "INSERT OR REPLACE INTO othex_bot_log (id, at, kind, data) VALUES (?, ?, ?, ?)",
            (int(entry["id"]), int(entry["at"]), entry["kind"], json.dumps(scrub_entry(entry))),
        ):
            pass
        _log_since_prune += 1
        if _log_since_prune >= LOG_PRUNE_EVERY:
            _log_since_prune = 0
            await _prune(conn, int(entry["at"]))


async def _prune(conn, now: int) -> None:
    async with conn.execute(
        "DELETE FROM othex_bot_log WHERE at < ?", (now - LOG_KEEP_DAYS * 86400,)
    ):
        pass
    async with conn.execute(
        """
        DELETE FROM othex_bot_log WHERE id <= (
            SELECT id FROM othex_bot_log ORDER BY id DESC LIMIT 1 OFFSET ?
        )
        """,
        (LOG_KEEP_ROWS,),
    ):
        pass


async def prune_log(now: int | None = None) -> None:
    async with _db().tx() as conn:
        await _ensure(conn)
        await _prune(conn, int(now if now is not None else time.time()))


async def log_rows(
    *,
    after: int = 0,
    before: int | None = None,
    limit: int = 200,
    kinds: list[str] | None = None,
) -> list[dict]:
    """Entries with after < id (< before), oldest first, at most ``limit`` (the newest)."""
    where = ["id > ?"]
    params: list = [after]
    if before is not None:
        where.append("id < ?")
        params.append(before)
    if kinds:
        where.append(f"kind IN ({','.join('?' * len(kinds))})")
        params.extend(kinds)
    params.append(limit)
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute(
            f"SELECT data FROM othex_bot_log WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?",
            params,
        ) as cur:
            rows = await cur.fetchall()
    out = []
    for r in reversed(list(rows)):
        try:
            out.append(scrub_entry(json.loads(r[0])))
        except ValueError:
            continue
    return out


async def max_log_id() -> int:
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute("SELECT MAX(id) FROM othex_bot_log") as cur:
            row = await cur.fetchone()
    return int(row[0] or 0) if row else 0


async def log_count() -> int:
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute("SELECT COUNT(*) FROM othex_bot_log") as cur:
            row = await cur.fetchone()
    return int(row[0]) if row else 0


# ---------------------------------------------------------------- first contact
async def mark_seen(sender_key: str, at: int) -> bool:
    """Remember a DM sender. True if this is the first time we saw them."""
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute(
            "INSERT OR IGNORE INTO othex_bot_seen (sender_key, first_at) VALUES (?, ?)",
            (sender_key.lower(), at),
        ) as cur:
            return (cur.rowcount or 0) > 0


async def was_seen(sender_key: str) -> bool:
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute(
            "SELECT 1 FROM othex_bot_seen WHERE sender_key = ?", (sender_key.lower(),)
        ) as cur:
            return await cur.fetchone() is not None


# ---------------------------------------------------------------- game players
# One row per player ("key:<hex>" for a DM sender, "ch:<lower name>" for a
# channel sender, see games.player_id): the name last used, the coins, and
# cooldowns and games in play (JSON).
PlayerRow = tuple[str, str, int, dict]
_COLS = "SELECT player, name, coins, data FROM othex_bot_players"


def _player_row(r) -> PlayerRow:
    try:
        data = json.loads(r[3])
    except ValueError:
        data = {}
    return (r[0], r[1], int(r[2]), data if isinstance(data, dict) else {})


async def _player_rows(sql: str, params: tuple = ()) -> list[PlayerRow]:
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
    return [_player_row(r) for r in rows]


async def player_get(player: str) -> PlayerRow | None:
    rows = await _player_rows(f"{_COLS} WHERE player = ?", (player,))
    return rows[0] if rows else None


async def player_put(player: str, name: str, coins: int, data: dict, at: int) -> None:
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute(
            """
            INSERT INTO othex_bot_players (player, name, coins, data, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(player) DO UPDATE SET name = excluded.name, coins = excluded.coins,
                data = excluded.data, updated_at = excluded.updated_at
            """,
            (player, name, coins, json.dumps(data), at),
        ):
            pass


async def player_delete(player: str) -> None:
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute("DELETE FROM othex_bot_players WHERE player = ?", (player,)):
            pass


async def players_top(limit: int = 5) -> list[PlayerRow]:
    """The ``limit`` biggest balances, plus everyone with a bet in play (an
    expired bet comes back, so it may lift them into the top)."""
    return await _player_rows(
        f"{_COLS} WHERE player IN "
        "(SELECT player FROM othex_bot_players ORDER BY coins DESC LIMIT ?) "
        """OR data LIKE '%"bet"%'""",
        (limit,),
    )


async def players_find(who: str) -> list[PlayerRow]:
    """Players with this name (any case), this id ("ch:ada"), or whose key
    starts with ``who`` (8 or more hex characters). Searches every player."""
    who = " ".join(who.split()).lower()
    key = who if len(who) >= 8 and all(c in "0123456789abcdef" for c in who) else ""
    async with _db().tx() as conn:
        await _ensure(conn)
        async with conn.execute("SELECT player, name FROM othex_bot_players") as cur:
            rows = await cur.fetchall()
    ids = [
        r[0]
        for r in rows
        if r[1].lower() == who or r[0] == who or (key and r[0].startswith("key:" + key))
    ]
    rows = [await player_get(pid) for pid in ids[:10]]
    return [r for r in rows if r is not None]
