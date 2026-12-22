"""Othex: the radio's auto-add settings on the Radio page.

What the radio does with a node it hears for the first time:

* "Add every type" (the radio's manual-add setting off): every new node is added.
  Off: only the types switched on (companions, repeaters, room servers, sensors).
* "Overwrite oldest when full": with the list full, the radio replaces the
  contact it changed longest ago (favorites are never replaced). Off: new nodes
  are not added once the list is full.
* "How far away": nodes heard over more hops than this are not added.

Reading is plain reads (GET_AUTOADD_CONFIG 59; the manual-add flag comes from
the radio's self info). Saving is something only the operator starts, behind a
confirm, bound to the radio he confirmed and to the values the page showed:

* the auto-add byte (SET_AUTOADD_CONFIG 58) changes only the bits asked for;
  every other bit is kept as the radio has it. Max hops is sent only when it
  changes. On a protected radio this one write passes the guard through a
  one-shot allowance (readonly.allow_one_autoadd_write) and is logged;
* "Add every type" is SET_OTHER_PARAMS 38 through the library, which reads the
  radio's other settings first and sends them back unchanged;
* everything is read back afterwards and must match, or the save says so.

Read-only mode refuses the save (route gate and handler).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.config import settings
from app.othex import onair, radioinfo, readonly

logger = logging.getLogger(__name__)
audit = logging.getLogger("othex.audit")

router = APIRouter(prefix="/radio", tags=["othex"])  # under /api/othex

OVERWRITE_OLDEST = 0x01
TYPE_BITS = {"chat": 0x02, "repeater": 0x04, "room": 0x08, "sensor": 0x10}
AUTOADD_CONFIG_RESP = 25
READ_TIMEOUT_SECS = 10

NOT_CONNECTED = "The radio is not connected."
BUSY = "The radio is busy. Try again in a moment."
NO_ANSWER = "The radio did not answer with its auto-add settings. Try again."
SETTINGS_CHANGED = (
    "The auto-add settings changed on the radio since this page read them. "
    "Nothing was written. Read them again and try again."
)
NOT_CONFIRMED = (
    "The radio did not confirm the new auto-add settings. Read them again to see what it holds."
)


# ------------------------------------------------------------------ reader


def install_reader() -> None:
    """Keep the max hops byte of the auto-add answer (the library reads only
    the first byte). Idempotent; other frames go to the library untouched."""
    from meshcore.events import Event, EventType
    from meshcore.reader import MessageReader

    original = MessageReader.handle_rx
    if getattr(original, "__othex_autoadd__", False):
        return

    async def handle_rx(self, data):
        if data and len(data) >= 3 and data[0] == AUTOADD_CONFIG_RESP:
            res = {"config": data[1], "max_hops": data[2]}
            await self.dispatcher.dispatch(Event(EventType.AUTOADD_CONFIG, res, res))
            return
        return await original(self, data)

    handle_rx.__othex_autoadd__ = True  # type: ignore[attr-defined]
    MessageReader.handle_rx = handle_rx  # type: ignore[method-assign]


# ------------------------------------------------------------------ reads


def describe(config: int, max_hops: int | None, manual: bool | None) -> dict:
    return {
        "config": config,
        "overwrite_oldest": bool(config & OVERWRITE_OLDEST),
        "types": {name: bool(config & bit) for name, bit in TYPE_BITS.items()},
        "max_hops": max_hops,
        "adds_every_type": None if manual is None else not manual,
    }


async def _read(mc, *, fresh_info: bool, device: str | None = None) -> dict:
    """The radio's auto-add byte, max hops (None when the firmware does not say)
    and manual-add flag (from a fresh self-info read when asked). With a device,
    the fresh self info must be that radio's."""
    from meshcore import EventType

    res = await mc.commands.get_autoadd_config()
    payload = res.payload if res is not None and isinstance(res.payload, dict) else {}
    if res is None or res.type == EventType.ERROR or not isinstance(payload.get("config"), int):
        raise HTTPException(status_code=502, detail=NO_ANSWER)
    hops = payload.get("max_hops")
    info: Any = getattr(mc, "self_info", None)
    if fresh_info:
        start = await mc.commands.send_appstart()
        if start is None or start.type == EventType.ERROR or not isinstance(start.payload, dict):
            raise HTTPException(status_code=502, detail=NO_ANSWER)
        onair.settings_read(mc)  # the name of a save it did not confirm is certain now
        info = start.payload
        key = info.get("public_key")
        if device is not None and isinstance(key, str) and key and key.lower() != device:
            raise HTTPException(status_code=409, detail=radioinfo.CHANGED_DETAIL)
    manual = info.get("manual_add_contacts") if isinstance(info, dict) else None
    return describe(
        int(payload["config"]),
        hops if isinstance(hops, int) else None,
        bool(manual) if isinstance(manual, (bool, int)) else None,
    )


def _connected_runtime():
    rt = radioinfo.radio_runtime
    if not getattr(rt, "is_connected", False):
        raise HTTPException(status_code=503, detail=NOT_CONNECTED)
    return rt


def _answer(state: dict, mc, main: bool) -> dict:
    from app.othex.chanradio import device_of

    return {
        **state,
        "device": device_of(mc),
        "read_at": int(time.time()),
        "protect_radio": readonly.protect_enabled(),
        "read_only": readonly.enabled(),
        # the core app's contact load turns "overwrite oldest" on by itself only
        # when MESHCORE_LOAD_WITH_AUTOEVICT is set, writes are on and the radio
        # is not protected, and only on the main radio
        "server_sets_overwrite": main
        and bool(settings.load_with_autoevict)
        and not readonly.listen_sync_enabled(),
    }


@router.get("/autoadd")
async def autoadd_settings() -> dict:
    """What the radio does with new nodes (reads only)."""
    install_reader()
    rt = _connected_runtime()
    try:
        return await read_from(rt)
    except TimeoutError:
        raise HTTPException(status_code=504, detail=BUSY) from None


async def read_from(rt, *, main: bool = True) -> dict:
    async with asyncio.timeout(READ_TIMEOUT_SECS):
        async with rt.radio_operation("othex_autoadd_read") as mc:
            return _answer(await _read(mc, fresh_info=False), mc, main)


# ------------------------------------------------------------------ the save


class AutoAddSeen(BaseModel):
    """What the page showed when the operator confirmed."""

    config: int = Field(ge=0, le=255)
    max_hops: int | None = Field(default=None, ge=0, le=255)
    adds_every_type: bool | None = None


class AutoAddTypes(BaseModel):
    chat: bool | None = None
    repeater: bool | None = None
    room: bool | None = None
    sensor: bool | None = None


class AutoAddRequest(BaseModel):
    confirm: bool = False
    device: str = Field(min_length=1, max_length=128)  # the confirmed radio's public key
    seen: AutoAddSeen
    # None (or left out): keep what the radio has
    overwrite_oldest: bool | None = None
    types: AutoAddTypes | None = None
    max_hops: int | None = Field(default=None, ge=0, le=readonly.AUTOADD_MAX_HOPS)
    adds_every_type: bool | None = None


def _same(state: dict, seen: AutoAddSeen) -> bool:
    return (
        state["config"] == seen.config
        and state["max_hops"] == seen.max_hops
        and state["adds_every_type"] == seen.adds_every_type
    )


def _wanted_config(current: int, body: AutoAddRequest) -> int:
    """Only the bits asked for change; every other bit stays as the radio has it."""
    config = current

    def put(bit: int, on: bool | None) -> None:
        nonlocal config
        if on is not None:
            config = (config | bit) if on else (config & ~bit & 0xFF)

    put(OVERWRITE_OLDEST, body.overwrite_oldest)
    if body.types is not None:
        for name, bit in TYPE_BITS.items():
            put(bit, getattr(body.types, name))
    return config


async def _write_autoadd(mc, frame: bytes) -> str:
    """'ok', 'refused' or 'unsure' (no clear answer; the readback decides)."""
    from meshcore import EventType

    try:
        if readonly.protect_enabled():
            with readonly.allow_one_autoadd_write(mc.commands, frame):
                result = await mc.commands.send(frame, [EventType.OK, EventType.ERROR])
        else:
            result = await mc.commands.send(frame, [EventType.OK, EventType.ERROR])
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("Othex: no clear answer to the auto-add settings write", exc_info=True)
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


def _summary(state: dict) -> str:
    types = ",".join(k for k, on in state["types"].items() if on) or "none"
    return (
        f"every type={state['adds_every_type']} types={types} "
        f"overwrite={state['overwrite_oldest']} max_hops={state['max_hops']} "
        f"(0x{state['config']:02x})"
    )


async def save_on(mc, body: AutoAddRequest, label: str, *, main: bool = True) -> dict:
    """The save itself, on a radio the caller holds and checked."""
    device = body.device.strip().lower()
    before = await _read(mc, fresh_info=True, device=device)
    if not _same(before, body.seen):
        raise HTTPException(status_code=409, detail=SETTINGS_CHANGED)
    config = _wanted_config(before["config"], body)
    hops = body.max_hops
    if hops is not None and hops == before["max_hops"]:
        hops = None
    if hops is not None and before["max_hops"] is None:
        raise HTTPException(
            status_code=422,
            detail="This radio does not report a distance limit, so it is not "
            "changed here. Nothing was written.",
        )
    every = body.adds_every_type
    if every is not None and every == before["adds_every_type"]:
        every = None
    if every is not None and before["adds_every_type"] is None:
        raise HTTPException(
            status_code=422,
            detail="This radio does not report whether it adds every type. Nothing was written.",
        )
    if config == before["config"] and hops is None and every is None:
        return {"status": "unchanged", **_answer(before, mc, main)}
    audit.info(
        "Auto-add settings attempt: %s -> config 0x%02x%s%s radio=%s",
        _summary(before),
        config,
        "" if hops is None else f" max_hops={hops}",
        "" if every is None else f" every_type={every}",
        label,
    )
    if config != before["config"] or hops is not None:
        frame = bytes([readonly.SET_AUTOADD, config]) + (b"" if hops is None else bytes([hops]))
        if await _write_autoadd(mc, frame) == "refused":
            audit.warning("Auto-add settings refused by the radio: radio=%s", label)
            raise HTTPException(
                status_code=502,
                detail="The radio refused the auto-add settings. Nothing changed.",
            )
    if every is not None:
        try:
            await mc.commands.set_manual_add_contacts(not every)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Othex: no clear answer to the manual-add write")
    after = await _read(mc, fresh_info=True, device=device)
    want_hops = before["max_hops"] if hops is None else hops
    want_every = before["adds_every_type"] if every is None else every
    if (
        after["config"] != config
        or after["max_hops"] != want_hops
        or after["adds_every_type"] != want_every
    ):
        audit.warning(
            "Auto-add settings not confirmed: readback %s radio=%s",
            _summary(after),
            label,
        )
        raise HTTPException(status_code=502, detail=NOT_CONFIRMED)
    audit.info("Auto-add settings: %s radio=%s", _summary(after), label)
    return {"status": "ok", **_answer(after, mc, main)}


@router.post("/autoadd")
async def save_autoadd(body: AutoAddRequest) -> dict:
    """Write the auto-add settings the operator confirmed, then read them back."""
    from app.othex.chanradio import device_of

    if not body.confirm:
        raise HTTPException(status_code=400, detail="Confirm first")
    radioinfo._refuse_listen_only()
    radioinfo._refuse_other_device(body.device)
    install_reader()
    rt = _connected_runtime()
    device = body.device.strip().lower()
    # no overall timeout: cutting a write short would leave its outcome unknown
    async with rt.radio_operation("othex_autoadd_write") as mc:
        if device_of(mc) != device:
            raise HTTPException(status_code=409, detail=radioinfo.CHANGED_DETAIL)
        return await save_on(mc, body, _label())


def _label() -> str:
    """The main radio's name for the audit line."""
    info = getattr(getattr(radioinfo.radio_runtime, "meshcore", None), "self_info", None)
    name = info.get("name") if isinstance(info, dict) else None
    return str(name or "main radio")
