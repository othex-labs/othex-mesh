"""Othex multi-radio profile storage.

One database is one profile. The profile owns the shared chat archive; every
radio is a *source* attached to it. These tables are Othex-only and are created
with ``CREATE TABLE IF NOT EXISTS`` after the core app's migrations have run.

Why not a core-numbered migration: the core app versions its schema with
``PRAGMA user_version`` and sequential files (``_001`` .. ``_063``). An Othex
``_064`` would collide with the next core migration on every merge, and
with other Othex builders. Idempotent, additive tables need no version number.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from app.database import db  # tests patch app.othex.radio_store.db

TRANSPORTS = ("tcp", "serial", "ble")
HEARD_KINDS = ("heard", "received", "sent")

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS othex_profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    name TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS othex_radios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    transport TEXT NOT NULL CHECK (transport IN ('tcp', 'serial', 'ble')),
    address TEXT,
    port INTEGER,
    pubkey TEXT,
    name TEXT,
    last_seen INTEGER,
    enabled INTEGER NOT NULL DEFAULT 1,
    is_primary INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_othex_radios_one_primary
    ON othex_radios(is_primary) WHERE is_primary = 1;
CREATE TABLE IF NOT EXISTS othex_message_heard (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL,
    radio_id INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'heard',
    path TEXT NOT NULL DEFAULT '',
    path_len INTEGER,
    snr REAL,
    rssi INTEGER,
    heard_at INTEGER NOT NULL,
    radio_pubkey TEXT
);
CREATE INDEX IF NOT EXISTS idx_othex_heard_message ON othex_message_heard(message_id);
CREATE INDEX IF NOT EXISTS idx_othex_heard_radio ON othex_message_heard(radio_id, heard_at);
CREATE TABLE IF NOT EXISTS othex_radio_contacts (
    radio_id INTEGER NOT NULL,
    public_key TEXT NOT NULL,
    out_path TEXT,
    out_path_len INTEGER NOT NULL DEFAULT -1,
    out_path_hash_mode INTEGER NOT NULL DEFAULT -1,
    path_updated_at INTEGER,
    last_heard INTEGER,
    PRIMARY KEY (radio_id, public_key)
);
CREATE TABLE IF NOT EXISTS othex_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
"""
SEEN_WRITE_SECONDS = 30  # a radio seen again this soon is not written again
DEFAULT_RADIO_KEY = "default_send_radio"
NEW_SINCE_KEY = "radio_new_since:"  # + radio id: when another radio took its place

_RADIO_COLUMNS = (
    "id, label, transport, address, port, pubkey, name, last_seen, enabled, is_primary, created_at"
)


# One observation per radio, kind, path bytes AND hop count: the same bytes read
# with a different hop width are a different path.
HEARD_UNIQUE_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_othex_heard_unique ON othex_message_heard"
    "(message_id, radio_id, kind, path, COALESCE(path_len, -1))"
)
_HEARD_COLUMNS = "id, message_id, radio_id, kind, path, path_len, snr, rssi, heard_at"
_HEARD_DATA_COLUMNS = "message_id, radio_id, kind, path, path_len, snr, rssi, heard_at"
HEARD_OLD = "othex_message_heard_old"
_NOT_COPIED = (
    "NOT EXISTS (SELECT 1 FROM othex_message_heard n WHERE n.message_id = o.message_id "
    "AND n.radio_id = o.radio_id AND n.kind = o.kind AND n.path = o.path "
    "AND COALESCE(n.path_len, -1) = COALESCE(o.path_len, -1))"
)


async def _scalar(conn, sql: str, params: tuple = ()) -> Any:
    async with conn.execute(sql, params) as cur:
        row = await cur.fetchone()
    return row[0] if row is not None else None


async def _old_columns(conn, data_only: bool) -> str:
    """Columns to copy from the old table (radio_pubkey too once it was added)."""
    async with conn.execute(f"PRAGMA table_info({HEARD_OLD})") as cur:
        have = {r[1] for r in await cur.fetchall()}
    cols = _HEARD_DATA_COLUMNS if data_only else _HEARD_COLUMNS
    return cols + (", radio_pubkey" if "radio_pubkey" in have else "")


async def _begin(conn) -> None:
    """Explicit transaction: Python's sqlite3 does not open one before DDL, so a
    rename would otherwise commit on its own and a failed copy strand the rows."""
    if not conn.in_transaction:
        await conn.execute("BEGIN IMMEDIATE")


async def _migrate_heard(conn) -> None:
    """One transaction: rebuild the heard-by table without its old inline UNIQUE
    key, or finish a rebuild an earlier version left half done."""
    await _begin(conn)
    sql = await _scalar(
        conn, "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'othex_message_heard'"
    )
    old_exists = bool(
        await _scalar(
            conn, "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (HEARD_OLD,)
        )
    )
    if sql is not None and "UNIQUE" in sql.upper():
        if old_exists:
            raise RuntimeError(f"both othex_message_heard (old form) and {HEARD_OLD} exist")
        # rows from before the hop count was part of the key: rebuild once,
        # keeping every row (none collide under the wider key)
        before = await _scalar(conn, "SELECT COUNT(*) FROM othex_message_heard")
        await conn.execute(f"ALTER TABLE othex_message_heard RENAME TO {HEARD_OLD}")
        await conn.execute(
            "CREATE TABLE othex_message_heard ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, message_id INTEGER NOT NULL, "
            "radio_id INTEGER NOT NULL, kind TEXT NOT NULL DEFAULT 'heard', "
            "path TEXT NOT NULL DEFAULT '', path_len INTEGER, snr REAL, rssi INTEGER, "
            "heard_at INTEGER NOT NULL, radio_pubkey TEXT)"
        )
        cols = await _old_columns(conn, data_only=False)
        await conn.execute(
            f"INSERT INTO othex_message_heard ({cols}) SELECT {cols} FROM {HEARD_OLD}"
        )
        after = await _scalar(conn, "SELECT COUNT(*) FROM othex_message_heard")
        if after != before:
            raise RuntimeError(f"heard-by copy kept {after} of {before} rows")
    elif old_exists:
        # an earlier version renamed the table and then lost the copy: bring the
        # stranded rows back (new ids; an identical observation is kept once)
        cols = await _old_columns(conn, data_only=True)
        await conn.execute(
            f"INSERT INTO othex_message_heard ({cols}) "
            f"SELECT {cols} FROM {HEARD_OLD} o WHERE {_NOT_COPIED} ORDER BY o.id"
        )
        missing = await _scalar(conn, f"SELECT COUNT(*) FROM {HEARD_OLD} o WHERE {_NOT_COPIED}")
        if missing:
            raise RuntimeError(f"{missing} heard-by rows could not be recovered")
        logger.warning("Othex: recovered heard-by rows from an interrupted migration")
    else:
        return
    await conn.execute(f"DROP TABLE {HEARD_OLD}")
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_othex_heard_message ON othex_message_heard(message_id)"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_othex_heard_radio ON othex_message_heard(radio_id, heard_at)"
    )


async def ensure_schema() -> None:
    async with db.tx() as conn:
        await conn.executescript(SCHEMA)
    try:
        async with db.tx() as conn:  # rolled back as a whole on any failure
            await _migrate_heard(conn)
    except Exception:
        # the old table and its rows stay as they were; the next start tries again
        logger.exception("Othex: heard-by table migration failed; left unchanged")
    async with db.tx() as conn:
        async with conn.execute("PRAGMA table_info(othex_message_heard)") as cur:
            columns = {r["name"] for r in await cur.fetchall()}
        if "radio_pubkey" not in columns:
            # the sending radio's identity; older rows keep NULL (checked by radio id)
            await conn.execute("ALTER TABLE othex_message_heard ADD COLUMN radio_pubkey TEXT")
        await conn.execute(HEARD_UNIQUE_INDEX)


def _radio_row(row: Any) -> dict:
    d = dict(row)
    d["enabled"] = bool(d["enabled"])
    d["is_primary"] = bool(d["is_primary"])
    return d


# ------------------------------------------------------------------ profile


async def get_profile() -> dict:
    async with db.readonly() as conn:
        async with conn.execute("SELECT name, updated_at FROM othex_profile WHERE id = 1") as cur:
            row = await cur.fetchone()
    if row is None:
        return {"name": None, "updated_at": None}
    return {"name": row["name"], "updated_at": row["updated_at"]}


async def set_profile_name(name: str) -> dict:
    now = int(time.time())
    async with db.tx() as conn:
        async with conn.execute(
            "INSERT INTO othex_profile (id, name, updated_at) VALUES (1, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name, updated_at = excluded.updated_at",
            (name, now),
        ):
            pass
    return {"name": name, "updated_at": now}


async def ensure_profile_name(name: str) -> None:
    """Name the profile after the first node name seen; never overwrite."""
    if not name:
        return
    async with db.readonly() as conn:
        if await _scalar(conn, "SELECT 1 FROM othex_profile WHERE id = 1", ()):
            return
    async with db.tx() as conn:
        async with conn.execute(
            "INSERT OR IGNORE INTO othex_profile (id, name, updated_at) VALUES (1, ?, ?)",
            (name, int(time.time())),
        ):
            pass


# ------------------------------------------------------------------ radios


async def list_radios() -> list[dict]:
    async with db.readonly() as conn:
        async with conn.execute(
            f"SELECT {_RADIO_COLUMNS} FROM othex_radios ORDER BY is_primary DESC, id"
        ) as cur:
            rows = await cur.fetchall()
    return [_radio_row(r) for r in rows]


async def get_radio(radio_id: int) -> dict | None:
    async with db.readonly() as conn:
        async with conn.execute(
            f"SELECT {_RADIO_COLUMNS} FROM othex_radios WHERE id = ?", (radio_id,)
        ) as cur:
            row = await cur.fetchone()
    return _radio_row(row) if row else None


async def ensure_primary(transport: str, address: str | None, port: int | None) -> int:
    """Create or refresh the row that mirrors the core app's own (primary) radio."""
    async with db.tx() as conn:
        async with conn.execute(
            "SELECT id, transport, address, port FROM othex_radios WHERE is_primary = 1"
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            async with conn.execute(
                "INSERT INTO othex_radios (label, transport, address, port, enabled, is_primary, "
                "created_at) VALUES (?, ?, ?, ?, 1, 1, ?)",
                ("Main radio", transport, address, port, int(time.time())),
            ) as cur:
                assert cur.lastrowid is not None
                return int(cur.lastrowid)
        async with conn.execute(
            "UPDATE othex_radios SET transport = ?, address = ?, port = ? WHERE id = ?",
            (transport, address, port, row["id"]),
        ):
            pass
        if (row["transport"], row["address"], row["port"]) != (transport, address, port):
            await _forget_reach(conn, int(row["id"]))
        return int(row["id"])


# The key each radio of the profile holds now, as far as this run has seen a change:
# None once it was removed, "" while it is not known (moved to another connection).
# Read without waiting, right before the bot transmits.
_key_now: dict[int, str | None] = {}


def still_own(radio_id: int, pubkey: str | None) -> bool:
    """Is this radio, with this key, still in the profile?"""
    key = (pubkey or "").lower()
    return bool(key) and _key_now.get(radio_id, key) == key


async def add_radio(
    label: str, transport: str, address: str | None, port: int | None, enabled: bool = True
) -> dict:
    async with db.tx() as conn:
        async with conn.execute(
            "INSERT INTO othex_radios (label, transport, address, port, enabled, is_primary, "
            "created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
            (label, transport, address, port, int(enabled), int(time.time())),
        ) as cur:
            assert cur.lastrowid is not None
            radio_id = int(cur.lastrowid)
    radio = await get_radio(radio_id)
    assert radio is not None
    return radio


async def update_radio(radio_id: int, **fields: Any) -> dict | None:
    allowed = {"label", "transport", "address", "port", "enabled"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if sets:
        if "enabled" in sets:
            sets["enabled"] = int(bool(sets["enabled"]))
        cols = ", ".join(f"{k} = ?" for k in sets)
        moved = bool({"transport", "address", "port"} & set(sets))
        async with db.tx() as conn:
            async with conn.execute(
                f"UPDATE othex_radios SET {cols} WHERE id = ?", (*sets.values(), radio_id)
            ):
                pass
            if moved:  # with the new connection, or not at all
                await _forget(conn, radio_id)
        if moved:
            _key_now[radio_id] = ""
    return await get_radio(radio_id)


async def forget_identity(radio_id: int) -> None:
    """Another radio may answer on this connection: its key and name count again (for the
    bot, above all) once it has said who it is."""
    async with db.tx() as conn:
        await _forget(conn, radio_id)
    _key_now[radio_id] = ""


async def _forget(conn, radio_id: int) -> None:
    async with conn.execute(
        "UPDATE othex_radios SET pubkey = NULL, name = NULL WHERE id = ?", (radio_id,)
    ):
        pass
    await _forget_reach(conn, radio_id)


async def _forget_reach(conn, radio_id: int) -> None:
    """Which contacts the radio before could reach says nothing about the one there now.
    The heard-by rows stay as history; ``contact_freshness`` counts only newer ones.

    Times are whole seconds. What the radio before heard in this very second is dated one
    second back, so the first packet of the new one counts at once."""
    async with conn.execute("DELETE FROM othex_radio_contacts WHERE radio_id = ?", (radio_id,)):
        pass
    now = int(time.time())
    async with conn.execute(
        "INSERT INTO othex_settings (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (f"{NEW_SINCE_KEY}{radio_id}", str(now - 1), now),
    ):
        pass
    async with conn.execute(
        "UPDATE othex_message_heard SET heard_at = ? WHERE radio_id = ? AND heard_at >= ?",
        (now - 1, radio_id, now),
    ):
        pass
    # The routes in the core app's own contacts were learned by the main radio before: from
    # another place they lead nowhere. The new one's are read from it right after this. A route
    # that someone set by hand stays.
    async with conn.execute(
        "UPDATE contacts SET direct_path = NULL, direct_path_len = -1, "
        "direct_path_hash_mode = -1, direct_path_updated_at = NULL WHERE direct_path_len >= 0 "
        "AND EXISTS (SELECT 1 FROM othex_radios WHERE id = ? AND is_primary = 1)",
        (radio_id,),
    ):
        pass


async def delete_radio(radio_id: int) -> None:
    """Remove a radio source. The shared archive and its heard-by rows stay."""
    async with db.tx() as conn:
        async with conn.execute(
            "DELETE FROM othex_radios WHERE id = ? AND is_primary = 0", (radio_id,)
        ):
            pass
        async with conn.execute("DELETE FROM othex_radio_contacts WHERE radio_id = ?", (radio_id,)):
            pass
        async with conn.execute(
            "DELETE FROM othex_settings WHERE key = ?", (f"{NEW_SINCE_KEY}{radio_id}",)
        ):
            pass
    _key_now[radio_id] = None


async def get_default_radio() -> int | None:
    """The radio that sends unless another is picked; None: best radio (auto)."""
    async with db.readonly() as conn:
        return await _scalar(
            conn,
            "SELECT r.id FROM othex_settings s JOIN othex_radios r ON r.id = CAST(s.value AS INTEGER) "
            "WHERE s.key = ?",
            (DEFAULT_RADIO_KEY,),
        )


async def set_default_radio(radio_id: int | None) -> bool:
    """False (nothing saved) when the profile has no such radio."""
    async with db.tx() as conn:
        if radio_id is None:
            async with conn.execute(
                "DELETE FROM othex_settings WHERE key = ?", (DEFAULT_RADIO_KEY,)
            ):
                return True
        async with conn.execute(
            "INSERT INTO othex_settings (key, value, updated_at) "
            "SELECT ?, CAST(id AS TEXT), ? FROM othex_radios WHERE id = ? "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (DEFAULT_RADIO_KEY, int(time.time()), radio_id),
        ) as cur:
            return cur.rowcount > 0


async def set_identity(radio_id: int, pubkey: str | None, name: str | None, seen_at: int) -> bool:
    """True when it took the place of another radio: what that one had learned is forgotten.

    ``name``: "" is a radio without a name, None one that did not say it."""
    replaced = False
    if not await _identity_is(radio_id, pubkey, name, seen_at):
        replaced = await _write_identity(radio_id, pubkey, name, seen_at)
    if pubkey and _key_now.get(radio_id, "") is not None:  # not after a removal
        _key_now[radio_id] = pubkey.lower()
    return replaced


async def _identity_is(radio_id: int, pubkey: str | None, name: str | None, seen_at: int) -> bool:
    """Nothing to write: asked with every look at the radios and every pick for a DM."""
    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT pubkey, name, last_seen FROM othex_radios WHERE id = ?", (radio_id,)
        ) as cur:
            row = await cur.fetchone()
    return (
        row is not None
        and (not pubkey or row["pubkey"] == pubkey.lower())
        and (name is None or row["name"] == name)
        and row["last_seen"] is not None
        and abs(seen_at - row["last_seen"]) < SEEN_WRITE_SECONDS
    )


async def _write_identity(
    radio_id: int, pubkey: str | None, name: str | None, seen_at: int
) -> bool:
    async with db.tx() as conn:
        before = await _scalar(conn, "SELECT pubkey FROM othex_radios WHERE id = ?", (radio_id,))
        another = bool(pubkey) and before != pubkey.lower()
        if another and before:  # another radio answers there
            await _forget_reach(conn, radio_id)
        async with conn.execute(
            "UPDATE othex_radios SET pubkey = COALESCE(?, pubkey), "
            "name = COALESCE(?, CASE WHEN ? THEN NULL ELSE name END), "  # not the name of the
            "last_seen = ? WHERE id = ?",  # radio before, when the new one has none
            (pubkey.lower() if pubkey else None, name, another, seen_at, radio_id),
        ):
            pass
    return another and bool(before)


async def touch_last_seen(radio_id: int, seen_at: int) -> None:
    async with db.tx() as conn:
        async with conn.execute(
            "UPDATE othex_radios SET last_seen = MAX(COALESCE(last_seen, 0), ?) WHERE id = ?",
            (seen_at, radio_id),
        ):
            pass


# ------------------------------------------------------------------ heard-by


async def record_heard(
    message_id: int,
    radio_id: int,
    kind: str = "heard",
    path: str | None = None,
    path_len: int | None = None,
    snr: float | None = None,
    rssi: int | None = None,
    heard_at: int | None = None,
    radio_pubkey: str | None = None,
) -> bool:
    """Store one observation; True when it was new (not a duplicate)."""
    if kind not in HEARD_KINDS:
        raise ValueError(f"bad heard kind {kind!r}")
    async with db.tx() as conn:
        async with conn.execute(
            "INSERT OR IGNORE INTO othex_message_heard "
            "(message_id, radio_id, kind, path, path_len, snr, rssi, heard_at, radio_pubkey) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                message_id,
                radio_id,
                kind,
                (path or "").lower(),
                path_len,
                snr,
                rssi,
                heard_at or int(time.time()),
                radio_pubkey.lower() if radio_pubkey else None,
            ),
        ) as cur:
            return (cur.rowcount or 0) > 0


async def radio_heard(message_id: int, radio_id: int) -> bool:
    """True when ``radio_id`` already has a heard or received row for the message."""
    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT 1 FROM othex_message_heard WHERE message_id = ? AND radio_id = ? "
            "AND kind IN ('heard', 'received') LIMIT 1",
            (message_id, radio_id),
        ) as cur:
            return await cur.fetchone() is not None


async def sent_record(message_id: int) -> dict | None:
    """The radio that sent an outgoing message and the public key it had then
    (None for rows stored before keys were kept), from its 'sent' row."""
    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT radio_id, radio_pubkey FROM othex_message_heard "
            "WHERE message_id = ? AND kind = 'sent' ORDER BY id LIMIT 1",
            (message_id,),
        ) as cur:
            row = await cur.fetchone()
    if row is None:
        return None
    return {"radio_id": int(row["radio_id"]), "radio_pubkey": row["radio_pubkey"]}


async def sent_radio(message_id: int) -> int | None:
    """The radio that sent an outgoing message (from its 'sent' row), if recorded."""
    rec = await sent_record(message_id)
    return rec["radio_id"] if rec else None


async def find_incoming_dm(
    conversation_key: str, text: str, sender_timestamp: int | None, sender_key: str | None
) -> int | None:
    """Id of the stored incoming DM, matched like the core app's PRIV dedup (incl. sender)."""
    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT id FROM messages WHERE type = 'PRIV' AND outgoing = 0 "
            "AND conversation_key = ? AND text = ? "
            "AND COALESCE(sender_timestamp, 0) = COALESCE(?, 0) "
            "AND COALESCE(sender_key, '') = COALESCE(?, '') ORDER BY id LIMIT 1",
            (conversation_key, text, sender_timestamp, sender_key),
        ) as cur:
            row = await cur.fetchone()
    return int(row["id"]) if row else None


async def heard_for_messages(message_ids: list[int]) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {mid: [] for mid in message_ids}
    if not message_ids:
        return out
    marks = ",".join("?" for _ in message_ids)
    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT h.message_id, h.radio_id, h.kind, h.path, h.path_len, h.snr, h.rssi, "
            "h.heard_at, r.label, r.is_primary "
            "FROM othex_message_heard h LEFT JOIN othex_radios r ON r.id = h.radio_id "
            f"WHERE h.message_id IN ({marks}) ORDER BY h.heard_at, h.id",
            tuple(message_ids),
        ) as cur:
            rows = await cur.fetchall()
    for r in rows:
        out[r["message_id"]].append(
            {
                "radio_id": r["radio_id"],
                "label": r["label"] if r["label"] is not None else "Removed radio",
                "is_primary": bool(r["is_primary"]) if r["is_primary"] is not None else False,
                "kind": r["kind"],
                "path": r["path"],
                "path_len": r["path_len"],
                "snr": r["snr"],
                "rssi": r["rssi"],
                "heard_at": r["heard_at"],
            }
        )
    return out


# ------------------------------------------------------------------ per-radio routes


async def upsert_radio_contact_route(
    radio_id: int,
    public_key: str,
    out_path: str | None,
    out_path_len: int,
    out_path_hash_mode: int,
    updated_at: int,
) -> None:
    async with db.tx() as conn:
        async with conn.execute(
            "INSERT INTO othex_radio_contacts (radio_id, public_key, out_path, out_path_len, "
            "out_path_hash_mode, path_updated_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(radio_id, public_key) DO UPDATE SET out_path = excluded.out_path, "
            "out_path_len = excluded.out_path_len, out_path_hash_mode = excluded.out_path_hash_mode, "
            "path_updated_at = excluded.path_updated_at",
            (radio_id, public_key.lower(), out_path, out_path_len, out_path_hash_mode, updated_at),
        ):
            pass


async def reset_radio_contact_route(radio_id: int, public_key: str, updated_at: int) -> None:
    """The radio dropped its route (flood): forget the stored one too."""
    async with db.tx() as conn:
        async with conn.execute(
            "UPDATE othex_radio_contacts SET out_path = NULL, out_path_len = -1, "
            "out_path_hash_mode = -1, path_updated_at = ? "
            "WHERE radio_id = ? AND public_key = ? AND out_path_len >= 0",
            (updated_at, radio_id, public_key.lower()),
        ):
            pass


async def reset_routes_not_in(radio_id: int, keep_keys: set[str], updated_at: int) -> int:
    """After a complete contact snapshot: routes for contacts the radio no longer holds go."""
    keep = {k.lower() for k in keep_keys}
    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT public_key FROM othex_radio_contacts WHERE radio_id = ? AND out_path_len >= 0",
            (radio_id,),
        ) as cur:
            stale = [r["public_key"] for r in await cur.fetchall() if r["public_key"] not in keep]
    for key in stale:
        await reset_radio_contact_route(radio_id, key, updated_at)
    return len(stale)


async def touch_radio_contact(radio_id: int, public_key: str, heard_at: int) -> None:
    async with db.tx() as conn:
        async with conn.execute(
            "INSERT INTO othex_radio_contacts (radio_id, public_key, last_heard) VALUES (?, ?, ?) "
            "ON CONFLICT(radio_id, public_key) DO UPDATE SET "
            "last_heard = MAX(COALESCE(last_heard, 0), excluded.last_heard)",
            (radio_id, public_key.lower(), heard_at),
        ):
            pass


async def get_radio_contact(radio_id: int, public_key: str) -> dict | None:
    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT * FROM othex_radio_contacts WHERE radio_id = ? AND public_key = ?",
            (radio_id, public_key.lower()),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def contact_freshness(public_key: str, primary_id: int | None) -> dict[int, int]:
    """Newest sign of a working path to ``public_key``, per radio (unix time).

    Counts a learned route on that radio, a DM from the contact delivered to
    that radio, and (for the primary) the core app's own learned direct route.
    """
    key = public_key.lower()
    fresh: dict[int, int] = {}

    def bump(radio_id: int, ts: Any) -> None:
        if ts:
            fresh[radio_id] = max(fresh.get(radio_id, 0), int(ts))

    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT radio_id, path_updated_at, out_path_len, last_heard "
            "FROM othex_radio_contacts WHERE public_key = ?",
            (key,),
        ) as cur:
            for r in await cur.fetchall():
                if r["out_path_len"] is not None and r["out_path_len"] >= 0:
                    bump(r["radio_id"], r["path_updated_at"])
                bump(r["radio_id"], r["last_heard"])
        async with conn.execute(
            "SELECT h.radio_id, MAX(h.heard_at) AS ts FROM othex_message_heard h "
            "JOIN messages m ON m.id = h.message_id "
            "LEFT JOIN othex_settings s ON s.key = ? || h.radio_id "
            "WHERE m.type = 'PRIV' AND m.conversation_key = ? AND m.outgoing = 0 "
            "AND h.kind = 'received' AND h.heard_at > COALESCE(CAST(s.value AS INTEGER), 0) "
            "GROUP BY h.radio_id",
            (NEW_SINCE_KEY, key),
        ) as cur:
            for r in await cur.fetchall():
                bump(r["radio_id"], r["ts"])
        if primary_id is not None:
            async with conn.execute(
                "SELECT c.direct_path_len, c.direct_path_updated_at FROM contacts c "
                "LEFT JOIN othex_settings s ON s.key = ? WHERE c.public_key = ? "
                "AND c.direct_path_updated_at > COALESCE(CAST(s.value AS INTEGER), 0)",
                (f"{NEW_SINCE_KEY}{primary_id}", key),
            ) as cur:
                r = await cur.fetchone()
            if r is not None and r["direct_path_len"] is not None and r["direct_path_len"] >= 0:
                bump(primary_id, r["direct_path_updated_at"])
    return fresh
