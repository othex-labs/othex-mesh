"""Othex: put one channel on the radio, or clear one channel's slot, when the operator asks.

Protected radio mode (MESHCORE_OTHEX_PROTECT_RADIO) never writes a channel slot on
its own: command 32 is refused at the command choke point (readonly.py). These
routes are the one exception, and only for the single slot the operator confirmed:

* Put on radio: a fresh read of every slot, then the channel is written into the
  slot he confirmed, only if that slot is still empty in the strict sense (the radio
  answered for that exact slot with no name and an all-zero key). Already on the
  radio: nothing is written. Any slot unread or unclear: nothing is written.
* Clear from radio: a fresh read of that one slot must show exactly this channel's
  key; then an empty name and an all-zero key are written. Slot 0 and the
  canonical Public channel are never cleared.

Both read the slot back after the write and only then update the slot map. The
write passes the guard through a one-shot allowance bound to this request's task,
this radio's command handler and the exact command bytes (readonly.allow_one_slot_write).

Dismissed radio channels: deleting a channel in the app while a radio still holds
it leaves a marker (by key, for every radio), so the slot sync does not add it back.
Adding the channel again in the app, or Restore, removes the marker.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, StrictInt

from app.config import settings
from app.othex import readonly
from app.othex.queue_tap import queue_tap

logger = logging.getLogger(__name__)
audit = logging.getLogger("othex.audit")

router = APIRouter(prefix="/channels", tags=["othex"])  # under /api/othex

SET_CHANNEL = 32
NAME_FIELD = 32
NAME_MAX_BYTES = 31  # leave room for the firmware's terminating zero
SECRET_LEN = 16
SLOT_READ_TRIES = 3
SLOTS_EVENT = "othex_channel_slots"

FULL_DETAIL = "The radio's channel slots are full. Free one on the radio first."
UNREAD_DETAIL = (
    "Some of the radio's channel slots could not be read, so nothing was written. "
    "Try again in a moment."
)
NOT_PROTECTED_DETAIL = (
    "Not needed in this mode: the server loads channels onto the radio by itself."
)
CHANGED_DETAIL = (
    "A different radio is connected than the one you confirmed. Nothing was written. Try again."
)
KEY_RE = re.compile(r"^[0-9A-F]{32}$")


# ====================================================================== dismissed markers

SCHEMA = """
CREATE TABLE IF NOT EXISTS othex_dismissed_channels (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    dismissed_at INTEGER NOT NULL
);
"""

_schema_db: object | None = None  # the database the table was last ensured in


def _db():
    """The database the channel rows live in (so markers follow it, tests included)."""
    from app.repository import channels as channel_repo

    return channel_repo.db


async def ensure_schema() -> None:
    async with _db().tx() as conn:
        await conn.executescript(SCHEMA)


async def _with_table(fn):
    """Run fn(db) with the marker table in place (no cache: every answer is the DB's)."""
    global _schema_db
    db = _db()
    if _schema_db is not db:
        await ensure_schema()
        _schema_db = db
    try:
        return await fn(db)
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        await ensure_schema()  # same wrapper, another database file
        return await fn(db)


def reset_cache() -> None:
    """Ensure the table again on next use (tests swap databases)."""
    global _schema_db
    _schema_db = None
    _main_extra.update(mc=None, unknown=set(), dup={})


async def is_dismissed(key: str) -> bool:
    async def q(db) -> bool:
        async with db.readonly() as conn:
            async with conn.execute(
                "SELECT 1 FROM othex_dismissed_channels WHERE key = ?", (key.upper(),)
            ) as cur:
                return await cur.fetchone() is not None

    try:
        return await _with_table(q)
    except Exception:  # never let a marker lookup break a radio sync
        logger.exception("Othex: could not read dismissed channel markers")
        return False


async def dismiss(key: str, name: str) -> None:
    async def q(db) -> None:
        async with db.tx() as conn:
            await conn.execute(
                "INSERT INTO othex_dismissed_channels (key, name, dismissed_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET name = excluded.name, "
                "dismissed_at = excluded.dismissed_at",
                (key.upper(), name, int(time.time())),
            )

    await _with_table(q)


async def forget(key: str) -> None:
    async def q(db) -> None:
        async with db.tx() as conn:
            await conn.execute("DELETE FROM othex_dismissed_channels WHERE key = ?", (key.upper(),))

    await _with_table(q)


async def list_dismissed() -> list[dict]:
    async def q(db) -> list[dict]:
        async with db.readonly() as conn:
            async with conn.execute(
                "SELECT key, name, dismissed_at FROM othex_dismissed_channels "
                "ORDER BY dismissed_at DESC"
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    return await _with_table(q)


async def note_channel_deleted(key: str) -> None:
    """Core DELETE /api/channels/{key} hook: keep a radio channel from coming back.

    Marked when a radio's slot map holds the key, the channel came from a radio
    slot (on_radio), or some radio's slots are not known right now (offline or
    still starting), since that radio may hold it. A channel only ever added in
    the app, with every radio's slots known, leaves no marker. If the marker cannot
    be saved, nothing is deleted (it would come back on the next slot sync).
    """
    from app.repository import ChannelRepository

    key = key.upper()
    channel = await ChannelRepository.get_by_key(key)
    if channel is None:
        return
    try:
        held = bool(_radios_holding(key))
        unsure = not _all_slot_maps_known()
    except Exception:
        logger.exception("Othex: could not check the radios' slot maps")
        held, unsure = False, True
    if not (held or channel.on_radio or unsure):
        return
    try:
        await dismiss(key, channel.name)
    except Exception:
        logger.exception("Othex: could not mark a deleted radio channel")
        raise HTTPException(
            status_code=503,
            detail="Could not note that this channel stays out of the app, so nothing was "
            "deleted. Try again.",
        ) from None
    logger.info(
        "Othex: channel %s deleted in the app; marked so slot sync keeps it out", channel.name
    )


# ====================================================================== slot maps


def _primary_rt():
    from app.services.radio_runtime import radio_runtime

    return radio_runtime


def _manager():
    from app.othex import radios

    return radios.manager


def _main_slot_map() -> dict[str, int]:
    """Key -> slot the main radio holds (from the last slot read; no radio access)."""
    rt = _primary_rt()
    try:
        out: dict[str, int] = {}
        for key, slot in rt.get_channel_send_cache_snapshot():
            out.setdefault(str(key).upper(), int(slot))
        return out
    except Exception:
        return {}


def _link_slot_map(link) -> dict[str, int]:
    return {str(k).upper(): int(v) for k, v in dict(link.slot_by_key).items()}


def _radios_holding(key: str) -> list[tuple[int | None, int]]:
    """(radio id, slot) for every radio whose slot map holds the key."""
    key = key.upper()
    out: list[tuple[int | None, int]] = []
    mgr = _manager()
    main = _main_slot_map()
    if key in main:
        out.append((mgr.primary_id, main[key]))
    for rid, link in list(mgr.links.items()):
        slot = link.slot_by_key.get(key)
        if slot is not None:
            out.append((rid, int(slot)))
    return out


def _all_slot_maps_known() -> bool:
    """Every radio of the profile is connected with its slots read."""
    mgr = _manager()
    rt = _primary_rt()
    main_known = bool(
        getattr(rt, "is_connected", False)
        and not getattr(rt, "is_setup_in_progress", False)
        and getattr(rt, "device_info_loaded", False)
    )
    links_known = all(bool(link.online and link.ready) for link in list(mgr.links.values()))
    return main_known and links_known


# ====================================================================== targets

# What the main radio's send cache cannot hold (it keeps one slot per key and
# no empty list): slots whose write was not confirmed, and second slots holding
# a key already mapped. Tied to one connection; a new connection starts clean.
_main_extra: dict[str, Any] = {"mc": None, "unknown": set(), "dup": {}}


def _main_extra_for(runtime: Any) -> dict[str, Any]:
    mc = getattr(runtime, "meshcore", None)
    if _main_extra["mc"] is not mc:
        _main_extra.update(mc=mc, unknown=set(), dup={})
    return _main_extra


class _Target:
    """The radio a request is for: its runtime, label and slot-map updates."""

    def __init__(self, radio_id: int | None, runtime: Any, link: Any, label: str) -> None:
        self.radio_id = radio_id
        self.runtime = runtime
        self.link = link  # None for the main radio
        self.label = label

    @property
    def is_main(self) -> bool:
        return self.link is None

    def slot_count(self) -> int:
        if self.is_main:
            from app.radio_sync import get_radio_channel_limit

            if not getattr(self.runtime, "device_info_loaded", False):
                raise HTTPException(
                    status_code=423, detail=f"{self.label} has not reported its slot count yet"
                )
            return get_radio_channel_limit(self.runtime.max_channels)
        if self.link.max_channels is None:
            raise HTTPException(
                status_code=409,
                detail=f"{self.label} did not report how many channel slots it has, "
                "so nothing is written",
            )
        return int(self.link.max_channels)

    def slot_map(self) -> dict[str, int]:
        return _main_slot_map() if self.is_main else _link_slot_map(self.link)

    def queue_held(self) -> str | None:
        """Why queued messages are being left on the radio, if they are.

        Queued channel messages name their channel by slot only; changing a slot
        while some wait on the radio could file them under the wrong channel.
        """
        if queue_tap(self.current_mc()) is not None:
            return "the radio is still handing over the messages it kept"
        if self.is_main:
            if settings.skip_post_connect_sync:
                return "the server is set to leave them (MESHCORE_SKIP_POST_CONNECT_SYNC)"
            reason = getattr(self.runtime, "othex_queue_halted", None)
            return reason if isinstance(reason, str) and reason else None
        if getattr(self.link, "drain_stopped", False):
            return "queued messages are being left on the radio"
        return None

    def current_mc(self) -> Any:
        """The connection in use right now, without touching the radio."""
        if self.is_main:
            return getattr(self.runtime, "meshcore", None)
        return getattr(self.link, "mc", None)

    def reconcile(self, slots: dict[int, tuple[str, dict | None]]) -> None:
        """Bring the slot map in line with a fresh read of every slot.

        Only slots that answered clearly (empty or a channel) change the map.
        """
        seen: dict[int, str | None] = {}
        truth: dict[str, int] = {}
        for idx in sorted(slots):
            state, payload = slots[idx]
            if state == "occupied" and payload is not None:
                key = _key_of(payload)
                seen[idx] = key
                truth.setdefault(key, idx)
            elif state == "empty":
                seen[idx] = None
        if self.is_main:
            rt = self.runtime
            extra = _main_extra_for(rt)
            for idx in sorted(slots):
                key = seen.get(idx)
                if idx not in seen:
                    extra["unknown"].add(idx)  # no clear answer: neither free nor known
                    extra["dup"].pop(idx, None)
                    continue
                extra["unknown"].discard(idx)
                if key is not None and truth.get(key) != idx:
                    extra["dup"][idx] = key
                else:
                    extra["dup"].pop(idx, None)
            for key, slot in list(rt.get_channel_send_cache_snapshot()):
                key, slot = str(key).upper(), int(slot)
                if key not in truth and slot in seen and seen[slot] != key:
                    rt.invalidate_cached_channel_slot(key)
            for key, idx in truth.items():
                cached = rt.get_cached_channel_slot(key)
                if cached is None or seen.get(cached, key) != key:
                    self.note_loaded(key, idx)
            return
        link = self.link
        for idx, key in seen.items():
            if key is None:
                link.key_by_slot.pop(idx, None)
                link.slot_unknown.discard(idx)
                link.slot_empty.add(idx)
            else:
                link.key_by_slot[idx] = key
                link.slot_empty.discard(idx)
                link.slot_unknown.discard(idx)
        link.remap_slots()

    def slot_map_known(self) -> bool:
        if self.is_main:
            rt = self.runtime
            return bool(
                getattr(rt, "is_connected", False)
                and not getattr(rt, "is_setup_in_progress", False)
                and getattr(rt, "device_info_loaded", False)
            )
        return bool(self.link.online and self.link.ready)

    def note_loaded(self, key: str, slot: int) -> None:
        if self.is_main:
            extra = _main_extra_for(self.runtime)
            extra["unknown"].discard(slot)
            extra["dup"].pop(slot, None)
            self.runtime.note_channel_slot_loaded(key, slot)
            self.runtime.remember_pending_message_channel_slot(key, slot)
        else:
            self.link.set_slot(slot, key, prefer=True)

    def note_unknown(self, slot: int) -> None:
        """A write whose outcome is not confirmed: never treat the slot as free or as known."""
        if self.is_main:
            extra = _main_extra_for(self.runtime)
            extra["unknown"].add(slot)
            extra["dup"].pop(slot, None)
            snapshot = dict(self.runtime.get_channel_send_cache_snapshot())
            for key, s in snapshot.items():
                if int(s) == slot:
                    self.runtime.invalidate_cached_channel_slot(key)
            pending = getattr(self.runtime, "_pending_message_channel_key_by_slot", None)
            if isinstance(pending, dict):
                pending.pop(slot, None)
        else:
            self.link.key_by_slot.pop(slot, None)
            self.link.slot_empty.discard(slot)
            self.link.slot_unknown.add(slot)
            self.link.remap_slots()

    def note_cleared(self, key: str, slot: int) -> None:
        if self.is_main:
            extra = _main_extra_for(self.runtime)
            extra["unknown"].discard(slot)
            extra["dup"].pop(slot, None)
            if self.runtime.get_cached_channel_slot(key) == slot:
                self.runtime.invalidate_cached_channel_slot(key)
            pending = getattr(self.runtime, "_pending_message_channel_key_by_slot", None)
            if isinstance(pending, dict):
                pending.pop(slot, None)
        else:
            self.link.key_by_slot.pop(slot, None)
            self.link.slot_unknown.discard(slot)
            self.link.slot_empty.add(slot)
            self.link.remap_slots()


async def _label_for(radio_id: int | None, fallback: str) -> str:
    from app.othex import radio_store as store

    row = await store.get_radio(radio_id) if radio_id is not None else None
    label = (row or {}).get("label") or fallback
    name = (row or {}).get("name")
    return f"{label} ({name})" if name and name != label else label


async def resolve_target(radio_id: int | None) -> _Target:
    """The radio the UI picked; none picked means the main radio."""
    mgr = _manager()
    primary = mgr.primary_id
    if radio_id is None or radio_id == primary:
        rt = _primary_rt()
        if primary is not None:
            mgr.pick_for_channel(primary)  # 423 when the main radio is offline
        rt.require_connected()
        return _Target(primary, rt, None, await _label_for(primary, "Main radio"))
    mgr.pick_for_channel(radio_id)  # 404 unknown, 423 offline or still starting
    link = mgr.links[radio_id]
    link.runtime.require_connected()
    return _Target(radio_id, link.runtime, link, await _label_for(radio_id, link.label))


# ====================================================================== strict slot reads


def slot_state(payload: dict) -> str:
    from app.othex.radios import _slot_state

    return _slot_state(payload)


async def read_slot(mc, idx: int) -> tuple[str, dict | None]:
    """('empty' | 'occupied' | 'absent' | 'unknown', payload for occupied).

    Only an answer for exactly this slot counts. Empty means no name AND an
    all-zero 16-byte key; anything unclear is unknown.
    """
    from meshcore import EventType

    from app.othex.radios import SLOT_NOT_FOUND

    for _ in range(SLOT_READ_TRIES):
        try:
            res = await mc.commands.get_channel(idx)
        except Exception:  # noqa: BLE001
            continue
        if res is None:
            continue
        payload = res.payload if isinstance(res.payload, dict) else {}
        if res.type == EventType.ERROR:
            if payload.get("error_code") == SLOT_NOT_FOUND:
                return "absent", None
            continue
        if res.type != EventType.CHANNEL_INFO or payload.get("channel_idx") != idx:
            continue
        state = slot_state(payload)
        if state != "unknown":
            return state, (payload if state == "occupied" else None)
    return "unknown", None


def device_of(mc: Any) -> str | None:
    """The connected radio's identity (its public key), from the connection; no radio read."""
    info = getattr(mc, "self_info", None) if mc is not None else None
    key = info.get("public_key") if isinstance(info, dict) else None
    return key.lower() if isinstance(key, str) and key else None


def _key_of(payload: dict | None) -> str:
    if payload is None:
        return ""
    return bytes(payload["channel_secret"]).hex().upper()


def _name_of(payload: dict | None) -> str:
    if payload is None:
        return ""
    return str(payload.get("channel_name") or "").strip("\x00")


async def scan(mc, count: int) -> dict[int, tuple[str, dict | None]]:
    """Read every slot. A slot the radio says it lacks counts only past its last real slot."""
    slots = {idx: await read_slot(mc, idx) for idx in range(count)}
    present = [i for i, (s, _) in slots.items() if s != "absent"]
    last = max(present) if present else -1
    for idx in range(last):
        if slots[idx][0] == "absent":  # a gap inside the radio's slots: not a clear answer
            slots[idx] = ("unknown", None)
    return slots


def _plan(slots: dict[int, tuple[str, dict | None]], key: str) -> dict:
    """What a put would do, from a fresh scan."""
    holding = [i for i, (s, p) in slots.items() if s == "occupied" and _key_of(p) == key]
    if holding:
        return {"on_radio": True, "slot": holding[0]}
    if any(s == "unknown" for s, _ in slots.values()):
        raise HTTPException(status_code=409, detail=UNREAD_DETAIL)
    empty = [i for i, (s, _) in slots.items() if s == "empty"]
    if not empty:
        raise HTTPException(status_code=409, detail=FULL_DETAIL)
    return {"on_radio": False, "slot": empty[0]}


# ====================================================================== the write


def set_channel_frame(slot: int, name: str, secret: bytes) -> bytes:
    """Command 32 exactly as the companion protocol (and meshcore_py) encodes it."""
    name_bytes = name.encode("utf-8")
    if len(name_bytes) > NAME_FIELD or len(secret) != SECRET_LEN or not 0 <= slot <= 255:
        raise ValueError("bad slot write")
    return bytes([SET_CHANNEL, slot]) + name_bytes.ljust(NAME_FIELD, b"\x00") + bytes(secret)


async def _write_slot(mc, frame: bytes) -> str:
    """Send one command-32 frame through the guard with a one-shot allowance.

    'ok', 'refused' (the radio said no) or 'unsure' (no clear answer: the write may
    or may not have happened; never sent again, the caller reads the slot back).
    """
    from meshcore import EventType

    try:
        with readonly.allow_one_slot_write(mc.commands, frame):
            result = await mc.commands.send(frame, [EventType.OK, EventType.ERROR])
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("Othex: no clear answer to a channel slot write", exc_info=True)
        return "unsure"
    if result is None:
        return "unsure"
    if result.type == EventType.OK:
        return "ok"
    if result.type == EventType.ERROR:
        payload = result.payload if isinstance(result.payload, dict) else {}
        if payload.get("reason") in ("read_only", "protected"):  # our own guard said no
            return "refused"
        return "refused" if "error_code" in payload or "code_string" in payload else "unsure"
    return "unsure"


async def _write_and_confirm(
    mc, target: _Target, slot: int, frame: bytes, confirmed, what: str, channel_name: str
) -> None:
    """Write one slot, then read it back. Any exit short of a confirmed readback,
    cancellation included, leaves the slot marked unknown (never free, never known)."""
    done = False
    audit.info("%s attempt: channel=%s slot=%d radio=%s", what, channel_name, slot, target.label)
    try:
        outcome = await _write_slot(mc, frame)
        if outcome == "refused":
            audit.warning(
                "%s refused by the radio: channel=%s slot=%d radio=%s",
                what,
                channel_name,
                slot,
                target.label,
            )
            raise HTTPException(status_code=502, detail="The radio refused the write")
        state, payload = await read_slot(mc, slot)  # also after an unclear answer
        if not confirmed(state, payload):
            audit.warning(
                "%s not confirmed (%s answer, readback %s): channel=%s slot=%d radio=%s",
                what,
                outcome,
                state,
                channel_name,
                slot,
                target.label,
            )
            raise HTTPException(
                status_code=502,
                detail=f"The radio did not confirm the write in slot {slot}. "
                "Check the channel on the radio.",
            )
        done = True
        audit.info(
            "%s: channel=%s slot=%d radio=%s%s",
            what,
            channel_name,
            slot,
            target.label,
            "" if outcome == "ok" else " (confirmed by readback)",
        )
    finally:
        if not done:
            target.note_unknown(slot)


def _check_mode() -> None:
    from app.othex.hooks import READ_ONLY_DETAIL

    if readonly.enabled():
        raise HTTPException(status_code=409, detail=READ_ONLY_DETAIL)
    if not readonly.protect_enabled():
        raise HTTPException(status_code=409, detail=NOT_PROTECTED_DETAIL)


def _norm_key(key: str) -> str:
    key = key.upper()
    if not KEY_RE.fullmatch(key):
        raise HTTPException(status_code=422, detail="A channel key is 32 hex characters")
    return key


def _check_device(target: _Target, mc: Any, device: str | None) -> None:
    """The radio connected now is the one the operator confirmed for.

    No identity on either side is a refusal too: a write is never let through
    on a radio nobody confirmed.
    """
    now = device_of(mc)
    if not device or now is None or now != device.strip().lower():
        raise HTTPException(status_code=409, detail=CHANGED_DETAIL)


def _check_queue(target: _Target) -> None:
    reason = target.queue_held()
    if reason:
        raise HTTPException(
            status_code=409,
            detail=f"Messages are waiting on {target.label} that have not been read "
            f"({reason}). Its channel slots are not changed until they are, so each keeps "
            "its channel. Nothing was written.",
        )


def _broadcast_slots(target: _Target) -> None:
    try:
        from app.websocket import broadcast_event

        broadcast_event(SLOTS_EVENT, {"radio_id": target.radio_id})
    except Exception:
        logger.debug("slot map broadcast skipped", exc_info=True)


async def _set_on_radio_flag(key: str, value: bool) -> None:
    from app.repository import ChannelRepository
    from app.websocket import broadcast_event

    try:
        async with _db().tx() as conn:
            await conn.execute(
                "UPDATE channels SET on_radio = ? WHERE key = ?", (1 if value else 0, key)
            )
        channel = await ChannelRepository.get_by_key(key)
        if channel is not None:
            broadcast_event("channel", channel.model_dump())
    except Exception:
        logger.exception("Othex: could not update the channel's on-radio flag")


# ====================================================================== routes


class PlanRequest(BaseModel):
    radio_id: StrictInt | None = Field(default=None, ge=1, le=2**63 - 1)


class SlotRequest(BaseModel):
    radio_id: StrictInt | None = Field(default=None, ge=1, le=2**63 - 1)
    slot: StrictInt = Field(ge=0, le=255, description="The slot the operator confirmed")
    device: str = Field(
        min_length=1,
        max_length=128,
        description="The connected radio's public key the operator confirmed for",
    )


class PutRequest(SlotRequest):
    name: str = Field(
        min_length=1, max_length=128, description="The channel name the operator confirmed"
    )


RENAMED_DETAIL = (
    "The channel was renamed in the app since you confirmed. Nothing was written. Try again."
)


@router.get("/radio-slots")
async def radio_slots(
    radio_id: int | None = Query(default=None, ge=1, le=2**63 - 1),
) -> dict:
    """The slot map from the last slot read (no radio access), for on/not-on-radio badges."""
    mgr = _manager()
    if radio_id is None or radio_id == mgr.primary_id:
        target = _Target(mgr.primary_id, _primary_rt(), None, "Main radio")
    else:
        link = mgr.links.get(radio_id)
        if link is None:
            raise HTTPException(status_code=404, detail="No such radio in this profile")
        target = _Target(radio_id, link.runtime, link, link.label)
    try:
        known = target.slot_map_known()
        slots = target.slot_map() if known else {}
    except Exception:
        known, slots = False, {}
    try:
        label = await _label_for(target.radio_id, target.label)
    except Exception:
        label = target.label
    try:
        device = device_of(target.current_mc()) if known else None
    except Exception:
        device = None
    return {
        "radio_id": target.radio_id,
        "radio_label": label,
        "device": device,
        "known": known,
        "protect_radio": readonly.protect_enabled(),
        "read_only": readonly.enabled(),
        "slots": slots,
        **_slot_layout(target, known, slots),
    }


def _slot_layout(target: _Target, known: bool, slots: dict[str, int]) -> dict:
    """Othex slot map: how many slots, which are empty and which could not be read.

    From the last slot read only (no radio access). The main radio does not keep
    a list of empty slots, so its unmapped slots count as empty only while its
    slot read is complete (queue not held); otherwise they are unknown.
    """
    try:
        count = target.slot_count() if known else None
    except Exception:
        count = None
    if count is None:
        return {"slot_count": None, "empty": [], "unknown": [], "complete": False, "others": {}}
    used = set(slots.values())
    if target.is_main:
        extra = _main_extra_for(target.runtime)
        others = {
            int(i): str(k) for i, k in extra["dup"].items() if int(i) < count and int(i) not in used
        }
        used |= set(others)
        failed = sorted(int(i) for i in extra["unknown"] if int(i) < count and int(i) not in used)
        rest = [i for i in range(count) if i not in used and i not in failed]
        clear = target.queue_held() is None
        return {
            "slot_count": count,
            "empty": rest if clear else [],
            "unknown": failed if clear else sorted(rest + failed),
            "complete": clear and not failed,
            "others": {str(i): k for i, k in sorted(others.items())},
        }
    link = target.link
    others = {
        int(i): str(k).upper()
        for i, k in dict(link.key_by_slot).items()
        if int(i) < count and int(i) not in used
    }
    used |= set(others)
    unknown = sorted(int(i) for i in link.slot_unknown if int(i) < count and int(i) not in used)
    empty = sorted(int(i) for i in link.slot_empty if int(i) < count and int(i) not in used)
    # slots neither mapped, empty nor failed were never reached: unknown too
    seen = used | set(empty) | set(unknown)
    unknown = sorted(set(unknown) | {i for i in range(count) if i not in seen})
    return {
        "slot_count": count,
        "empty": empty,
        "unknown": unknown,
        "complete": bool(link.slots_complete) and not unknown,
        "others": {str(i): k for i, k in sorted(others.items())},
    }


async def _channel(key: str):
    """The app's channel, checked so the radio can hold exactly its name and key."""
    from app.repository import ChannelRepository

    channel = await ChannelRepository.get_by_key(key)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")
    name = channel.name
    if len(name.encode("utf-8")) > NAME_MAX_BYTES:
        raise HTTPException(
            status_code=422,
            detail=f"The channel name is longer than the radio holds ({NAME_MAX_BYTES} bytes)",
        )
    if not name.strip():
        raise HTTPException(status_code=422, detail="The channel has no name")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise HTTPException(
            status_code=422, detail="The channel name has characters the radio cannot hold"
        )
    if key == "0" * (SECRET_LEN * 2):
        raise HTTPException(status_code=422, detail="This channel has no key to put on the radio")
    return channel


@router.post("/{key}/put-on-radio/plan")
async def put_on_radio_plan(key: str, body: PlanRequest | None = None) -> dict:
    """Read every slot (reads only) and say which empty slot a put would use."""
    _check_mode()
    key = _norm_key(key)
    channel = await _channel(key)
    target = await resolve_target(body.radio_id if body else None)
    async with target.runtime.radio_operation("othex_put_on_radio_plan") as mc:
        count = target.slot_count()
        slots = await scan(mc, count)
        target.reconcile(slots)
        plan = _plan(slots, key)
        if not plan["on_radio"]:
            _check_queue(target)
        device = device_of(mc)
    _broadcast_slots(target)
    return {
        "radio_id": target.radio_id,
        "radio_label": target.label,
        "channel_name": channel.name,
        "device": device,
        **plan,
    }


@router.post("/{key}/put-on-radio")
async def put_on_radio(key: str, body: PutRequest) -> dict:
    """Write this channel into the confirmed slot, only if it is still empty."""
    _check_mode()
    key = _norm_key(key)
    from app.repository import ChannelRepository

    channel = await _channel(key)
    if channel.name != body.name:
        raise HTTPException(status_code=409, detail=RENAMED_DETAIL)
    secret = bytes.fromhex(key)
    target = await resolve_target(body.radio_id)
    async with target.runtime.radio_operation("othex_put_on_radio") as mc:
        _check_device(target, mc, body.device)
        count = target.slot_count()
        if body.slot >= count:
            raise HTTPException(status_code=409, detail=f"The radio has no slot {body.slot}")
        slots = await scan(mc, count)  # fresh, right before the write
        target.reconcile(slots)
        plan = _plan(slots, key)
        if plan["on_radio"]:
            result = {"status": "already", "slot": plan["slot"]}
        else:
            _check_queue(target)
            state, _ = slots[body.slot]
            if state != "empty":
                raise HTTPException(
                    status_code=409,
                    detail=f"Slot {body.slot} is no longer empty on the radio. Nothing was "
                    "written. Try again.",
                )
            # the scan took a while: read the confirmed slot once more just before writing
            state, _ = await read_slot(mc, body.slot)
            if state != "empty":
                raise HTTPException(
                    status_code=409,
                    detail=f"Slot {body.slot} is no longer empty on the radio. Nothing was "
                    "written. Try again.",
                )
            # deleted or renamed in the app while the slots were read: write nothing
            current = await ChannelRepository.get_by_key(key)
            if current is None or current.name != body.name:
                raise HTTPException(
                    status_code=409,
                    detail="The channel was changed or deleted in the app. Nothing was written.",
                )
            frame = set_channel_frame(body.slot, channel.name, secret)
            await _write_and_confirm(
                mc,
                target,
                body.slot,
                frame,
                lambda st, p: (
                    st == "occupied" and _key_of(p) == key and _name_of(p) == channel.name
                ),
                "put-on-radio",
                channel.name,
            )
            target.note_loaded(key, body.slot)
            result = {"status": "written", "slot": body.slot}
    if await ChannelRepository.get_by_key(key) is not None:
        await forget(key)  # on the radio on purpose: never a dismissed channel
    await _set_on_radio_flag(key, True)
    _broadcast_slots(target)
    return {"radio_id": target.radio_id, "radio_label": target.label, **result}


@router.post("/{key}/clear-from-radio")
async def clear_from_radio(key: str, body: SlotRequest) -> dict:
    """Clear this channel's slot (empty name, zero key), only if it still holds this key."""
    from app.channel_constants import is_public_channel_key
    from app.repository import ChannelRepository

    _check_mode()
    key = _norm_key(key)
    if body.slot == 0:
        raise HTTPException(status_code=409, detail="Slot 0 is never cleared")
    if is_public_channel_key(key):
        raise HTTPException(status_code=409, detail="The Public channel is never cleared")
    target = await resolve_target(body.radio_id)
    channel = await ChannelRepository.get_by_key(key)
    async with target.runtime.radio_operation("othex_clear_from_radio") as mc:
        _check_device(target, mc, body.device)
        count = target.slot_count()
        if body.slot >= count:
            raise HTTPException(status_code=409, detail=f"The radio has no slot {body.slot}")
        _check_queue(target)
        state, payload = await read_slot(mc, body.slot)  # fresh, right before the write
        if state != "occupied" or _key_of(payload) != key:
            raise HTTPException(
                status_code=409,
                detail=f"Slot {body.slot} no longer holds this channel. Nothing was changed.",
            )
        name = channel.name if channel is not None else _name_of(payload)
        frame = set_channel_frame(body.slot, "", bytes(SECRET_LEN))
        await _write_and_confirm(
            mc,
            target,
            body.slot,
            frame,
            lambda st, _p: st == "empty",
            "clear-from-radio",
            name,
        )
        target.note_cleared(key, body.slot)
    if channel is not None and not _radios_holding(key):
        await _set_on_radio_flag(key, False)
    _broadcast_slots(target)
    return {"status": "cleared", "slot": body.slot, "radio_id": target.radio_id}


@router.get("/dismissed")
async def dismissed_channels() -> list[dict]:
    """Radio channels removed from the app only (kept out of the slot sync)."""
    labels: dict[int | None, str] = {}

    async def label(rid: int | None) -> str:
        if rid not in labels:
            try:
                labels[rid] = await _label_for(rid, "Main radio")
            except Exception:  # labels are a nicety; the list still shows
                labels[rid] = "Main radio"
        return labels[rid]

    out = []
    for row in await list_dismissed():
        on = [
            {"radio_id": rid, "radio_label": await label(rid), "slot": slot}
            for rid, slot in _radios_holding(row["key"])
        ]
        out.append({**row, "on_radio": on})
    return out


@router.post("/dismissed/{key}/restore")
async def restore_dismissed(key: str) -> dict:
    """Add a dismissed radio channel back to the app (database only; no radio change)."""
    from app.repository import ChannelRepository
    from app.websocket import broadcast_event

    key = _norm_key(key)
    rows = {r["key"]: r for r in await list_dismissed()}
    row = rows.get(key)
    if row is None:
        raise HTTPException(status_code=404, detail="That channel is not in the dismissed list")
    if await ChannelRepository.get_by_key(key) is None:
        await ChannelRepository.upsert(
            key=key,
            name=row["name"],
            is_hashtag=row["name"].startswith("#"),
            on_radio=bool(_radios_holding(key)),
        )
    await forget(key)
    channel = await ChannelRepository.get_by_key(key)
    if channel is not None:
        broadcast_event("channel", channel.model_dump())
    logger.info("Othex: dismissed radio channel %s restored to the app", row["name"])
    return {"status": "restored", "key": key, "name": row["name"]}
