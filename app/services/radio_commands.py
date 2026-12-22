import logging
from collections.abc import Awaitable, Callable
from typing import Any

from meshcore import EventType

from app.othex import onair
from app.services.flood_scope import radio_said_no

logger = logging.getLogger(__name__)


class RadioCommandServiceError(RuntimeError):
    """Base error for reusable radio command workflows."""


class PathHashModeUnsupportedError(RadioCommandServiceError):
    """Raised when firmware does not support path hash mode updates."""


class RadioNotConfirmedError(RadioCommandServiceError):
    """Othex: the radio did not say what it holds after the writes."""


class RadioParamsChangedError(RadioCommandServiceError):
    """Othex: the radio parameters are no longer the ones the change was made from."""


class RadioCommandRejectedError(RadioCommandServiceError):
    """Raised when the radio reports an error for a command."""


class KeystoreRefreshError(RadioCommandServiceError):
    """Raised when server-side keystore refresh fails after import."""


async def read_path_hash_mode(mc: Any) -> int | None:
    """Othex: the path hash mode the radio says it uses; None when it does not say."""
    try:
        res = await mc.commands.send_device_query()
    except Exception:  # noqa: BLE001
        logger.debug("Path hash mode not read", exc_info=True)
        return None
    if res is None or res.type == EventType.ERROR or not isinstance(res.payload, dict):
        return None
    mode = res.payload.get("path_hash_mode")
    if not isinstance(mode, int):
        return None
    onair.note(mc, onair.PATH, mode)
    return mode


async def settings_read_again(mc: Any) -> bool:
    """Othex: after a save the radio did not confirm, ask it what it holds now. False when
    it does not answer: its name and the rest are not certain. Asks nothing otherwise."""
    if not onair.settings_unread(mc):
        return True
    try:
        info = await mc.commands.send_appstart()
    except Exception:  # noqa: BLE001
        logger.debug("Radio settings not read again", exc_info=True)
        return False
    if info is None or info.type == EventType.ERROR:
        return False
    onair.settings_read(mc)
    return True


def radio_units(value: Any) -> int:
    """Othex: a frequency (MHz) or bandwidth (kHz) as the whole number the radio gets."""
    return round(float(value or 0) * 1000)


def _for_the_library(value: float) -> float:
    """Othex: it cuts value * 1000 off instead of rounding it, so 1 kHz could get lost."""
    units = radio_units(value)
    return value if int(float(value) * 1000) == units else (units + 0.5) / 1000


def _same_params(a: Any, info: dict[str, Any]) -> bool:
    return (
        radio_units(a.freq) == radio_units(info.get("radio_freq"))
        and radio_units(a.bw) == radio_units(info.get("radio_bw"))
        and a.sf == info.get("radio_sf")
        and a.cr == info.get("radio_cr")
    )


async def path_hash_read_again(mc: Any, runtime: Any) -> bool:
    """Othex: the same for the path hash mode after a write without a clear answer."""
    if not (onair.unsure(mc, onair.PATH) and runtime.path_hash_mode_supported):
        return True
    mode = await read_path_hash_mode(mc)
    if mode is None:
        return False
    runtime.path_hash_mode = mode
    return True


def holds_unread(mc: Any, runtime: Any) -> bool:
    """Othex: must the radio be asked before its settings are shown?"""
    return onair.settings_unread(mc) or bool(
        onair.unsure(mc, onair.PATH) and runtime.path_hash_mode_supported
    )


async def read_unread(mc: Any, runtime: Any) -> bool:
    """Othex: ask for whatever a write left open. False when the radio does not answer."""
    return await settings_read_again(mc) and await path_hash_read_again(mc, runtime)


async def apply_radio_config_update(
    mc,
    update,
    *,
    path_hash_mode_supported: bool,
    set_path_hash_mode: Callable[[int], None],
    sync_radio_time_fn: Callable[[Any], Awaitable[Any]],
    check_radio: Callable[[], None] | None = None,
) -> bool:
    """Apply a validated radio-config update to the connected radio.

    Othex: False when the radio does not report the path hash mode asked for.
    ``check_radio`` raises when another radio than the confirmed one answers.
    """
    if update.path_hash_mode is not None and not path_hash_mode_supported:
        # Othex: before the first write, so the rest is not saved without it
        raise PathHashModeUnsupportedError("Firmware does not support path hash mode setting")
    if not await settings_read_again(mc):  # an earlier save may be on the radio
        raise RadioNotConfirmedError(
            "The radio did not confirm the save before this one and does not answer now. "
            "Nothing was written this time. Try again."
        )
    if check_radio is not None:
        check_radio()  # that read may have shown another radio
    if update.radio_before is not None and not _same_params(
        update.radio_before, mc.self_info or {}
    ):
        raise RadioParamsChangedError(
            "The radio parameters changed on the radio since this page read them. "
            "Nothing was written. Reload the page to see them."
        )
    onair.settings_written(mc)
    path_hash_confirmed = True
    if update.advert_location_source is not None:
        advert_loc_policy = 0 if update.advert_location_source == "off" else 1
        logger.info(
            "Setting advert location policy to %s",
            update.advert_location_source,
        )
        result = await mc.commands.set_advert_loc_policy(advert_loc_policy)
        if result is not None and result.type == EventType.ERROR:
            raise RadioCommandRejectedError(
                f"Failed to set advert location policy: {result.payload}"
            )

    if update.multi_acks_enabled is not None:
        multi_acks = 1 if update.multi_acks_enabled else 0
        logger.info("Setting multi ACKs to %d", multi_acks)
        result = await mc.commands.set_multi_acks(multi_acks)
        if result is not None and result.type == EventType.ERROR:
            raise RadioCommandRejectedError(f"Failed to set multi ACKs: {result.payload}")

    if update.telemetry_mode_base is not None:
        logger.info("Setting telemetry_mode_base to %d", update.telemetry_mode_base)
        result = await mc.commands.set_telemetry_mode_base(update.telemetry_mode_base)
        if result is not None and result.type == EventType.ERROR:
            raise RadioCommandRejectedError(
                f"Failed to set telemetry mode (base): {result.payload}"
            )

    if update.telemetry_mode_loc is not None:
        logger.info("Setting telemetry_mode_loc to %d", update.telemetry_mode_loc)
        result = await mc.commands.set_telemetry_mode_loc(update.telemetry_mode_loc)
        if result is not None and result.type == EventType.ERROR:
            raise RadioCommandRejectedError(
                f"Failed to set telemetry mode (location): {result.payload}"
            )

    if update.telemetry_mode_env is not None:
        logger.info("Setting telemetry_mode_env to %d", update.telemetry_mode_env)
        result = await mc.commands.set_telemetry_mode_env(update.telemetry_mode_env)
        if result is not None and result.type == EventType.ERROR:
            raise RadioCommandRejectedError(
                f"Failed to set telemetry mode (environment): {result.payload}"
            )

    if update.name is not None:
        logger.info("Setting the radio's name")  # Othex: the support snapshot shows the log
        await mc.commands.set_name(update.name)

    if update.lat is not None or update.lon is not None:
        current_info = mc.self_info
        lat = update.lat if update.lat is not None else current_info.get("adv_lat", 0.0)
        lon = update.lon if update.lon is not None else current_info.get("adv_lon", 0.0)
        logger.info("Setting the radio's position")
        await mc.commands.set_coords(lat=lat, lon=lon)

    if update.tx_power is not None:
        logger.info("Setting TX power to %d dBm", update.tx_power)
        await mc.commands.set_tx_power(val=update.tx_power)

    if update.radio is not None:
        logger.info(
            "Setting radio params: freq=%f MHz, bw=%f kHz, sf=%d, cr=%d",
            update.radio.freq,
            update.radio.bw,
            update.radio.sf,
            update.radio.cr,
        )
        await mc.commands.set_radio(
            freq=_for_the_library(update.radio.freq),
            bw=_for_the_library(update.radio.bw),
            sf=update.radio.sf,
            cr=update.radio.cr,
        )

    if update.path_hash_mode is not None:
        logger.info("Setting path hash mode to %d", update.path_hash_mode)
        onair.writing(mc, onair.PATH)
        result = await mc.commands.set_path_hash_mode(update.path_hash_mode)
        # Othex: what the radio reports counts, not the acknowledgement alone
        mode = await read_path_hash_mode(mc)
        if mode is not None:
            set_path_hash_mode(mode)
        if result is not None and result.type == EventType.ERROR:
            raise RadioCommandRejectedError(f"Failed to set path hash mode: {result.payload}")
        path_hash_confirmed = mode == update.path_hash_mode

    await sync_radio_time_fn(mc)

    # Commands like set_name() write to flash but don't update cached self_info.
    # send_appstart() forces a fresh SELF_INFO so the response reflects changes.
    info = await mc.commands.send_appstart()
    if info is None or info.type == EventType.ERROR:  # Othex: self_info is the old one then
        raise RadioNotConfirmedError(
            "The settings were sent, but the radio did not answer when they were read back. "
            "Read them again to see what it holds."
        )
    onair.settings_read(mc)
    return path_hash_confirmed


def read_private_key(text: str) -> bytes:
    """Othex: the 64 bytes of a key someone typed in; ValueError, which never quotes it, when
    no radio could use them. Checked before the app forgets anything or asks the radio."""
    from app.decoder import derive_public_key

    try:
        key_bytes = bytes.fromhex(text)
    except ValueError:
        raise ValueError("The key must be 128 hex characters") from None
    if len(key_bytes) != 64:
        raise ValueError("The key must be 128 hex characters")
    try:
        derive_public_key(key_bytes)
    except Exception:  # noqa: BLE001 - e.g. all zeros
        raise ValueError("This is not a usable private key") from None
    return key_bytes


async def import_private_key_and_refresh_keystore(
    mc,
    key_bytes: bytes,
    *,
    export_and_store_private_key_fn: Callable[[Any], Awaitable[bool]],
) -> None:
    """Import a private key and refresh the in-memory keystore immediately.

    Othex: the radio is someone else from here on, so the identity the app knew is
    dropped before the command goes out: nothing that waits for "the same radio" (a
    confirmed change, a repeated DM) may still match it. It comes back only when the
    radio says the key was not taken; otherwise the radio is asked who it is now.
    """
    from app import keystore
    from app.decoder import derive_public_key
    from app.othex.radios import manager as othex_radios

    expected = derive_public_key(key_bytes).hex()  # raises before anything is forgotten
    old = (mc.self_info or {}).get("public_key")
    kept = keystore.get_private_key()
    was_unread = onair.settings_unread(mc)

    def unchanged(why: str) -> RadioCommandRejectedError:
        if old:
            mc.self_info["public_key"] = old
        if kept is not None:
            keystore.set_private_key(kept)
        return RadioCommandRejectedError(f"Failed to import private key: {why}")

    onair.settings_written(mc)
    if mc.self_info:
        mc.self_info.pop("public_key", None)
    keystore.clear_keys()
    try:
        result = await mc.commands.import_private_key(key_bytes)
    except Exception as exc:  # noqa: BLE001 - it may have arrived: ask below
        logger.warning("The private key import was not answered (%s)", type(exc).__name__)
        result = None
    if result is not None and radio_said_no(result):
        if not was_unread:
            onair.settings_read(mc)
        raise unchanged(str(result.payload))

    taken = result is not None and result.type != EventType.ERROR
    if not await settings_read_again(mc) and not await settings_read_again(mc):
        raise RadioNotConfirmedError(
            "The key was sent, but the radio did not say who it is now. Reconnect to it "
            "to see which key it uses."
        )
    now = (mc.self_info or {}).get("public_key")
    if old and now == old != expected:
        if not taken:
            raise unchanged("the radio did not answer and still uses its old key")
        if kept is not None:  # its keys are still the ones the app had
            keystore.set_private_key(kept)
        raise RadioNotConfirmedError(
            "The radio said it took the key, but it still uses its old one. Restart the "
            "radio, then check its public key."
        )
    await othex_radios.note_main_radio(mc)
    if now != expected:
        raise RadioNotConfirmedError(
            "The radio now uses neither its old key nor the new one. Is it another radio? "
            "Reconnect to it to read messages with the key it uses."
        )

    keystore_refreshed = False
    for attempt in range(2):
        if attempt:
            logger.warning("Keystore refresh failed after import, retrying once")
        try:
            keystore_refreshed = await export_and_store_private_key_fn(mc)
        except RuntimeError:
            logger.debug("Private key not read back", exc_info=True)
        if keystore_refreshed:
            break

    if not keystore_refreshed:
        raise KeystoreRefreshError(
            "Private key imported on radio, but server-side keystore refresh failed. "
            "Reconnect to apply the new key for DM decryption."
        )
