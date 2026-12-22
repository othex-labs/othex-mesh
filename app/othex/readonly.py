"""Read-only radio mode.

When MESHCORE_RADIO_READ_ONLY=true the server only listens:
  * post-connect setup reads self info, device info, contacts and channel slots
    without clearing or rewriting anything, drains the offline queue into the
    archive, and never sets the clock, flood scope or sends an advert;
  * every companion command that would transmit or change radio state is
    refused before it reaches the transport (CommandHandler.send guard);
  * API routes that would transmit or reconfigure answer 409 "read-only".

Protected radio (writes on and MESHCORE_OTHEX_PROTECT_RADIO=true):
sends, adverts and repeater commands the operator starts go out, but the
server keeps its hands off the radio's own lists:
  * post-connect setup is the same listen-only sync as read-only mode (no
    channel offload, no contact load/prune, no clock or flood-scope push, no
    startup or periodic advert, no automatic telemetry requests);
  * removing, importing or path-resetting contacts, writing channel slots,
    setting the clock and changing auto-add are refused at the command choke
    point (the operator's own confirmed slot or auto-add write passes once);
    adding a contact the radio already holds is answered locally without a
    write, and adding a new one is refused;
  * contact delete, routing-override and channel flood-scope-override routes
    answer 409; channel sends keep the radio's own flood scope and only use a
    slot the radio already holds for that channel (checked by a read first).

Both listen modes: if a channel slot cannot be read, or a queued message
cannot be stored, the rest of the queue stays on the radio until the next
connect (reading a queued message removes it from the radio).
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager

from app.config import settings

logger = logging.getLogger(__name__)

# Companion command codes that only read state.
READ_ONLY_COMMANDS = frozenset({1, 4, 5, 10, 20, 22, 23, 28, 30, 31, 40, 42, 43, 56, 59, 60, 64})

_guard_installed = False
_blocked: list[dict] = []


def enabled() -> bool:
    return bool(getattr(settings, "radio_read_only", False))


def protect_enabled() -> bool:
    """Writes on, but the radio's contacts, channels and clock stay as they are."""
    return not enabled() and bool(getattr(settings, "othex_protect_radio", False))


def listen_sync_enabled() -> bool:
    """Post-connect setup reads only (read-only or protected radio)."""
    return enabled() or protect_enabled()


# Commands that change the radio's own lists or clock (refused when protected):
# 6 set time, 13 reset path, 15 remove contact, 18 import contact,
# 32 set channel slot, 58 set auto-add config.
PROTECTED_COMMANDS = frozenset({6, 13, 15, 18, 32, 58})
ADD_UPDATE_CONTACT = 9


def _radio_contact_keys(handler) -> set[str] | None:
    """Public keys the library holds for this radio (from its contact sync)."""
    getter = getattr(handler, "_get_contact_by_prefix", None)
    mc = getattr(getter, "__self__", None)
    contacts = getattr(mc, "_contacts", None)
    if not isinstance(contacts, dict):
        return None
    return {str(k).lower() for k in contacts}


def protected_decision(handler, data: bytes | bytearray) -> str:
    """'send', 'noop' (answer OK without a write) or 'refuse' for a protected radio."""
    if not data:
        return "send"
    code = data[0]
    if code in PROTECTED_COMMANDS:
        return "refuse"
    if code == ADD_UPDATE_CONTACT:
        key = bytes(data[1:33]).hex()
        keys = _radio_contact_keys(handler)
        if len(data) >= 33 and keys is not None and key in keys:
            return "noop"
        return "refuse"
    return "send"


# One-shot allowances for the operator's own writes: "Put on radio" / "Clear
# from radio" (command 32, app/othex/chanradio.py) and the Radio page's auto-add
# settings (command 58, app/othex/autoadd.py). Each is bound to one command
# handler (one radio), the exact command bytes and the asyncio task that opened
# it; it is used at most once and removed when its block ends. Nothing else is
# ever let through.
SET_CHANNEL = 32
SET_CHANNEL_FRAME_LEN = 1 + 1 + 32 + 16
SET_AUTOADD = 58
AUTOADD_MAX_HOPS = 64
_ALLOWABLE = frozenset({SET_CHANNEL, SET_AUTOADD})
_write_allowances: list[dict] = []


@contextmanager
def _allow_one_write(handler, frame: bytes, what: str):
    if not protect_enabled():
        # read-only refuses every write; outside protected mode nothing needs allowing
        raise RuntimeError(f"a {what} allowance only exists in protected radio mode")
    task = asyncio.current_task()
    if task is None:
        raise RuntimeError(f"a {what} allowance needs a running task")
    allowance = {"handler": handler, "frame": frame, "task": task, "used": False}
    _write_allowances.append(allowance)
    try:
        yield allowance
    finally:
        allowance["used"] = True
        try:
            _write_allowances.remove(allowance)
        except ValueError:
            pass


@contextmanager
def allow_one_slot_write(handler, frame: bytes | bytearray):
    """Let exactly this one channel-slot write through the protected guard."""
    frame = bytes(frame)
    if len(frame) != SET_CHANNEL_FRAME_LEN or frame[0] != SET_CHANNEL:
        raise ValueError("only a single channel-slot write can be allowed")
    with _allow_one_write(handler, frame, "slot write") as allowance:
        yield allowance


@contextmanager
def allow_one_autoadd_write(handler, frame: bytes | bytearray):
    """Let exactly this one auto-add settings write (command 58) through the
    protected guard: [58, config] or [58, config, max hops 0-64]."""
    frame = bytes(frame)
    if (
        len(frame) not in (2, 3)
        or frame[0] != SET_AUTOADD
        or (len(frame) == 3 and frame[2] > AUTOADD_MAX_HOPS)
    ):
        raise ValueError("only a single auto-add settings write can be allowed")
    with _allow_one_write(handler, frame, "auto-add write") as allowance:
        yield allowance


def _take_write_allowance(handler, data) -> bool:
    """True once, for the handler, task and exact bytes an allowance was opened for."""
    if not data or data[0] not in _ALLOWABLE:
        return False
    try:
        task = asyncio.current_task()
    except RuntimeError:
        return False
    if task is None:
        return False
    payload = bytes(data)
    for allowance in list(_write_allowances):
        if (
            not allowance["used"]
            and allowance["handler"] is handler
            and allowance["task"] is task
            and allowance["frame"] == payload
        ):
            allowance["used"] = True
            _write_allowances.remove(allowance)
            return True
    return False


# the name the slot-write code and its tests use
_take_slot_write_allowance = _take_write_allowance


def open_write_allowances() -> int:
    return len(_write_allowances)


open_slot_write_allowances = open_write_allowances


def blocked_log() -> list[dict]:
    """The last 50 commands the guard refused, and the operator-confirmed writes it
    let through once (reason "allowed")."""
    return list(_blocked[-50:])


def command_allowed(data: bytes | bytearray) -> bool:
    if not data:
        return True
    return data[0] in READ_ONLY_COMMANDS


def install_command_guard() -> None:
    """Wrap meshcore's single command choke point. Idempotent."""
    global _guard_installed
    if _guard_installed:
        return
    import time

    from meshcore.commands.base import CommandHandlerBase
    from meshcore.events import Event, EventType

    original = CommandHandlerBase.send

    async def guarded_send(self, data, expected_events=None, timeout=None):
        if enabled() and not command_allowed(data):
            code = data[0]
            _blocked.append({"code": code, "at": int(time.time())})
            del _blocked[:-200]
            logger.warning("Read-only radio: refused command %d before transport", code)
            return Event(EventType.ERROR, {"reason": "read_only", "command": code})
        if protect_enabled():
            decision = protected_decision(self, data)
            if decision == "noop":
                logger.debug("Protected radio: contact already on the radio, not rewritten")
                return Event(EventType.OK, {"othex": "kept"})
            if decision == "refuse" and _take_write_allowance(self, data):
                code = data[0]
                _blocked.append({"code": code, "at": int(time.time()), "reason": "allowed"})
                del _blocked[:-200]
                if code == SET_CHANNEL:
                    logger.info(
                        "Protected radio: operator-confirmed channel slot %d write", data[1]
                    )
                else:
                    logger.info(
                        "Protected radio: operator-confirmed auto-add settings write 0x%02x%s",
                        data[1],
                        f", max hops {data[2]}" if len(data) > 2 else "",
                    )
                return await original(self, data, expected_events, timeout)
            if decision == "refuse":
                code = data[0]
                _blocked.append({"code": code, "at": int(time.time()), "reason": "protected"})
                del _blocked[:-200]
                logger.warning(
                    "Protected radio: refused command %d (radio contacts/channels/clock kept)",
                    code,
                )
                return Event(EventType.ERROR, {"reason": "protected", "command": code})
        return await original(self, data, expected_events, timeout)

    guarded_send.__othex_guard__ = True  # type: ignore[attr-defined]
    CommandHandlerBase.send = guarded_send
    _guard_installed = True


# Firmware answer for a slot index the radio does not have.
_ERR_NOT_FOUND = 2
_SECRET_LEN = 16


def queue_halted(radio_manager) -> bool:
    return listen_sync_enabled() and getattr(radio_manager, "othex_queue_halted", None) is not None


def halt_queue(radio_manager, reason: str) -> None:
    """Leave the rest of the radio's queue alone until the next connect."""
    if getattr(radio_manager, "othex_queue_halted", None) is not None:
        return
    radio_manager.othex_queue_halted = reason
    logger.warning("%s; queued messages stay on the radio until the next connect", reason)
    try:
        from app.websocket import broadcast_error

        broadcast_error(
            "Queued messages left on the radio",
            f"{reason}. They stay on the radio and are read after the next connect.",
        )
    except Exception:  # noqa: BLE001
        logger.debug("Could not broadcast the queue hold", exc_info=True)


async def _read_slot(mc, idx: int) -> tuple[str, dict]:
    """One slot: ('channel', payload), ('empty', {}), ('absent', {}) or ('failed', {}).

    A key without a name is a channel too: the radio receives on it.
    'absent' is what an error says, and an error names no slot: it may be a late answer
    about another one, so it is no proof (``read_slots`` asks again, and no send gets
    such a slot).

    An answer that names another slot came late, and the one for this slot is right
    behind it: let it pass and ask again, or every slot after it would be misread."""
    for _ in range(3):
        state, payload = await _ask_slot(mc, idx)
        if state != "other":
            return state, payload
        await asyncio.sleep(0.3)
    return "failed", {}


async def _ask_slot(mc, idx: int) -> tuple[str, dict]:
    from meshcore.events import EventType

    if getattr(mc, "is_connected", True) is False:
        return "failed", {}  # the link is down: no answer will come, do not wait for one
    try:
        result = await mc.commands.get_channel(idx)
    except Exception as exc:  # noqa: BLE001
        logger.debug("get_channel(%d) failed: %s", idx, exc)
        return "failed", {}
    if result is None:
        return "failed", {}
    payload = result.payload if isinstance(result.payload, dict) else {}
    if result.type == EventType.ERROR:
        # The radio says it has no such slot (old firmware sends its error without a
        # code or reason); a timeout or other error is a failure.
        absent = payload == {} or payload.get("error_code") == _ERR_NOT_FOUND
        return ("absent" if absent else "failed"), {}
    if result.type != EventType.CHANNEL_INFO:
        return "failed", {}
    if payload.get("channel_idx", idx) != idx:
        return "other", {}
    secret = bytes(payload.get("channel_secret") or b"")
    if len(secret) != _SECRET_LEN:
        return "failed", {}  # cut short: neither a key nor proof that the slot is empty
    if not any(secret) and not (payload.get("channel_name") or "").strip("\x00"):
        return "empty", {}
    return "channel", payload


async def read_slots(mc, slots):
    """Read slots one by one, yielding (slot, state, payload) once for each.

    One that fails is asked a second time, and so is one the radio denies: that error may
    be the late answer for another slot. While asks went unanswered it needs a third no."""
    left, missed = list(slots), False
    for attempt in range(3):
        again = []
        for idx in left:
            state, payload = await _read_slot(mc, idx)
            missed = missed or state == "failed"
            if (state in ("failed", "absent") and attempt == 0) or (
                state == "absent" and missed and attempt == 1
            ):
                again.append(idx)
            else:
                yield idx, state, payload
        left = again


def slot_channel_name(name: str | None, key: str) -> str:
    """The name for a channel read from a slot; one without a name gets one from its key."""
    from app.channel_constants import PUBLIC_CHANNEL_KEY, PUBLIC_CHANNEL_NAME

    if name := (name or "").strip("\x00"):
        return name
    return PUBLIC_CHANNEL_NAME if key == PUBLIC_CHANNEL_KEY else f"Unnamed {key[:4]}"


async def read_channel_slots(mc, radio_manager) -> dict:
    """Read every channel slot (never writes one) and seed the send and queue maps.

    Returns {"channels": slots holding a channel, "failed": [slot indexes not read]}.
    A slot that fails is read once more before it counts as failed.
    """
    from app.othex import channel_slots
    from app.othex.queue_tap import ABSENT
    from app.radio_sync import get_radio_channel_limit, upsert_channel_from_radio_slot

    radio_manager.reset_channel_send_cache()
    radio_manager.clear_pending_message_channel_slots()
    channels = 0
    failed: list[int] = []
    slots = range(get_radio_channel_limit(radio_manager.max_channels))
    async for idx, state, payload in read_slots(mc, slots):
        if state == "failed":
            failed.append(idx)
            continue
        key_hex = None
        if state == "channel":
            key_hex = await upsert_channel_from_radio_slot(payload, on_radio=True)
        said = key_hex or (ABSENT if state == "absent" else channel_slots.FREE)
        channel_slots.note_read(mc, idx, said)
        if key_hex is None:
            continue
        radio_manager.remember_pending_message_channel_slot(key_hex, idx)
        # Sends reuse the slot the radio already has; never load or evict one.
        radio_manager.note_channel_slot_loaded(key_hex, idx)
        channels += 1
    radio_manager.channel_slots_read = not failed
    return {"channels": channels, "failed": failed}


async def slot_holds_channel(mc, slot: int, channel_key: str) -> bool:
    """Read one slot and confirm it still holds this channel's key."""
    state, payload = await _read_slot(mc, slot)
    if state != "channel":
        return False
    return bytes(payload["channel_secret"]).hex().upper() == channel_key.upper()


async def read_only_sync(mc, radio_manager) -> dict:
    """Read contacts + channel slots into the DB without touching the radio."""
    import app.radio_sync as radio_sync_module
    from app.radio_sync import ensure_default_channels, sync_contacts_from_radio

    # meshcore's get_contacts gives the WHOLE list this many seconds; a full
    # table over Bluetooth needs far more than the core app's 10 s.
    radio_sync_module._GET_CONTACTS_TIMEOUT = max(radio_sync_module._GET_CONTACTS_TIMEOUT, 120)
    contacts = await sync_contacts_from_radio(mc)
    if "error" not in contacts:
        # The base sync stores every contact with on_radio=0 (its own meaning:
        # loaded by us). Here the radio keeps its own list: count what it holds.
        from app.othex.radiocontacts import mark_radio_contacts

        await mark_radio_contacts(contacts.get("radio_contacts") or {})
    slots = await read_channel_slots(mc, radio_manager)
    await ensure_default_channels()
    return {
        "contacts": contacts.get("synced", 0),
        "channels": slots["channels"],
        "failed_slots": slots["failed"],
    }
