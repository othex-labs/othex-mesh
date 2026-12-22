"""Channel slots of the main radio: loading one, and what one held before it was cleared.

A queued channel message names its channel by slot only. When the slots are cleared with
messages left in the radio's queue (they came in meanwhile, and the link or the server
went down before they were read), the next connect finds the slot empty. So what each
slot held is saved before it is cleared, and forgotten once the queue is read out.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import weakref
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from app.othex.queue_tap import ABSENT

logger = logging.getLogger(__name__)

UNPLACED_KEEP_DAYS = 90
UNPLACED_KEEP_MAX = 1000

SCHEMA = """
CREATE TABLE IF NOT EXISTS othex_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at INTEGER NOT NULL
)
"""

# What each connection of a radio said its slots held, oldest first: for messages taken off
# a radio that left before their slot was read. The first later connection that knows the
# slot tells their channel; after that the slot may have been given to another one.
_reads: dict[str, list[tuple[weakref.ref, dict[int, str]]]] = {}
# Slots such messages wait for: the next connect asks for them too, also when the radio
# says it has fewer.
_wanted: dict[str, set[int]] = {}
FREE = "="  # in ``_reads``: the radio said the slot holds nothing
# in ``_reads``, before two keys: it holds another channel than the one it was cleared of
# with the queue unread, so a message that names it may be from either
DOUBT = "?"
PORT_NAMES = Path("/dev/serial/by-id")
_told: weakref.WeakSet = weakref.WeakSet()  # connections whose kept-aside alert went out

UNPLACED = """
CREATE TABLE IF NOT EXISTS othex_unplaced (
    id INTEGER PRIMARY KEY,
    radio TEXT NOT NULL,
    slot INTEGER NOT NULL,
    text TEXT NOT NULL,
    sender_timestamp INTEGER,
    received_at INTEGER NOT NULL
)
"""


def _db():
    """The database the channel rows live in (so the memory follows it)."""
    from app.repository import channels as channel_repo

    return channel_repo.db


def radio_id(mc) -> str:
    info = getattr(mc, "self_info", None)
    key = info.get("public_key") if isinstance(info, dict) else None
    return key.lower() if isinstance(key, str) else ""


def link_of(mc) -> str:
    """Where a connection leads: with radios that share an identity, only this tells one
    from another. "" when it is not known."""
    known = getattr(mc, "othex_link", None)
    if isinstance(known, str):
        return known
    cx = getattr(getattr(mc, "connection_manager", None), "connection", None)
    host, port, address = (getattr(cx, name, None) for name in ("host", "port", "address"))
    if isinstance(host, str):
        link = f"tcp:{host.strip().lower()}:{port}"
    elif isinstance(address, str):
        link = f"ble:{address.lower()}"
    elif isinstance(port, str):
        link = f"serial:{_plug(port)}"
    else:
        return ""
    mc.othex_link = link  # for good: an unplugged radio has no name any more
    return link


def _plug(port: str) -> str:
    """The lasting name of a serial port: its number changes when a radio is plugged in."""
    try:
        for name in sorted(PORT_NAMES.iterdir()):
            if name.resolve() == Path(port).resolve():
                return name.name
    except OSError:
        pass
    return port


def _who(mc) -> str:
    """Whose slots a connection tells. Radios may share an identity, so what one says of
    its slots counts for messages from the same place only: the main radio or one extra
    radio (``othex_extra`` is its row id), at the same address."""
    key = radio_id(mc)
    return f"{key}:{_reader(mc)}" if key else ""


def _saved(mc, link: str = "") -> str:
    return f"slots_before_clear:{radio_id(mc)}:{link}"


async def _saves(mc) -> dict[str, dict]:
    """What was saved for a main radio with this identity, by the address it was at. An
    address that has read out its queue since is in ``read``: the row says nothing for a
    radio there any more, but still does for one at the address it was saved for."""
    try:
        async with _db().readonly() as conn:
            rows = await _values(conn, _saved(mc))
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return {}
    link = link_of(mc)
    return {name: row for name, row in rows.items() if link not in row["read"]}


async def load(mc) -> dict[int, str]:
    """What the slots of this radio held before they were cleared, its queue unread: a
    channel, or FREE when two addresses say different ones.

    Only the main radio's slots are cleared. An extra radio with the identity they were
    saved under may be that radio, moved, or another one; nothing tells which, or what
    the slots were used for since. So an extra radio files no message by them: it only
    knows by them that a slot is reserved, or a message may be from two channels."""
    memory: dict[int, str] = {}
    for row in (await _saves(mc)).values():
        for idx, key in row["slots"].items():
            slot = int(idx)
            memory[slot] = key if memory.get(slot, key) == key else FREE
    return memory


async def save(mc, slots: dict[int, str]) -> None:
    """Call before clearing ``slots``. Raises when it could not be saved: clear nothing."""
    if not slots:
        return
    name = _saved(mc, link_of(mc))
    async with _db().tx() as conn:  # read and written as one, like all of these rows
        await conn.execute(SCHEMA)
        row = (await _values(conn, name)).get(name, {"slots": {}, "read": [], "doubt": False})
        # another address that read out its queue may have been this radio, moved
        doubt = row["doubt"] or bool(row["read"])
        held = {**row["slots"], **{str(idx): key for idx, key in slots.items()}}
        await _put(conn, name, {"slots": held, "read": [], "doubt": doubt})


async def _values(conn, prefix: str) -> dict:
    async with conn.execute(
        "SELECT key, value FROM othex_settings WHERE substr(key, 1, ?) = ?",
        (len(prefix), prefix),
    ) as cur:
        return {row[0]: json.loads(row[1]) for row in await cur.fetchall()}


async def _put(conn, name: str, value) -> None:
    await conn.execute(
        "INSERT INTO othex_settings (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
        "updated_at = excluded.updated_at",
        (name, json.dumps(value), int(time.time())),
    )


async def note_extra(mc) -> None:
    """The radio these slots are saved for may be this extra one, moved: they may be given
    to other channels and cleared again meanwhile. Call before its queue is read. Raises
    when it cannot be saved."""
    async with _db().tx() as conn:
        await conn.execute(SCHEMA)
        for name, row in (await _values(conn, _saved(mc))).items():
            await _put(conn, name, {**row, "doubt": True})


async def in_doubt(mc) -> bool:
    """Whether a slot of the main radio that is empty now may have held another channel
    than the saved one since: a radio with its identity was connected as an extra one, or
    the main radio is or was connected at another address than they were saved for."""
    own = _saved(mc, link_of(mc))
    return any(
        name != own or row["doubt"] or row["read"] for name, row in (await _saves(mc)).items()
    )


def _filled(mc, who: str = "") -> str:
    return f"slots_filled:{radio_id(mc)}:{who}"


def _reader(mc) -> str:
    """The main radio or an extra one, and its address: at another one it may be another
    radio, whose queue nobody read."""
    extra = getattr(mc, "othex_extra", None)
    return f"{extra if isinstance(extra, int) else 'main'}@{link_of(mc)}"


async def _fills(mc) -> dict[str, dict]:
    try:
        async with _db().readonly() as conn:
            return await _values(conn, _filled(mc))
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return {}


async def filled(mc) -> set[int]:
    """Slots that were empty, and that a send was given while messages the radio kept were
    still unread. One of those may name such a slot by a channel nobody knows any more, so
    what the slot holds now does not tell its channel.

    They count for every connection of a radio with this identity (an extra radio may be
    the main one by now, or the other way round) until that one has read out its queue."""
    who = _reader(mc)
    return {
        i for fill in (await _fills(mc)).values() if who not in fill["read"] for i in fill["slots"]
    }


async def fill(mc, slot: int) -> None:
    """Call before a send loads ``slot`` with the queue unread. Raises when it cannot be
    saved: load nothing then."""
    name = _filled(mc, _reader(mc))
    async with _db().tx() as conn:  # read and written as one: see ``forget_filled``
        await conn.execute(SCHEMA)
        noted = (await _values(conn, name)).get(name, {"slots": []})
        await _put(conn, name, {"slots": sorted({slot, *noted["slots"]}), "read": []})


async def forget_filled(mc) -> None:
    """This connection has read out its queue. What another one with the same identity
    noted stays, for that one: it may be another radio, with a queue of its own."""
    own, who = _filled(mc, _reader(mc)), _reader(mc)
    try:
        if all(who in noted["read"] for noted in (await _fills(mc)).values()):
            return
        async with _db().tx() as conn:
            # as they are now: another radio may have noted a slot just before this
            for name, noted in (await _values(conn, _filled(mc))).items():
                if who in noted["read"]:
                    continue
                if name == own:
                    await conn.execute("DELETE FROM othex_settings WHERE key = ?", (name,))
                else:
                    await _put(conn, name, {**noted, "read": [*noted["read"], who]})
    except Exception:  # messages are kept aside for longer than needed
        logger.warning("Could not forget the slots filled before a queue was read", exc_info=True)


async def stored_under(text: str, sender_timestamp: int | None) -> str | None:
    """The channel the raw packet of a message told, if it was stored from one."""
    if sender_timestamp is None:
        return None
    async with _db().readonly() as conn:
        async with conn.execute(
            # by channel, which the index on message texts starts with
            "SELECT m.conversation_key FROM messages m WHERE m.type = 'CHAN' "
            "AND m.conversation_key IN (SELECT key FROM channels) AND m.text = ? "
            "AND COALESCE(m.sender_timestamp, 0) = ? "
            "AND EXISTS (SELECT 1 FROM raw_packets r WHERE r.message_id = m.id) LIMIT 2",
            (text, sender_timestamp),
        ) as cur:
            rows = list(await cur.fetchall())
    return rows[0][0] if len(rows) == 1 else None


async def forget(mc) -> None:
    """The main radio's queue is read out: no message names a slot by what it held before.

    Never for an extra radio: the main one may have the same identity, and messages in
    its queue."""
    await forget_filled(mc)
    link = link_of(mc)
    try:
        if not await _saves(mc):
            return
        async with _db().tx() as conn:
            for name, row in (await _values(conn, _saved(mc))).items():
                if name == _saved(mc, link):
                    await conn.execute("DELETE FROM othex_settings WHERE key = ?", (name,))
                elif link not in row["read"]:
                    # what was saved at another address stays, for the radio there
                    await _put(conn, name, {**row, "read": [*row["read"], link]})
    except Exception:  # it only keeps slots reserved for longer than needed
        logger.warning("Could not forget the slots of a queue that is read out", exc_info=True)


def note_connection(mc) -> dict[int, str]:
    """Remember the order of a radio's connections; returns what this one said so far."""
    reads = _reads.setdefault(_who(mc), [])
    for ref, known in reads:
        if ref() is mc:
            return known
    while reads and reads[0][0]() is None:
        reads.pop(0)  # nothing can wait for it any more
    reads.append((weakref.ref(mc), {}))
    return reads[-1][1]


def note_read(mc, idx: int, said: str) -> None:
    """What this connection said about a slot: a key, FREE or ABSENT. The first answer
    that is no denial counts: the slot may go to another channel after it."""
    known = note_connection(mc)
    if known.get(idx, ABSENT) == ABSENT:
        known[idx] = said


def either(now: str, before: str) -> str:
    return f"{DOUBT}{now.upper()}{before.upper()}"


def keys_of(said: str) -> list[str]:
    """The channel, or both when it may be either (see ``either``); the other one is FREE
    when nothing tells which it is."""
    if not said.startswith(DOUBT):
        return [said]
    return [said[1:33], said[33:]]


def note_memory(mc, memory: dict[int, str], filled: Iterable[int] = ()) -> None:
    """What the slots held before they were cleared, and which were filled with the queue
    unread, against what this connection said."""
    known = note_connection(mc)
    for idx in filled:
        if len(said := known.get(idx, "")) == 32:
            known[idx] = either(said, FREE)
    for idx, before in memory.items():
        said = known.get(idx, "")
        if len(said) == 32 and said != before.upper():  # another key
            known[idx] = either(said, before)


CHANGED = "was given to another channel while messages waited"
UNREAD = "could not be read before the radio was let go"
UNKNOWN = "could not be read"
EMPTY = "holds no channel any more"


async def prune_unplaced(now: float) -> int:
    """Drop messages kept aside past their keep window, and the oldest past the limit."""
    async with _db().tx() as conn:
        await conn.execute(UNPLACED)
        cur = await conn.execute(
            "DELETE FROM othex_unplaced WHERE received_at < ? OR id <= "
            "(SELECT id FROM othex_unplaced ORDER BY id DESC LIMIT 1 OFFSET ?)",
            (int(now) - UNPLACED_KEEP_DAYS * 86400, UNPLACED_KEEP_MAX),
        )
        gone = cur.rowcount
        await cur.close()
    return gone


async def keep_aside(
    mc, idx: int, text: str, sender_timestamp: int | None, why: str = CHANGED
) -> None:
    """Keep a queued message whose channel is not certain out of all of them: one may be
    private and the other public. Raises when it could not be kept."""
    async with _db().tx() as conn:
        await conn.execute(UNPLACED)
        await conn.execute(
            # once: whoever was cancelled just as this was saved tries again
            "INSERT INTO othex_unplaced (radio, slot, text, sender_timestamp, received_at) "
            "SELECT ?1, ?2, ?3, ?4, ?5 WHERE NOT EXISTS (SELECT 1 FROM othex_unplaced WHERE "
            "radio IS ?1 AND slot = ?2 AND text = ?3 AND sender_timestamp IS ?4)",
            (radio_id(mc), idx, text, sender_timestamp, int(time.time())),
        )
    logger.warning("A message for channel slot %d was kept aside: the slot %s", idx, why)
    if mc not in _told:
        _told.add(mc)
        from app.websocket import broadcast_error

        broadcast_error(
            "Queued messages kept aside",
            f"Channel slot {idx} of the radio {why}, so the channel of its messages is not "
            "certain. They are in no channel.",
        )


async def keep_unplaced(mc, event, why: str = UNREAD) -> bool:
    """Keep a message that could not be stored, when nothing will ask for its slot again.
    False for a direct message: it has no slot, and is stored or lost."""
    payload = event.payload or {}
    idx = payload.get("channel_idx")
    if not isinstance(idx, int):
        return False
    text, sent = payload.get("text", ""), payload.get("sender_timestamp")
    if await stored_under(text, sent) is None:  # else its raw packet told the channel
        await keep_aside(mc, idx, text, sent, why)
    placed(mc, idx)
    return True


def slot_of_radio_that_left(mc, idx: int) -> str:
    """The channel a message from slot ``idx`` of ``mc`` belongs to: a key, "" while that is
    not known yet, both (``either``) when it may be from two, FREE when the slot was empty
    at the next connection that knows it, or ABSENT when it was only denied since.

    What ``mc`` itself said does not count: what still holds of it is in its tap, and the
    slot may have gone to another channel since the rest."""
    seen = denied = False
    for ref, known in _reads.get(_who(mc), []):
        if ref() is mc:
            seen = True
            continue
        said = known.get(idx, "") if seen else ""
        if said and said != ABSENT:
            return said
        denied = denied or said == ABSENT
    return ABSENT if denied else ""


def want(mc, idx: int) -> None:
    _wanted.setdefault(_who(mc), set()).add(idx)


def wanted(mc) -> set[int]:
    return set(_wanted.get(_who(mc), ()))


def placed(mc, idx: int) -> None:
    """The message that waited for this slot has its channel."""
    _wanted.get(_who(mc), set()).discard(idx)


def keep_given_keys() -> None:
    """Make the library load a channel with exactly the key it is given.

    It swaps the key of every channel named "#..." for the one made from its name, but a
    radio may hold a private channel under such a name."""
    from meshcore import EventType
    from meshcore.commands.device import DeviceCommands

    library: Any = DeviceCommands.set_channel
    if getattr(library, "__othex_keeps_key__", False):
        return

    async def set_channel(self, channel_idx, channel_name, channel_secret=None):
        if channel_secret is None or not channel_name.startswith("#"):
            return await library(self, channel_idx, channel_name, channel_secret)
        if len(channel_secret) != 16:
            raise ValueError("Channel secret must be exactly 16 bytes")
        name = channel_name.encode("utf-8")[:32].ljust(32, b"\x00")
        data = b"\x20" + channel_idx.to_bytes(1, "little") + name + bytes(channel_secret)
        return await self.send(data, [EventType.OK, EventType.ERROR])

    set_channel.__othex_keeps_key__ = True  # type: ignore[attr-defined]
    DeviceCommands.set_channel = set_channel
