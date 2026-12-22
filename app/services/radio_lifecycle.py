import asyncio
import logging
from datetime import UTC, datetime

from app.othex import onair
from app.othex import push_alerts as othex_alerts  # Othex: queued messages stay quiet
from app.othex.gate import hand_over
from app.othex.queue_tap import hold_link, open_tap, queue_tap, reads_by_itself, release_link

logger = logging.getLogger(__name__)

POST_CONNECT_SETUP_TIMEOUT_SECONDS = 300
POST_CONNECT_SETUP_MAX_ATTEMPTS = 2


def _clean_device_string(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _decode_fixed_string(raw: bytes, start: int, length: int) -> str | None:
    if len(raw) < start:
        return None
    return _clean_device_string(
        raw[start : start + length].decode("utf-8", "ignore").replace("\0", "")
    )


async def run_post_connect_setup(radio_manager) -> None:
    """Run shared radio initialization after a transport connection succeeds."""
    from app.config import settings as app_settings_config
    from app.event_handlers import register_event_handlers
    from app.keystore import export_and_store_private_key, keep_only_key_of
    from app.radio_sync import (
        drain_pending_messages,
        get_radio_channel_limit,
        othex_finish_queue,
        send_advertisement,
        start_message_polling,
        start_periodic_advert,
        start_periodic_sync,
        start_telemetry_collect,
        sync_and_offload_all,
        sync_radio_time,
    )

    if not radio_manager.meshcore:
        return

    if radio_manager._setup_lock is None:
        radio_manager._setup_lock = asyncio.Lock()

    async def _setup_body() -> None:
        if not radio_manager.meshcore:
            return
        radio_manager._setup_in_progress = True
        radio_manager._setup_complete = False
        try:
            # Hold the operation lock for all radio I/O during setup.
            # This prevents user-initiated operations (send message, etc.)
            # from interleaving commands on the serial link.
            await radio_manager._acquire_operation_lock("post_connect_setup", blocking=True)
            try:
                mc = radio_manager.meshcore
                if not mc:
                    return
                hold_link(mc)  # Othex: until the slots and the queue are read (queue_tap)
                # Othex: an earlier try that stopped half way may have left the reader on.
                # Nothing leaves the queue before this try knows the slots.
                if reads_by_itself(mc):
                    await mc.stop_auto_message_fetching()
                from app.othex.radios import manager as othex_radios

                # Register event handlers against the locked, current transport.
                # Othex: they hold what comes in until it is noted which radio this is, and
                # its key is there (a route and the ack in it cannot be read without).
                known = asyncio.Event()
                register_event_handlers(mc, known)
                # Othex: a listen-mode radio's adverts and overwrites keep the
                # on-radio count right (nothing is written to the radio).
                from app.othex import radiocontacts as othex_radiocontacts

                othex_radiocontacts.register(mc)
                hand_over(mc)  # Othex: what came in before the handlers above were there
                try:
                    await othex_radios.note_main_radio(mc)
                    # Othex: this radio may not give its key; the one before had another
                    keep_only_key_of((mc.self_info or {}).get("public_key"))
                    await export_and_store_private_key(mc)
                finally:
                    known.set()

                from app.othex import readonly as othex_readonly

                read_only = othex_readonly.enabled()
                # Othex: a protected radio (writes on) gets the same listen-only setup.
                listen_sync = othex_readonly.listen_sync_enabled()

                # Sync radio clock with system time
                if not listen_sync:
                    await sync_radio_time(mc)

                # Query path hash mode support (best-effort; older firmware won't report it).
                # If the library's parsed payload is missing path_hash_mode (e.g. stale
                # .pyc on WSL2 Windows mounts), fall back to raw-frame extraction.
                reader = mc._reader
                _original_handle_rx = reader.handle_rx
                _captured_frame: list[bytes] = []

                async def _capture_handle_rx(data: bytearray) -> None:
                    from meshcore.packets import PacketType

                    if len(data) > 0 and data[0] == PacketType.DEVICE_INFO.value:
                        _captured_frame.append(bytes(data))
                    return await _original_handle_rx(data)

                reader.handle_rx = _capture_handle_rx
                radio_manager.device_info_loaded = False
                radio_manager.max_contacts = None
                radio_manager.device_model = None
                radio_manager.firmware_build = None
                radio_manager.firmware_version = None
                radio_manager.firmware_ver_code = None
                radio_manager.max_channels = 40
                radio_manager.path_hash_mode = 0
                radio_manager.path_hash_mode_supported = False
                try:
                    device_query = await mc.commands.send_device_query()
                    payload = (
                        device_query.payload
                        if device_query is not None and isinstance(device_query.payload, dict)
                        else {}
                    )

                    payload_max_contacts = payload.get("max_contacts")
                    if isinstance(payload_max_contacts, int):
                        radio_manager.max_contacts = max(1, payload_max_contacts)

                    payload_max_channels = payload.get("max_channels")
                    if isinstance(payload_max_channels, int):
                        radio_manager.max_channels = max(1, payload_max_channels)

                    radio_manager.device_model = _clean_device_string(payload.get("model"))
                    radio_manager.firmware_build = _clean_device_string(payload.get("fw_build"))
                    radio_manager.firmware_version = _clean_device_string(payload.get("ver"))

                    fw_ver = payload.get("fw ver")
                    payload_reports_device_info = isinstance(fw_ver, int) and fw_ver >= 3
                    if payload_reports_device_info:
                        radio_manager.device_info_loaded = True
                        radio_manager.firmware_ver_code = fw_ver

                    if "path_hash_mode" in payload and isinstance(payload["path_hash_mode"], int):
                        radio_manager.path_hash_mode = payload["path_hash_mode"]
                        radio_manager.path_hash_mode_supported = True
                        onair.note(mc, onair.PATH, radio_manager.path_hash_mode)

                    if _captured_frame:
                        # Raw-frame fallback / completion:
                        # byte 1 = fw_ver, byte 2 = max_contacts/2, byte 3 = max_channels,
                        # bytes 8:20 = fw_build, 20:60 = model, 60:80 = ver, byte 81 = path_hash_mode
                        raw = _captured_frame[-1]
                        fw_ver = raw[1] if len(raw) > 1 else 0
                        if fw_ver >= 3:
                            radio_manager.device_info_loaded = True
                            radio_manager.firmware_ver_code = fw_ver
                            if radio_manager.max_contacts is None and len(raw) >= 3:
                                radio_manager.max_contacts = max(1, raw[2] * 2)
                            if len(raw) >= 4 and not isinstance(payload_max_channels, int):
                                radio_manager.max_channels = max(1, raw[3])
                            if radio_manager.firmware_build is None:
                                radio_manager.firmware_build = _decode_fixed_string(raw, 8, 12)
                            if radio_manager.device_model is None:
                                radio_manager.device_model = _decode_fixed_string(raw, 20, 40)
                            if radio_manager.firmware_version is None:
                                radio_manager.firmware_version = _decode_fixed_string(raw, 60, 20)
                        if (
                            not radio_manager.path_hash_mode_supported
                            and fw_ver >= 10
                            and len(raw) >= 82
                        ):
                            radio_manager.path_hash_mode = raw[81]
                            radio_manager.path_hash_mode_supported = True
                            onair.note(mc, onair.PATH, radio_manager.path_hash_mode)
                            logger.warning(
                                "path_hash_mode=%d extracted from raw frame "
                                "(stale .pyc? try: rm %s)",
                                radio_manager.path_hash_mode,
                                getattr(
                                    __import__("meshcore.reader", fromlist=["reader"]),
                                    "__cached__",
                                    "meshcore __pycache__/reader.*.pyc",
                                ),
                            )
                    if radio_manager.path_hash_mode_supported:
                        logger.info("Path hash mode: %d (supported)", radio_manager.path_hash_mode)
                    else:
                        logger.debug("Firmware does not report path_hash_mode")
                    if radio_manager.device_info_loaded:
                        logger.info(
                            "Radio device info: model=%s build=%s version=%s max_contacts=%s max_channels=%d",
                            radio_manager.device_model or "unknown",
                            radio_manager.firmware_build or "unknown",
                            radio_manager.firmware_version or "unknown",
                            radio_manager.max_contacts
                            if radio_manager.max_contacts is not None
                            else "unknown",
                            radio_manager.max_channels,
                        )
                        try:
                            time_result = await mc.commands.get_time()
                            radio_time = (
                                time_result.payload.get("time")
                                if time_result is not None and time_result.payload
                                else None
                            )
                            if isinstance(radio_time, int):
                                logger.info(
                                    "Radio clock at connect: epoch=%d utc=%s",
                                    radio_time,
                                    datetime.fromtimestamp(radio_time, UTC).strftime(
                                        "%Y-%m-%d %H:%M:%S UTC"
                                    ),
                                )
                        except Exception as exc:
                            logger.debug("Failed to query radio clock after device info: %s", exc)
                    logger.info("Max channel slots: %d", radio_manager.max_channels)
                except Exception as exc:
                    logger.debug("Failed to query device info capabilities: %s", exc)
                finally:
                    reader.handle_rx = _original_handle_rx

                # Apply flood scope from settings (best-effort; older firmware may
                # not support the mode-1 unscoped command). Done after the device
                # query so radio_manager.firmware_ver_code is known and the unscoped
                # path can pick the correct firmware command.
                from app.region_scope import normalize_region_scope
                from app.repository import AppSettingsRepository
                from app.services.flood_scope import not_taken, set_radio_flood_scope

                app_settings = await AppSettingsRepository.get()
                scope = normalize_region_scope(app_settings.flood_scope)
                try:
                    if not listen_sync:
                        result = await set_radio_flood_scope(
                            mc, scope, fw_ver=radio_manager.firmware_ver_code
                        )
                        if (failure := not_taken(result)) is None:
                            logger.info("Applied flood_scope=%r", scope or "(disabled)")
                        else:  # Othex
                            logger.log(
                                logging.WARNING if scope else logging.INFO,
                                "The radio did not take flood_scope=%r: %s",
                                scope or "(disabled)",
                                failure,
                            )
                except Exception as exc:
                    logger.warning("Failed to apply configured flood scope to radio: %s", exc)

                # Othex: the skip setting wins over the read-only sync.
                if app_settings_config.skip_post_connect_sync:
                    logger.info(
                        "Skipping sync/offload/advert/drain (MESHCORE_SKIP_POST_CONNECT_SYNC)"
                    )
                elif listen_sync:
                    label = "Read-only radio" if read_only else "Protected radio"
                    radio_manager.othex_queue_halted = None
                    result = await othex_readonly.read_only_sync(mc, radio_manager)
                    logger.info(
                        "%s: read %d contacts and %d channels (nothing changed)",
                        label,
                        result["contacts"],
                        result["channels"],
                    )
                    failed_slots = result.get("failed_slots") or []
                    if failed_slots:
                        # Reading a queued message removes it from the radio; with a
                        # slot unread, a channel message for it could not be stored.
                        othex_readonly.halt_queue(
                            radio_manager,
                            "Channel slot(s) "
                            + ", ".join(str(i) for i in failed_slots)
                            + " could not be read",
                        )
                    else:
                        open_tap(mc, radio_manager.pending_message_channel_slots())
                        with othex_alerts.queued_on_radio(mc):  # Othex: no chime for the backlog
                            drained = await drain_pending_messages(mc)
                        logger.info("%s: drained %d queued message(s)", label, drained)
                else:
                    # Sync contacts/channels from radio to DB and clear radio
                    logger.info("Syncing and offloading radio data...")
                    # Othex: the queue is read out before slots are cleared
                    first = open_tap(mc, dict.fromkeys(range(get_radio_channel_limit()), ""))
                    result = await sync_and_offload_all(mc)
                    c = result.get("contacts", {})
                    ch = result.get("channels", {})
                    logger.info(
                        "Sync complete: %d contacts synced, %d channels synced, %d channels cleared",
                        c.get("synced", 0),
                        ch.get("synced", 0),
                        ch.get("cleared", 0),
                    )

                    # Send advertisement to announce our presence (if enabled and not throttled)
                    if await send_advertisement(mc):
                        logger.info("Advertisement sent")
                    else:
                        logger.debug("Advertisement skipped (disabled or throttled)")

                    # Drain any messages that were queued before we connected.
                    # This must happen BEFORE starting auto-fetch, otherwise both
                    # compete on get_msg() with interleaved radio I/O.
                    # Othex: what the radio kept is read before its slots are cleared
                    # (sync_and_offload_channels); this reads what came in since.
                    drained = ch.get("drained", 0)
                    slots = {**first.slots, **radio_manager.pending_message_channel_slots()}
                    tap = open_tap(mc, slots)
                    # the first one closes only once the queue is read out
                    tap.read_before = tap.read_before or tap is not first
                    if tap.after_clear or not tap.unread:
                        tap.after_clear = False
                        with othex_alerts.queued_on_radio(mc):  # Othex: no chime for the backlog
                            drained += await drain_pending_messages(mc)
                    if drained > 0:
                        logger.info("Drained %d pending message(s)", drained)
                    radio_manager.clear_pending_message_channel_slots()

                # Othex: the library's fetcher reads (and so removes) a queued message
                # at once. Not with the sync skipped or the queue held.
                if app_settings_config.skip_post_connect_sync or (
                    listen_sync and radio_manager.othex_queue_halted is not None
                ):
                    logger.info("Auto message fetching not started; the radio keeps its queue")
                elif othex_finish_queue(radio_manager, mc):
                    await mc.start_auto_message_fetching()
                    logger.info("Auto message fetching started")
            finally:
                if (left := queue_tap(mc)) is not None:
                    # Othex: also when the setup failed half way through the queue
                    left.unread = left.unread or not app_settings_config.skip_post_connect_sync
                    othex_finish_queue(radio_manager, mc)
                release_link(mc)
                radio_manager._release_operation_lock("post_connect_setup")

            if listen_sync:
                if not app_settings_config.skip_post_connect_sync:
                    start_message_polling()
            elif not app_settings_config.skip_post_connect_sync:
                # Start background tasks AFTER releasing the operation lock.
                # These tasks acquire their own locks when they need radio access.
                start_periodic_sync()
                start_periodic_advert()
                start_message_polling()
                start_telemetry_collect()

            radio_manager._setup_complete = True
        finally:
            radio_manager._setup_in_progress = False

    async with radio_manager._setup_lock:
        await asyncio.wait_for(_setup_body(), timeout=POST_CONNECT_SETUP_TIMEOUT_SECONDS)

    logger.info("Post-connect setup complete")


async def prepare_connected_radio(radio_manager, *, broadcast_on_success: bool = True) -> bool:
    """Finish setup for an already-connected radio and optionally broadcast health."""
    from app.websocket import broadcast_error, broadcast_health

    if not radio_manager.connection_desired:
        if radio_manager.is_connected:
            await radio_manager.disconnect()
        return False

    for attempt in range(1, POST_CONNECT_SETUP_MAX_ATTEMPTS + 1):
        try:
            await radio_manager.post_connect_setup()
            break
        except TimeoutError as exc:
            if attempt < POST_CONNECT_SETUP_MAX_ATTEMPTS:
                logger.warning(
                    "Post-connect setup timed out after %ds on attempt %d/%d; retrying once",
                    POST_CONNECT_SETUP_TIMEOUT_SECONDS,
                    attempt,
                    POST_CONNECT_SETUP_MAX_ATTEMPTS,
                )
                continue

            logger.error(
                "Post-connect setup timed out after %ds on %d attempts. Initial radio offload "
                "took too long; something is probably wrong.",
                POST_CONNECT_SETUP_TIMEOUT_SECONDS,
                POST_CONNECT_SETUP_MAX_ATTEMPTS,
            )
            broadcast_error(
                "Radio startup appears stuck",
                "Initial radio offload took too long. Reboot the radio and restart the server.",
            )
            raise RuntimeError("Post-connect setup timed out") from exc

    if not radio_manager.connection_desired:
        if radio_manager.is_connected:
            await radio_manager.disconnect()
        return False

    radio_manager._last_connected = True
    if broadcast_on_success:
        broadcast_health(True, radio_manager.connection_info)
    return True


async def reconnect_and_prepare_radio(
    radio_manager,
    *,
    broadcast_on_success: bool = True,
) -> bool:
    """Reconnect the transport, then run post-connect setup before reporting healthy."""
    connected = await radio_manager.reconnect(broadcast_on_success=False)
    if not connected:
        return False

    return await prepare_connected_radio(radio_manager, broadcast_on_success=broadcast_on_success)


async def connection_monitor_loop(radio_manager) -> None:
    """Monitor radio health and keep transport/setup state converged."""
    from app.websocket import broadcast_health

    check_interval_seconds = 5
    unresponsive_threshold = 3
    consecutive_setup_failures = 0

    while True:
        try:
            await asyncio.sleep(check_interval_seconds)

            current_connected = radio_manager.is_connected
            connection_desired = radio_manager.connection_desired

            if radio_manager._last_connected and not current_connected:
                logger.warning("Radio connection lost, broadcasting status change")
                broadcast_health(False, radio_manager.connection_info)
                radio_manager._last_connected = False
                consecutive_setup_failures = 0

            if not connection_desired:
                if current_connected:
                    logger.info("Radio connection paused by operator; disconnecting transport")
                    await radio_manager.disconnect()
                consecutive_setup_failures = 0
                continue

            if not current_connected:
                if not radio_manager.is_reconnecting and await reconnect_and_prepare_radio(
                    radio_manager,
                    broadcast_on_success=True,
                ):
                    consecutive_setup_failures = 0

            elif not radio_manager._last_connected and current_connected:
                logger.info("Radio connection restored")
                await prepare_connected_radio(radio_manager, broadcast_on_success=True)
                consecutive_setup_failures = 0

            elif (
                current_connected
                and not radio_manager.is_setup_complete
                and not radio_manager.is_setup_in_progress
            ):
                logger.info("Retrying post-connect setup...")
                await prepare_connected_radio(radio_manager, broadcast_on_success=True)
                consecutive_setup_failures = 0

        except asyncio.CancelledError:
            break
        except Exception as e:
            consecutive_setup_failures += 1
            if consecutive_setup_failures == unresponsive_threshold:
                logger.error(
                    "Post-connect setup has failed %d times in a row. "
                    "The radio port appears open but the radio is not "
                    "responding to commands. Common causes: another "
                    "process has the serial port open (check for other "
                    "Othex Mesh instances, serial monitors, etc.), the "
                    "firmware is in repeater mode (not client), or the "
                    "radio needs a power cycle. Will keep retrying.",
                    consecutive_setup_failures,
                )
            elif consecutive_setup_failures < unresponsive_threshold:
                logger.exception("Error in connection monitor, continuing: %s", e)
