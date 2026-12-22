"""Othex: the radio controls for the profile's extra radios.

The main radio keeps its own routes (the core app's and radioinfo.py). These do the
same for one extra radio: read and change its settings, announce it, restart it, and
its auto-add settings. Every write

* needs a confirm and is bound to the public key of the radio that was confirmed;
* is refused in read-only mode (route gate and handler), and passes the same guard on
  the radio's commands as every other write (readonly.py);
* is read back where the radio can tell, so "saved" means the radio said so.

Never here: the private key, and anything that belongs to the app and not to one radio.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path
from pydantic import BaseModel, Field

from app.othex import autoadd, radioinfo
from app.othex import radio_store as store
from app.routers.radio import (
    SETTINGS_UNREAD_DETAIL,
    RadioConfigResponse,
    RadioConfigUpdate,
    RadioSettings,
)
from app.services.radio_commands import (
    holds_unread,
    path_hash_read_again,
    radio_units,
    read_path_hash_mode,
    read_unread,
    settings_read_again,
)

logger = logging.getLogger(__name__)
audit = logging.getLogger("othex.audit")

router = APIRouter(prefix="/radios", tags=["othex"])  # under /api/othex

RadioId = Annotated[int, Path(ge=1, le=2**63 - 1)]  # what the database can hold

MAIN_RADIO = "This is the main radio; it has its own controls."
NOT_CONFIRMED = (
    "The radio did not confirm the new settings ({fields}). Read them again to see what it holds."
)


class ConfirmedRequest(BaseModel):
    confirm: bool = False
    device: str = Field(min_length=1, max_length=128)  # the confirmed radio's public key


class ConfigRequest(ConfirmedRequest):
    update: RadioConfigUpdate


async def _target(radio_id: int):
    from app.othex.chanradio import resolve_target

    try:
        target = await resolve_target(radio_id)  # 404 unknown, 423 offline or still starting
    except HTTPException as exc:
        row = await store.get_radio(radio_id) if exc.status_code == 404 else None
        if row is None or row["enabled"]:
            raise
        raise HTTPException(status_code=423, detail=f"{row['label']} is switched off") from None
    if target.link is None:
        raise HTTPException(status_code=409, detail=MAIN_RADIO)
    return target


async def _confirmed(radio_id: int, body: ConfirmedRequest):
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Confirm first")
    radioinfo._refuse_listen_only()
    return await _target(radio_id)


def _check_device(mc: Any, device: str) -> None:
    from app.othex.chanradio import device_of

    if device_of(mc) != device.strip().lower():
        raise HTTPException(status_code=409, detail=radioinfo.CHANGED_DETAIL)


def _config_of(runtime: Any) -> RadioConfigResponse:
    info = getattr(runtime.meshcore, "self_info", None)
    if not isinstance(info, dict) or not info:
        raise HTTPException(status_code=423, detail="Radio info not available")
    return RadioConfigResponse(
        public_key=info.get("public_key", ""),
        name=info.get("name", ""),
        lat=info.get("adv_lat", 0.0),
        lon=info.get("adv_lon", 0.0),
        tx_power=info.get("tx_power", 0),
        max_tx_power=info.get("max_tx_power", 0),
        radio=RadioSettings(
            freq=info.get("radio_freq", 0.0),
            bw=info.get("radio_bw", 0.0),
            sf=info.get("radio_sf", 0),
            cr=info.get("radio_cr", 0),
        ),
        path_hash_mode=runtime.path_hash_mode,
        path_hash_mode_supported=runtime.path_hash_mode_supported,
        advert_location_source="off" if info.get("adv_loc_policy", 1) == 0 else "current",
        multi_acks_enabled=bool(info.get("multi_acks", 0)),
        telemetry_mode_base=info.get("telemetry_mode_base", 0),
        telemetry_mode_loc=info.get("telemetry_mode_loc", 0),
        telemetry_mode_env=info.get("telemetry_mode_env", 0),
    )


def not_taken(update: RadioConfigUpdate, now: RadioConfigResponse, held: dict) -> list[str]:
    """The settings asked for that the radio does not report back. ``held``: its own answer,
    where one it says nothing about is missing; ``now`` has a default there."""

    def differs(want: Any, have: Any, slack: float, key: str) -> bool:
        return want is not None and (key not in held or abs(float(want) - float(have)) > slack)

    out = []
    if update.name is not None and ("name" not in held or update.name != now.name):
        out.append("name")
    if differs(update.lat, now.lat, 2e-6, "adv_lat") or differs(
        update.lon, now.lon, 2e-6, "adv_lon"
    ):
        out.append("location")
    if differs(update.tx_power, now.tx_power, 0, "tx_power"):
        out.append("transmit power")
    if update.radio is not None and (
        not {"radio_freq", "radio_bw"} <= held.keys()
        or radio_units(update.radio.freq) != radio_units(now.radio.freq)
        or radio_units(update.radio.bw) != radio_units(now.radio.bw)
        or differs(update.radio.sf, now.radio.sf, 0, "radio_sf")
        or differs(update.radio.cr, now.radio.cr, 0, "radio_cr")
    ):
        out.append("radio settings")
    for field, key, label in (
        ("advert_location_source", "adv_loc_policy", "location in announcements"),
        ("multi_acks_enabled", "multi_acks", "extra acknowledgements"),
        ("telemetry_mode_base", "telemetry_mode_base", "telemetry"),
        ("telemetry_mode_loc", "telemetry_mode_loc", "location telemetry"),
        ("telemetry_mode_env", "telemetry_mode_env", "sensor telemetry"),
    ):
        want = getattr(update, field)
        if want is not None and (key not in held or want != getattr(now, field)):
            out.append(label)
    return out


async def _reread(mc: Any, runtime: Any) -> None:
    """After a save that failed on the way: the radio may hold part of it anyway."""
    try:
        await settings_read_again(mc)  # even when only this part answers, it is worth having
        if runtime.path_hash_mode_supported:
            mode = await read_path_hash_mode(mc)
            runtime.path_hash_mode = runtime.path_hash_mode if mode is None else mode
    except Exception:  # noqa: BLE001
        logger.debug("Othex: settings not read again after a failed save", exc_info=True)


async def _leave_clock_alone(_mc: Any) -> None:
    """The core app sets the clock along with a save, and may restart a radio for it."""


@router.get("/{radio_id}/config", response_model=RadioConfigResponse)
async def get_config(radio_id: RadioId) -> RadioConfigResponse:
    """The radio's settings as it last reported them (nothing is asked over the air).
    After a save it did not confirm, the radio is asked what it holds."""
    runtime = (await _target(radio_id)).runtime
    if holds_unread(runtime.require_connected(), runtime):  # 423 when it went offline since
        async with runtime.radio_operation("othex_radio_config_read") as mc:
            if not await read_unread(mc, runtime):
                raise HTTPException(status_code=502, detail=SETTINGS_UNREAD_DETAIL)
            return _config_of(runtime)
    return _config_of(runtime)


@router.patch("/{radio_id}/config", response_model=RadioConfigResponse)
async def update_config(radio_id: RadioId, body: ConfigRequest) -> RadioConfigResponse:
    """Change the settings given, on the radio that was confirmed, and read them back."""
    from app.services.radio_commands import (
        PathHashModeUnsupportedError,
        RadioCommandRejectedError,
        RadioNotConfirmedError,
        RadioParamsChangedError,
        apply_radio_config_update,
    )

    target = await _confirmed(radio_id, body)
    runtime = target.runtime
    asked = body.update.model_dump(exclude_none=True, exclude={"radio_before"})
    fields = ", ".join(sorted(asked)) or "nothing"
    async with runtime.radio_operation("othex_radio_config") as mc:
        _check_device(mc, body.device)
        audit.info("Radio settings attempt: %s radio=%s", fields, target.label)
        try:
            path_hash_confirmed = await apply_radio_config_update(
                mc,
                body.update,
                path_hash_mode_supported=runtime.path_hash_mode_supported,
                set_path_hash_mode=lambda mode: setattr(runtime, "path_hash_mode", mode),
                sync_radio_time_fn=_leave_clock_alone,
                check_radio=lambda: _check_device(mc, body.device),
            )
        except PathHashModeUnsupportedError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RadioCommandRejectedError as exc:
            await _reread(mc, runtime)  # part of it, a new name too, may be on the radio
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RadioParamsChangedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except RadioNotConfirmedError as exc:
            audit.warning("Radio settings not read back: %s radio=%s", fields, target.label)
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        _check_device(mc, body.device)
        # an earlier path hash change may still be open; never answer with a guess
        path_hash_confirmed = path_hash_confirmed and await path_hash_read_again(mc, runtime)
        now, held = _config_of(runtime), dict(mc.self_info or {})
    missing = not_taken(body.update, now, held)
    if not path_hash_confirmed:
        missing.append("path hash size")
    if missing:
        audit.warning("Radio settings not confirmed: %s radio=%s", missing, target.label)
        raise HTTPException(status_code=502, detail=NOT_CONFIRMED.format(fields=", ".join(missing)))
    audit.info("Radio settings: %s radio=%s", fields, target.label)
    return now


@router.post("/{radio_id}/advertise")
async def advertise(radio_id: RadioId, body: radioinfo.AdvertRequest) -> dict:
    """Announce this radio: the advert that was confirmed, from the radio confirmed."""
    from meshcore import EventType

    if not body.confirm:
        raise HTTPException(status_code=400, detail="Confirm first")
    radioinfo._refuse_listen_only()
    target = await _target(radio_id)
    async with target.runtime.radio_operation("othex_radio_advert") as mc:
        _check_device(mc, body.device)
        info = await radioinfo.fresh_self_info(mc, body.device)
        if not radioinfo._advert_matches(info, body):
            raise HTTPException(status_code=409, detail=radioinfo.LOCATION_CHANGED)
        audit.info("Sending a %s advert radio=%s", body.mode.replace("_", "-"), target.label)
        res = await mc.commands.send_advert(flood=body.mode == "flood")
    if res is None or res.type == EventType.ERROR:
        raise HTTPException(status_code=422, detail="The radio did not send the advert")
    return {"status": "ok"}


@router.post("/{radio_id}/reboot")
async def reboot(radio_id: RadioId, body: ConfirmedRequest) -> dict:
    """Restart this radio; it reconnects by itself."""
    target = await _confirmed(radio_id, body)
    async with target.runtime.radio_operation("othex_radio_reboot") as mc:
        _check_device(mc, body.device)
        audit.info("Restart asked radio=%s", target.label)
        await mc.commands.reboot()
    return {
        "status": "ok",
        "message": f"Reboot requested. {target.label} goes offline for a few seconds when it takes "
        "the command.",
    }


@router.get("/{radio_id}/autoadd")
async def autoadd_settings(radio_id: RadioId) -> dict:
    """What this radio does with new nodes (reads only)."""
    autoadd.install_reader()
    target = await _target(radio_id)
    try:
        return await autoadd.read_from(target.runtime, main=False)
    except TimeoutError:
        raise HTTPException(status_code=504, detail=autoadd.BUSY) from None


@router.post("/{radio_id}/autoadd")
async def save_autoadd(radio_id: RadioId, body: autoadd.AutoAddRequest) -> dict:
    """Write the auto-add settings that were confirmed, then read them back."""
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Confirm first")
    radioinfo._refuse_listen_only()
    autoadd.install_reader()
    target = await _target(radio_id)
    async with target.runtime.radio_operation("othex_autoadd_write") as mc:
        _check_device(mc, body.device)
        return await autoadd.save_on(mc, body, target.label, main=False)
