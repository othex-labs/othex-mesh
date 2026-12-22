"""Othex Radio controls: read-only facts about the main radio, backup and key reveal.

Everything here READS the radio (battery, clock) or the app's own
records. Nothing writes the radio's contacts, channels or clock: the clock is
compared with the server's, never set.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

from app.config import settings
from app.othex import onair, readonly
from app.services.radio_runtime import radio_runtime

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/radio", tags=["othex"])

READ_CACHE_SECS = 60
READ_TIMEOUT_SECS = 10
REVEAL_SECS = 30

_reads: dict[str, Any] = {"at": 0.0, "data": None, "device": None}
CHANGED_DETAIL = (
    "A different radio is connected than the one you confirmed. Nothing was done. Try again."
)
_reads_lock = asyncio.Lock()


# ------------------------------------------------------------------ scheduler


def _task_running(name: str) -> bool:
    from app import radio_sync

    task = getattr(radio_sync, name, None)
    return bool(task is not None and not task.done())


def scheduler_caps() -> dict:
    """What the server does on its own for the main radio, in this mode.

    A read-only or protected radio only gets its messages polled: no scheduled
    adverts, no contact/channel sync and no telemetry rounds.
    """
    skip = bool(getattr(settings, "skip_post_connect_sync", False))
    listen = readonly.listen_sync_enabled()
    full = not listen and not skip
    return {
        "mode": "off" if skip else ("listen" if listen else "full"),
        "periodic_advert": full,
        "periodic_sync": full,
        "telemetry_collect": full,
        "message_polling": not skip,
        "running": {
            "periodic_advert": _task_running("_advert_task"),
            "periodic_sync": _task_running("_sync_task"),
            "telemetry_collect": _task_running("_telemetry_collect_task"),
            "message_polling": _task_running("_message_poll_task"),
        },
    }


# ------------------------------------------------------------------ radio reads


async def _read_radio() -> dict:
    """Battery and clock: plain reads, nothing changed and nothing sent on air."""
    from meshcore import EventType

    out: dict[str, Any] = {"battery_mv": None, "clock": None}
    async with radio_runtime.radio_operation("othex_radio_summary") as mc:
        try:
            res = await mc.commands.get_bat()
            if res is not None and res.type != EventType.ERROR and isinstance(res.payload, dict):
                level = res.payload.get("level")
                if isinstance(level, int) and level > 0:
                    out["battery_mv"] = level
        except Exception:
            logger.debug("Othex: battery read failed", exc_info=True)
        try:
            res = await mc.commands.get_time()
            server_now = int(time.time())
            if res is not None and res.type != EventType.ERROR and isinstance(res.payload, dict):
                radio_time = res.payload.get("time")
                if isinstance(radio_time, int):
                    out["clock"] = {
                        "radio_time": radio_time,
                        "server_time": server_now,
                        "drift_secs": radio_time - server_now,
                    }
        except Exception:
            logger.debug("Othex: clock read failed", exc_info=True)
        # No self telemetry: its command code is the same as an over-the-air
        # telemetry request (the read-only guard refuses it for that reason).
    return out


def _device_now() -> str | None:
    """The connected main radio's identity (its public key), without touching the radio."""
    from app.othex.chanradio import device_of

    return device_of(getattr(radio_runtime, "meshcore", None))


async def cached_reads(refresh: bool = False) -> dict | None:
    """Battery and clock, kept for a minute; never shown for a different radio."""
    async with _reads_lock:
        device = _device_now()
        if _reads["device"] != device:
            _reads.update(at=0.0, data=None, device=device)  # another radio: forget A's facts
        fresh = time.monotonic() - _reads["at"] < READ_CACHE_SECS
        if _reads["data"] is not None and fresh and not refresh:
            return _reads["data"]
        if not getattr(radio_runtime, "is_connected", False):
            return _reads["data"]
        try:
            data = await asyncio.wait_for(_read_radio(), READ_TIMEOUT_SECS)
        except Exception as exc:
            logger.info("Othex: radio summary read skipped: %s", exc)
            return _reads["data"]
        if _device_now() != device:
            return None  # the radio changed while it was read
        data["read_at"] = int(time.time())
        _reads.update(at=time.monotonic(), data=data, device=device)
        return data


def _main_slots_used() -> int | None:
    try:
        return len({str(k).upper() for k, _ in radio_runtime.get_channel_send_cache_snapshot()})
    except Exception:
        return None


async def _contacts_on_radio() -> int | None:
    from app.repository import contacts as contacts_repo

    try:
        async with contacts_repo.db.readonly() as conn:
            async with conn.execute("SELECT COUNT(*) FROM contacts WHERE on_radio = 1") as cur:
                row = await cur.fetchone()
        return int(row[0]) if row else None
    except Exception:
        return None


@router.get("/summary")
async def radio_summary(refresh: bool = False) -> dict:
    """The Radio controls summary card, beyond what /health and /radio/config give."""
    from app.repository import AppSettingsRepository

    connected = bool(getattr(radio_runtime, "is_connected", False))
    reads = await cached_reads(refresh) if connected else None
    app_settings = await AppSettingsRepository.get()
    last_advert = int(getattr(app_settings, "last_advert_time", 0) or 0)
    return {
        "connected": connected,
        "battery_mv": (reads or {}).get("battery_mv"),
        "clock": (reads or {}).get("clock"),
        "read_at": (reads or {}).get("read_at"),
        "slots": {
            "used": _main_slots_used() if connected else None,
            "total": getattr(radio_runtime, "max_channels", None) if connected else None,
        },
        "contacts": {
            "used": await _contacts_on_radio(),
            "max": getattr(radio_runtime, "max_contacts", None) if connected else None,
        },
        "last_advert_time": last_advert or None,
        "scheduler": scheduler_caps(),
        "connection": connection_state(),
        "protect_radio": readonly.protect_enabled(),
        "read_only": readonly.enabled(),
    }


# ------------------------------------------------------------------ connection


_conn: dict[str, Any] = {
    "last_attempt_at": None,
    "last_ok_at": None,
    "last_error": None,
    "pause_until": None,
    "gen": 0,  # bumped on every pause or resume, by hand or through Settings
}
_pause_task: asyncio.Task | None = None
MONITOR_INTERVAL_SECS = 5  # the connection monitor's check interval (radio_lifecycle)


def plain_error(detail: str | None) -> str | None:
    """A reconnect failure in plain words (the raw text stays in the server log)."""
    if not detail:
        return None
    from app.radio import NOT_TRIED

    said, mark, ports = detail.partition(NOT_TRIED)
    if mark:  # which ports were left alone, and why
        return f"{plain_error(said)}{mark}{ports}"
    low = detail.lower()
    if "my radios could not be read" in low:
        return detail.rstrip(".") + "."
    if "refused" in low:
        return "The radio bridge refused the connection. Is it running?"
    if "timed out" in low or "timeout" in low:
        return "The radio did not answer in time."
    if "no meshcore radio found" in low or "serial port" in low:
        return "No radio was found on the serial port. Is it plugged in?"
    if "unreachable" in low or "no route" in low or "name or service" in low:
        return "The radio bridge could not be reached on the network."
    if "busy" in low or "in use" in low:
        return "Something else is using the radio's connection."
    return detail


def install_connection_tracker() -> None:
    """Note each reconnect try and its outcome for the Connection section."""
    try:
        mgr = radio_runtime.manager
    except Exception:
        return
    if mgr is None or getattr(mgr, "_othex_tracked", False):
        return
    original = mgr.reconnect
    original_err = getattr(mgr, "_broadcast_reconnect_error_if_needed", None)

    async def reconnect(*args: Any, **kwargs: Any) -> bool:
        _conn["last_attempt_at"] = int(time.time())
        ok = await original(*args, **kwargs)
        if ok:
            _conn["last_ok_at"] = int(time.time())
            _conn["last_error"] = None
        elif mgr.connection_desired and _conn["last_error"] is None:
            _conn["last_error"] = "The radio did not answer."
        return ok

    def broadcast_err(details: str) -> None:
        _conn["last_error"] = plain_error(details)
        if original_err is not None:
            original_err(details)

    mgr.reconnect = reconnect
    if original_err is not None:
        mgr._broadcast_reconnect_error_if_needed = broadcast_err
    # Any pause or resume (Settings' disconnect/reconnect too) makes a pending
    # timed resume obsolete, so it never reconnects after a newer choice.
    original_pause = getattr(mgr, "pause_connection", None)
    original_resume = getattr(mgr, "resume_connection", None)
    if original_pause is not None:

        async def pause_connection(*args: Any, **kwargs: Any) -> Any:
            _new_connection_choice()
            return await original_pause(*args, **kwargs)

        mgr.pause_connection = pause_connection
    if original_resume is not None:

        def resume_connection(*args: Any, **kwargs: Any) -> Any:
            _new_connection_choice()
            return original_resume(*args, **kwargs)

        mgr.resume_connection = resume_connection
    mgr._othex_tracked = True


def _new_connection_choice() -> int:
    """A pause or resume happened: older timed resumes no longer apply."""
    _conn["gen"] = int(_conn.get("gen") or 0) + 1
    return _conn["gen"]


def connection_state() -> dict:
    connected = bool(getattr(radio_runtime, "is_connected", False))
    desired = bool(getattr(radio_runtime, "connection_desired", True))
    if desired and _conn["pause_until"] is not None:
        _conn["pause_until"] = None  # resumed some other way
        _new_connection_choice()
    last = _conn["last_attempt_at"]
    next_at = None
    if desired and not connected and last is not None:
        next_at = max(int(time.time()), last + MONITOR_INTERVAL_SECS)
    return {
        "connected": connected,
        "paused": not desired,
        "pause_until": _conn["pause_until"],
        "last_attempt_at": last,
        "last_ok_at": _conn["last_ok_at"],
        "last_error": None if connected else _conn["last_error"],
        "next_attempt_at": next_at,
    }


class PauseRequest(BaseModel):
    minutes: int | None = None  # none: until resumed by hand


async def _resume() -> dict:
    from app.routers.radio import reconnect_radio

    _conn["pause_until"] = None
    return await reconnect_radio()


async def _resume_later(secs: float, gen: int) -> None:
    """End a timed pause, unless the operator paused or resumed again since."""
    global _pause_task
    try:
        await asyncio.sleep(secs)
        if _conn.get("gen") != gen:
            return  # a newer pause or resume owns the connection now
        _pause_task = None
        if not getattr(radio_runtime, "connection_desired", True):
            logger.info("Othex: timed pause over, reconnecting the radio")
            try:
                await _resume()
            except Exception as exc:  # the monitor keeps trying from here
                logger.info("Othex: reconnect after the timed pause failed: %s", exc)
    except asyncio.CancelledError:
        pass


@router.post("/pause")
async def pause_radio(body: PauseRequest) -> dict:
    """Pause the connection; with ``minutes`` it resumes on its own afterwards."""
    global _pause_task
    from app.routers.radio import disconnect_radio

    if body.minutes is not None and not 1 <= body.minutes <= 24 * 60:
        raise HTTPException(status_code=400, detail="Pause for 1 minute to 24 hours")
    if _pause_task is not None:
        _pause_task.cancel()
        _pause_task = None
    await disconnect_radio()
    gen = _new_connection_choice()
    if body.minutes:
        secs = body.minutes * 60
        _conn["pause_until"] = int(time.time()) + secs
        _pause_task = asyncio.create_task(_resume_later(secs, gen))
    else:
        _conn["pause_until"] = None
    return connection_state()


@router.post("/resume")
async def resume_radio() -> dict:
    global _pause_task
    if _pause_task is not None:
        _pause_task.cancel()
        _pause_task = None
    _new_connection_choice()
    try:
        await _resume()
    except HTTPException:
        pass  # the state below says what happened; the monitor keeps trying
    return connection_state()


@router.get("/connection")
async def radio_connection() -> dict:
    return connection_state()


# ------------------------------------------------------------------ backup


def contact_link(name: str, public_key: str, kind: int) -> str:
    """MeshCore contact share link (as the MeshCore apps use)."""
    return (
        f"meshcore://contact/add?name={quote(name or '', safe='-_.')}"
        f"&public_key={public_key.lower()}&type={int(kind)}"
    )


def channel_link(name: str, key_hex: str) -> str:
    return f"meshcore://channel/add?name={quote(name or '', safe='-_.')}&secret={key_hex.lower()}"


def _self_info() -> dict:
    mc = getattr(radio_runtime, "meshcore", None)
    info = getattr(mc, "self_info", None) if mc is not None else None
    return dict(info) if isinstance(info, dict) else {}


@router.get("/backup")
async def radio_backup(response: Response) -> dict:
    """What the radio holds, without secrets: contacts, channel slot names, device info.

    Channel keys and their share links come only from the confirmed export below.
    The radio's private key is never part of either.
    """
    response.headers["Cache-Control"] = "no-store"
    return await _backup(with_channel_keys=False)


class ExportRequest(BaseModel):
    confirm: bool = False
    # public key of the radio the operator confirmed; without it: the one connected
    device: str | None = Field(default=None, min_length=1, max_length=128)


@router.post("/backup/export")
async def radio_backup_export(body: ExportRequest, response: Response) -> dict:
    """The backup with channel keys and meshcore:// channel links, after a confirm.

    POST only, never cached, never logged (the file is meant to carry the keys).
    """
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Confirm first")
    _check_export_device(body.device)
    backup = await _backup(with_channel_keys=True)
    _check_export_device(body.device)  # building it takes a moment
    logger.info("Othex: backup with channel keys exported to the operator")
    return backup


def _check_export_device(device: str | None) -> None:
    now = str(_self_info().get("public_key") or "").lower()
    if device is not None and now != device.strip().lower():
        raise HTTPException(status_code=409, detail=CHANGED_DETAIL)


async def _backup(*, with_channel_keys: bool) -> dict:
    from app.repository import ChannelRepository
    from app.repository import contacts as contacts_repo

    info = _self_info()
    name = str(info.get("name") or "")
    pubkey = str(info.get("public_key") or "")
    device = {
        "name": name or None,
        "public_key": pubkey or None,
        "model": getattr(radio_runtime, "device_model", None),
        "firmware_version": getattr(radio_runtime, "firmware_version", None),
        "firmware_build": getattr(radio_runtime, "firmware_build", None),
        "max_contacts": getattr(radio_runtime, "max_contacts", None),
        "max_channels": getattr(radio_runtime, "max_channels", None),
        "radio": {
            k: info.get(k)
            for k in ("radio_freq", "radio_bw", "radio_sf", "radio_cr", "tx_power")
            if k in info
        },
    }
    slots = []
    try:
        cache = sorted(radio_runtime.get_channel_send_cache_snapshot(), key=lambda kv: kv[1])
    except Exception:
        cache = []
    for key, slot in cache:
        key = str(key).upper()
        ch = await ChannelRepository.get_by_key(key)
        ch_name = ch.name if ch is not None else ""
        entry: dict[str, Any] = {"slot": int(slot), "name": ch_name}
        if with_channel_keys:
            entry.update(key=key, share=channel_link(ch_name, key))
        slots.append(entry)
    contacts = []
    async with contacts_repo.db.readonly() as conn:
        async with conn.execute(
            "SELECT public_key, name, type, lat, lon, last_advert, on_radio, favorite "
            "FROM contacts ORDER BY on_radio DESC, name COLLATE NOCASE"
        ) as cur:
            for row in await cur.fetchall():
                pk = str(row["public_key"])
                if len(pk) != 64:
                    continue  # prefix-only rows cannot be shared
                contacts.append(
                    {
                        "public_key": pk,
                        "name": row["name"],
                        "type": row["type"],
                        "lat": row["lat"],
                        "lon": row["lon"],
                        "last_advert": row["last_advert"],
                        "on_radio": bool(row["on_radio"]),
                        "favorite": bool(row["favorite"]),
                        "share": contact_link(row["name"] or "", pk, row["type"] or 0),
                    }
                )
    return {
        "format": "othex-radio-backup",
        "version": 1,
        "channel_keys": with_channel_keys,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "device": device,
        "share": contact_link(name, pubkey, 1) if len(pubkey) == 64 else None,
        "channel_slots": slots,
        "contacts": contacts,
    }


# ------------------------------------------------------------------ private key


class RevealRequest(BaseModel):
    confirm: bool = False
    device: str | None = Field(default=None, max_length=128)  # the confirmed radio's public key


def _same_device(confirmed: str | None) -> bool:
    """True when the connected radio is the one the operator confirmed."""
    now = _device_now()
    return bool(confirmed) and now is not None and now == str(confirmed).strip().lower()


def _refuse_listen_only() -> None:
    """The handlers refuse on their own too, not only the route gate."""
    if readonly.enabled():
        from app.othex.hooks import READ_ONLY_DETAIL

        raise HTTPException(status_code=409, detail=READ_ONLY_DETAIL)


def _refuse_other_device(confirmed: str | None) -> None:
    if not getattr(radio_runtime, "is_connected", False) or not _same_device(confirmed):
        raise HTTPException(status_code=409, detail=CHANGED_DETAIL)
    radio_runtime.require_connected()  # 423 until its start-up is through


@router.post("/private-key/reveal")
async def reveal_private_key(body: RevealRequest, response: Response) -> dict:
    """The radio's private key, for the operator who confirmed (shown for 30 s).

    POST only, never cached, never logged. Same switch as the core export.
    """
    from app.keystore import get_private_key

    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Confirm first")
    if not settings.enable_local_private_key_export:
        raise HTTPException(
            status_code=403, detail="Private key export is turned off on the server"
        )
    if not body.device:
        raise HTTPException(status_code=400, detail="Say which radio the key is for")
    _refuse_other_device(body.device)
    key = get_private_key()
    if key is None:
        raise HTTPException(status_code=404, detail="The radio's key has not been read yet")
    from app.keystore import get_public_key

    held = get_public_key()
    if held is None or held.hex() != str(body.device).strip().lower():
        # the key in memory belongs to another radio (read before a swap)
        raise HTTPException(status_code=409, detail=CHANGED_DETAIL)
    logger.info("Othex: private key revealed to the operator for %d s", REVEAL_SECS)
    return {"private_key": key.hex(), "reveal_secs": REVEAL_SECS}


class ReplaceKeyRequest(BaseModel):
    confirm: bool = False
    device: str = Field(min_length=1, max_length=128)  # the confirmed radio's public key
    # checked by hand, so a bad key is never echoed back in a validation error
    private_key: str = ""


@router.post("/private-key/replace")
async def replace_private_key(body: ReplaceKeyRequest) -> dict:
    """Give the confirmed radio a new identity, then reboot it.

    Refused when another radio is connected than the one confirmed; the key is
    never logged or returned.
    """
    from app.keystore import export_and_store_private_key
    from app.services.radio_commands import (
        KeystoreRefreshError,
        RadioCommandRejectedError,
        RadioNotConfirmedError,
        import_private_key_and_refresh_keystore,
        read_private_key,
    )

    if not body.confirm:
        raise HTTPException(status_code=400, detail="Confirm first")
    _refuse_listen_only()
    try:
        key_bytes = read_private_key(body.private_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    _refuse_other_device(body.device)
    logger.info("Othex: replacing the radio's private key (confirmed by the operator)")
    async with radio_runtime.radio_operation("othex_import_private_key") as mc:
        _refuse_other_device(body.device)  # it may have connected anew while this waited
        try:
            await import_private_key_and_refresh_keystore(
                mc, key_bytes, export_and_store_private_key_fn=export_and_store_private_key
            )
        except (RadioCommandRejectedError, KeystoreRefreshError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RadioNotConfirmedError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None
        await mc.commands.reboot()
    return {"status": "ok", "rebooting": True}


LOCATION_UNKNOWN = (
    "The radio did not say whether its location goes out with an advert, so nothing was "
    "sent. Try again."
)
LOCATION_CHANGED = (
    "The radio's location setting changed since you confirmed. "
    "Nothing was sent. Check it and try again."
)


class AdvertRequest(BaseModel):
    confirm: bool = False
    mode: Literal["flood", "zero_hop"] = "flood"
    device: str = Field(min_length=1, max_length=128)
    # what the confirm told the operator the advert carries
    location: Literal["off", "current"]
    lat: float | None = None
    lon: float | None = None


def _advert_matches(info: dict, body: AdvertRequest) -> bool:
    policy = "off" if info.get("adv_loc_policy", 1) == 0 else "current"
    if policy != body.location:
        return False
    if body.location == "off":
        return True
    lat, lon = info.get("adv_lat", 0.0), info.get("adv_lon", 0.0)
    if body.lat is None or body.lon is None:
        return False
    return abs(float(lat) - body.lat) < 1e-6 and abs(float(lon) - body.lon) < 1e-6


async def fresh_self_info(mc: Any, device: str) -> dict:
    """The radio's own word on its settings, asked right now. A change whose answer
    was lost is on the radio but not in the app's copy, and an advert goes out with
    what the radio holds."""
    from meshcore import EventType

    res = await mc.commands.send_appstart()
    if res is None or res.type == EventType.ERROR or not isinstance(res.payload, dict):
        raise HTTPException(status_code=502, detail=LOCATION_UNKNOWN)
    onair.settings_read(mc)  # the name of a save it did not confirm is certain now
    if str(res.payload.get("public_key") or "").lower() != device.strip().lower():
        raise HTTPException(status_code=409, detail=CHANGED_DETAIL)
    return res.payload


@router.post("/advertise")
async def advertise(body: AdvertRequest) -> dict:
    """Send the advert the operator confirmed, from the radio they confirmed.

    Refused with nothing sent when the radio or its location setting changed
    since the confirm, so the confirm never promises the wrong thing.
    """
    from app.radio_sync import send_advertisement

    if not body.confirm:
        raise HTTPException(status_code=400, detail="Confirm first")
    _refuse_listen_only()
    _refuse_other_device(body.device)
    async with radio_runtime.radio_operation("othex_manual_advertisement") as mc:
        _refuse_other_device(body.device)  # it may have connected anew while this waited
        if not _advert_matches(await fresh_self_info(mc, body.device), body):
            raise HTTPException(
                status_code=409,
                detail=LOCATION_CHANGED,
            )
        logger.info("Othex: sending a %s advert", body.mode.replace("_", "-"))
        ok = await send_advertisement(mc, force=True, mode=body.mode)
    if not ok:
        raise HTTPException(status_code=422, detail="The radio did not send the advert")
    return {"status": "ok"}
