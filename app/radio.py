import asyncio
import glob
import logging
import os
import platform
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path

from fastapi import HTTPException
from meshcore import MeshCore as LibraryMeshCore
from serial.serialutil import SerialException

from app.config import settings
from app.keystore import clear_keys
from app.othex import teardown
from app.othex.channel_slots import keep_given_keys
from app.othex.gate import ListeningMeshCore as MeshCore  # Othex: see hand_over there
from app.othex.queue_tap import queue_tap, reads_by_itself

logger = logging.getLogger(__name__)

keep_given_keys()  # Othex: a "#..." channel may have a key of its own
teardown.note_asks()  # Othex: a disconnect waits for a message already asked for
MAX_FRONTEND_RECONNECT_ERROR_BROADCASTS = 3
_SERIAL_PORT_ERROR_RE = re.compile(r"could not open port (?P<port>.+?):")


class RadioOperationError(RuntimeError):
    """Base class for shared radio operation lock errors."""


class RadioOperationBusyError(RadioOperationError):
    """Raised when a non-blocking radio operation cannot acquire the lock."""


class RadioDisconnectedError(RadioOperationError):
    """Raised when the radio disconnects between pre-check and lock acquisition."""


def detect_serial_devices() -> list[str]:
    """Detect available serial devices based on platform."""
    devices: list[str] = []
    system = platform.system()

    if system == "Windows":
        # Othex: Windows names serial ports COM1, COM2 and so on; pyserial lists them.
        from serial.tools import list_ports

        devices.extend(sorted(port.device for port in list_ports.comports()))
        return devices

    if system == "Darwin":
        # macOS: Use /dev/cu.* devices (callout devices, preferred over tty.*)
        patterns = [
            "/dev/cu.usb*",
            "/dev/cu.wchusbserial*",
            "/dev/cu.SLAB_USBtoUART*",
        ]
        for pattern in patterns:
            devices.extend(glob.glob(pattern))
        devices.sort()
    else:
        # Linux: Prefer /dev/serial/by-id/ for persistent naming
        by_id_path = Path("/dev/serial/by-id")
        if by_id_path.is_dir():
            devices.extend(str(p) for p in by_id_path.iterdir())

        # Also check /dev/ttyACM* and /dev/ttyUSB* as fallback
        resolved_paths = set()
        for dev in devices:
            try:
                resolved_paths.add(str(Path(dev).resolve()))
            except OSError:
                pass

        for pattern in ["/dev/ttyACM*", "/dev/ttyUSB*"]:
            for dev in glob.glob(pattern):
                try:
                    if str(Path(dev).resolve()) not in resolved_paths:
                        devices.append(dev)
                except OSError:
                    devices.append(dev)

        devices.sort()

    return devices


def _extract_serial_port_from_error(exc: Exception) -> str | None:
    """Best-effort extraction of a serial port path from a pyserial error."""
    message = str(exc)
    match = _SERIAL_PORT_ERROR_RE.search(message)
    if match:
        return match.group("port")
    return None


NOT_TRIED = " Not tried, in My radios: "  # Othex


class RadioSilentError(ConnectionError):
    """Othex: the port or address could be opened, but no radio answered there."""

    def __init__(self) -> None:
        super().__init__("The radio did not answer.")


def _answered(mc: LibraryMeshCore | None) -> LibraryMeshCore:
    """Othex: the library gives no radio, and no error either, when none answered."""
    if mc is None:
        raise RadioSilentError
    return mc


def _format_reconnect_failure(exc: Exception) -> tuple[str, str, bool]:
    """Return log message, frontend detail, and whether to log a traceback."""
    if settings.connection_type == "serial":
        if isinstance(exc, RuntimeError) and str(exc).startswith("No MeshCore radio found"):
            message = (
                "Could not find a MeshCore radio on any serial port. "
                "Did the radio get disconnected or change serial ports?"
            )
            _, not_tried, ports = str(exc).partition(NOT_TRIED)  # Othex
            message += not_tried + ports
            return (message, message, False)

        if isinstance(exc, SerialException):
            port = settings.serial_port or _extract_serial_port_from_error(exc) or "the serial port"
            message = (
                f"Could not connect to serial port {port}. "
                "Did the radio get disconnected or change serial ports?"
            )
            return (message, message, False)

    return (f"Reconnection failed: {exc}", str(exc), not isinstance(exc, RadioSilentError))


async def test_serial_device(port: str, baudrate: int, timeout: float = 3.0) -> bool:
    """Test if a MeshCore radio responds on the given serial port."""
    mc = None
    try:
        logger.debug("Testing serial device %s", port)
        async with asyncio.timeout(timeout):  # Othex: in this task, so nothing runs on for it
            mc = await MeshCore.create_serial(port=port, baudrate=baudrate)

        # Check if we got valid self_info (indicates successful communication)
        if mc is not None and mc.is_connected and mc.self_info:
            logger.debug("Device %s responded with valid self_info", port)
            return True

        return False
    except TimeoutError:
        logger.debug("Device %s timed out", port)
        return False
    except Exception as e:
        logger.debug("Device %s failed: %s", port, e)
        return False
    finally:
        if mc is not None:
            try:
                await teardown.disconnect(mc)  # Othex
            except Exception:
                pass


def same_serial_port(a: str, b: str) -> bool:
    """Othex: a port has several names (/dev/serial/by-id/... is a link to /dev/ttyUSB0)."""
    return _port_key(a) == _port_key(b)


def _port_key(port: str) -> str:
    try:
        return os.path.normcase(os.path.realpath(port.strip()))
    except (OSError, ValueError):  # no path at all, like one with a null character
        return port.strip()


async def find_radio_port(
    baudrate: int, take: Callable[[str], Awaitable[bool]] | None = None
) -> str | None:
    """Find the first serial port with a responding MeshCore radio. Othex: ``take`` is asked
    right before a port is opened; False leaves it alone (another radio's in the profile)."""
    devices = detect_serial_devices()

    if not devices:
        logger.warning("No serial devices found")
        return None

    logger.info("Found %d serial device(s), testing for MeshCore radio...", len(devices))

    for device in devices:
        if take is not None and not await take(device):
            continue
        if await test_serial_device(device, baudrate):
            logger.info("Found MeshCore radio at %s", device)
            return device

    logger.warning("No MeshCore radio found on any serial device")
    return None


class RadioManager:
    """Manages the MeshCore radio connection."""

    def __init__(self):
        self._meshcore: LibraryMeshCore | None = None
        self._connection_info: str | None = None
        # Othex: in use now, found or set, or being tried in the search for the radio
        self.othex_serial_port: str | None = None
        self._connection_desired: bool = True
        self._reconnect_task: asyncio.Task | None = None
        self._last_connected: bool = False
        self._reconnect_lock: asyncio.Lock | None = None
        self._operation_lock: asyncio.Lock | None = None
        self._setup_lock: asyncio.Lock | None = None
        self._setup_in_progress: bool = False
        self._setup_complete: bool = False
        self._frontend_reconnect_error_broadcasts: int = 0
        self.device_info_loaded: bool = False
        self.max_contacts: int | None = None
        self.device_model: str | None = None
        self.firmware_build: str | None = None
        self.firmware_version: str | None = None
        # Companion protocol version (FIRMWARE_VER_CODE). Gates version-dependent
        # host commands such as the mode-1 unscoped flood-scope frame (ver 12+).
        self.firmware_ver_code: int | None = None
        self.max_channels: int = 40
        self.path_hash_mode: int = 0
        self.path_hash_mode_supported: bool = False
        self._channel_slot_by_key: OrderedDict[str, int] = OrderedDict()
        # Othex: every slot was read since the connect, so an empty map means empty slots
        self.channel_slots_read = False
        self._channel_key_by_slot: dict[int, str] = {}
        self._pending_message_channel_key_by_slot: dict[int, str] = {}
        # Othex: slots the radio denied having; that may be a mistake, so no send gets one
        self.othex_denied_slots: set[int] = set()
        # Othex: why queued messages stay on the radio until the next connect
        # (a channel slot could not be read, or a queued message could not be stored).
        self.othex_queue_halted: str | None = None
        self.othex_closing = False  # Othex: the app stops; no new message is asked for

    def othex_auto_fetch_held(self) -> bool:
        """Othex: True when nothing may start the library's queue reader (get_msg)."""
        return (
            bool(settings.skip_post_connect_sync)
            or self.othex_queue_halted is not None
            or self.othex_closing
        )

    async def _acquire_operation_lock(
        self,
        name: str,
        *,
        blocking: bool,
    ) -> None:
        """Acquire the shared radio operation lock."""

        if self._operation_lock is None:
            self._operation_lock = asyncio.Lock()

        if not blocking:
            if self._operation_lock.locked():
                raise RadioOperationBusyError(f"Radio is busy (operation: {name})")
            # In single-threaded asyncio the lock cannot be acquired between the
            # check above and the await below (no other coroutine runs until we
            # yield). The await returns immediately for an uncontested lock.
            await self._operation_lock.acquire()
        else:
            await self._operation_lock.acquire()

        logger.debug("Acquired radio operation lock (%s)", name)

    def _release_operation_lock(self, name: str) -> None:
        """Release the shared radio operation lock."""
        if self._operation_lock and self._operation_lock.locked():
            self._operation_lock.release()
            logger.debug("Released radio operation lock (%s)", name)
        else:
            logger.error("Attempted to release unlocked radio operation lock (%s)", name)

    def _reset_connected_runtime_state(self) -> None:
        """Clear cached runtime state after a transport teardown completes."""
        self.othex_serial_port = None  # Othex
        self._setup_complete = False
        self.device_info_loaded = False
        self.max_contacts = None
        self.device_model = None
        self.firmware_build = None
        self.firmware_version = None
        self.firmware_ver_code = None
        self.max_channels = 40
        self.path_hash_mode = 0
        self.path_hash_mode_supported = False
        self.reset_channel_send_cache()
        self.clear_pending_message_channel_slots()
        self.othex_queue_halted = None  # Othex
        self.othex_denied_slots.clear()  # Othex

    @asynccontextmanager
    async def radio_operation(
        self,
        name: str,
        *,
        pause_polling: bool = False,
        suspend_auto_fetch: bool = False,
        blocking: bool = True,
    ):
        """Acquire shared radio lock and optionally pause polling / auto-fetch.

        After acquiring the lock, resolves the current MeshCore instance and
        yields it.  Callers get a fresh reference via ``async with ... as mc:``,
        avoiding stale-reference bugs when a reconnect swaps ``_meshcore``
        between the pre-check and the lock acquisition.

        Args:
            name: Human-readable operation name for logs/errors.
            pause_polling: Pause fallback message polling while held.
            suspend_auto_fetch: Stop MeshCore auto message fetching while held.
            blocking: If False, fail immediately when lock is held.

        Raises:
            RadioDisconnectedError: If the radio disconnected before the lock
                was acquired (``_meshcore`` is ``None``).
        """
        await self._acquire_operation_lock(name, blocking=blocking)

        mc = self._meshcore
        if mc is None:
            self._release_operation_lock(name)
            raise RadioDisconnectedError("Radio disconnected")

        poll_context = nullcontext()
        if pause_polling:
            from app.radio_sync import pause_polling as pause_polling_context

            poll_context = pause_polling_context()

        auto_fetch_paused = False
        was_reading = False

        try:
            async with poll_context:
                if suspend_auto_fetch:
                    was_reading = reads_by_itself(mc)
                    await mc.stop_auto_message_fetching()
                    auto_fetch_paused = True
                yield mc
        finally:
            try:
                # Othex: never (re)start the queue reader when it is held, or while the
                # queue kept from before the connect is still being read, or before the
                # start-up is through (it starts the reader itself, after the queue). One
                # that was on already goes on: a start-up that stopped half way has it, too.
                if (
                    auto_fetch_paused
                    and (self._setup_complete or was_reading)
                    and not self.othex_auto_fetch_held()
                    and queue_tap(mc) is None
                ):
                    try:
                        await mc.start_auto_message_fetching()
                    except Exception as e:
                        logger.warning("Failed to restart auto message fetching (%s): %s", name, e)
            finally:
                self._release_operation_lock(name)

    async def post_connect_setup(self) -> None:
        """Run shared post-connection orchestration after transport setup succeeds."""
        from app.services.radio_lifecycle import run_post_connect_setup

        await run_post_connect_setup(self)

    def reset_channel_send_cache(self) -> None:
        """Forget any session-local channel-slot reuse state."""
        self.channel_slots_read = False
        self._channel_slot_by_key.clear()
        self._channel_key_by_slot.clear()

    def remember_pending_message_channel_slot(self, channel_key: str, slot: int) -> None:
        """Remember a channel key for later queued-message recovery."""
        self._pending_message_channel_key_by_slot[slot] = channel_key.upper()

    def get_pending_message_channel_key(self, slot: int) -> str | None:
        """Return the last remembered channel key for a radio slot."""
        return self._pending_message_channel_key_by_slot.get(slot)

    def pending_message_channel_slots(self) -> dict[int, str]:
        """Othex: the remembered slot map (slot -> channel key)."""
        return dict(self._pending_message_channel_key_by_slot)

    def clear_pending_message_channel_slots(self) -> None:
        """Drop any queued-message recovery slot metadata."""
        self._pending_message_channel_key_by_slot.clear()

    def channel_slot_reuse_enabled(self) -> bool:
        """Return whether this transport can safely reuse cached channel slots."""
        from app.othex import readonly as othex_readonly

        # Othex: a read-only or protected radio never writes a slot, so the slots read
        # from the radio are the only ones it can send on (re-read on mismatch).
        if othex_readonly.listen_sync_enabled():
            return True
        if settings.force_channel_slot_reconfigure:
            return False
        if self._connection_info:
            return not self._connection_info.startswith("TCP:")
        return settings.connection_type != "tcp"

    def get_channel_send_cache_capacity(self) -> int:
        """Return the app-managed channel cache capacity for the current session."""
        try:
            return max(1, int(self.max_channels))
        except (TypeError, ValueError):
            return 1

    def get_cached_channel_slot(self, channel_key: str) -> int | None:
        """Return the cached radio slot for a channel key, if present."""
        return self._channel_slot_by_key.get(channel_key.upper())

    def plan_channel_send_slot(
        self,
        channel_key: str,
        *,
        preferred_slot: int = 0,
    ) -> tuple[int, bool, str | None]:
        """Choose a radio slot for a channel send.

        Returns `(slot, needs_configure, evicted_channel_key)`.
        """
        from app.othex import readonly as othex_readonly

        tap = queue_tap(self._meshcore)
        if tap is not None and not othex_readonly.listen_sync_enabled():
            return self._othex_slot_beside_queue(tap, channel_key.upper())

        # Othex: a slot the radio denied may hold a channel all the same
        capacity = self.get_channel_send_cache_capacity()
        kept = {slot for slot in self.othex_denied_slots if slot < capacity}
        if len(kept) >= capacity:
            raise HTTPException(status_code=503, detail="The radio says it has no channel slots.")

        if not self.channel_slot_reuse_enabled():
            if preferred_slot in kept:
                return min(set(range(capacity)) - kept), True, None
            return preferred_slot, True, None

        normalized_key = channel_key.upper()
        cached_slot = self._channel_slot_by_key.get(normalized_key)
        if cached_slot is not None:
            return cached_slot, False, None

        if len(self._channel_slot_by_key) < capacity - len(kept):
            slot = self._find_first_free_channel_slot(capacity, preferred_slot)
            return slot, True, None

        evicted_key, slot = next(iter(self._channel_slot_by_key.items()))
        return slot, True, evicted_key

    def othex_free_slot_beside_queue(self, tap, key: str) -> int | None:
        """Othex: the slot ``_othex_slot_beside_queue`` gives to a channel that has none."""
        if any(held == key and self._othex_may_send_on(tap, i) for i, held in tap.slots.items()):
            return None
        for slot in range(self.get_channel_send_cache_capacity()):
            if slot not in tap.slots and slot not in self.othex_denied_slots:
                return slot
        return None

    def _othex_may_send_on(self, tap, slot: int) -> bool:
        doubt = tap.recalled_slots if tap.in_doubt else ()
        return slot not in doubt and slot not in self.othex_denied_slots

    def _othex_slot_beside_queue(self, tap, key: str) -> tuple[int, bool, str | None]:
        """Othex: a slot for a send while messages the radio kept are still being read.

        Those name their channel by slot only, so a slot that held a channel at connect
        (or could not be read) is not given to another one, and neither is a slot a send
        was given since: answers to it are queued too. One in doubt is given to none: what
        waits for it would look like that channel's at the next connect. An empty one may
        still be named by an older message: see ``channel_slots.filled``."""
        for slot, held in tap.slots.items():
            if held == key and self._othex_may_send_on(tap, slot):
                return slot, True, None
        if (slot := self.othex_free_slot_beside_queue(tap, key)) is not None:
            tap.slots[slot] = key
            if not tap.read_before:
                tap.filled.add(slot)
            return slot, True, None
        raise HTTPException(
            status_code=503,
            detail="Messages the radio kept are not read out yet, and all its channel "
            "slots are in use. Try again once they are.",
        )

    def note_channel_slot_loaded(self, channel_key: str, slot: int) -> None:
        """Record that a channel is now resident in the given radio slot."""
        if not self.channel_slot_reuse_enabled():
            return

        normalized_key = channel_key.upper()
        previous_slot = self._channel_slot_by_key.pop(normalized_key, None)
        if previous_slot is not None and previous_slot != slot:
            self._channel_key_by_slot.pop(previous_slot, None)

        displaced_key = self._channel_key_by_slot.get(slot)
        if displaced_key is not None and displaced_key != normalized_key:
            self._channel_slot_by_key.pop(displaced_key, None)

        self._channel_key_by_slot[slot] = normalized_key
        self._channel_slot_by_key[normalized_key] = slot

    def note_channel_slot_used(self, channel_key: str) -> None:
        """Refresh LRU order for a previously loaded channel slot."""
        if not self.channel_slot_reuse_enabled():
            return

        normalized_key = channel_key.upper()
        slot = self._channel_slot_by_key.get(normalized_key)
        if slot is None:
            return
        self._channel_slot_by_key.move_to_end(normalized_key)
        self._channel_key_by_slot[slot] = normalized_key

    def invalidate_cached_channel_slot(self, channel_key: str) -> None:
        """Drop any cached slot assignment for a channel key."""
        normalized_key = channel_key.upper()
        slot = self._channel_slot_by_key.pop(normalized_key, None)
        if slot is None:
            return
        if self._channel_key_by_slot.get(slot) == normalized_key:
            self._channel_key_by_slot.pop(slot, None)

    def get_channel_send_cache_snapshot(self) -> list[tuple[str, int]]:
        """Return the current channel send cache contents in LRU order."""
        return list(self._channel_slot_by_key.items())

    def _find_first_free_channel_slot(self, capacity: int, preferred_slot: int) -> int:
        """Pick the first unclaimed app-managed slot, preferring the requested slot."""
        taken = self.othex_denied_slots.union(self._channel_key_by_slot)  # Othex
        if preferred_slot < capacity and preferred_slot not in taken:
            return preferred_slot

        for slot in range(capacity):
            if slot not in taken:
                return slot

        return preferred_slot

    @property
    def meshcore(self) -> LibraryMeshCore | None:
        return self._meshcore

    @property
    def connection_info(self) -> str | None:
        return self._connection_info

    @property
    def is_connected(self) -> bool:
        return self._meshcore is not None and self._meshcore.is_connected

    @property
    def is_reconnecting(self) -> bool:
        return self._reconnect_lock is not None and self._reconnect_lock.locked()

    @property
    def is_setup_in_progress(self) -> bool:
        return self._setup_in_progress

    @property
    def is_setup_complete(self) -> bool:
        return self._setup_complete

    @property
    def connection_desired(self) -> bool:
        return self._connection_desired

    def resume_connection(self) -> None:
        """Allow connection monitor and manual reconnects to establish transport again."""
        self._connection_desired = True

    async def pause_connection(self) -> None:
        """Stop automatic reconnect attempts and tear down any current transport."""
        self._connection_desired = False
        self._last_connected = False
        await self.disconnect()

    def _reset_reconnect_error_broadcasts(self) -> None:
        self._frontend_reconnect_error_broadcasts = 0

    def _broadcast_reconnect_error_if_needed(self, details: str) -> None:
        from app.websocket import broadcast_error

        self._frontend_reconnect_error_broadcasts += 1
        if self._frontend_reconnect_error_broadcasts > MAX_FRONTEND_RECONNECT_ERROR_BROADCASTS:
            return

        if self._frontend_reconnect_error_broadcasts == MAX_FRONTEND_RECONNECT_ERROR_BROADCASTS:
            details = f"{details} Further reconnect failures will be logged only until a connection succeeds."

        broadcast_error("Reconnection failed", details)

    async def _disable_meshcore_auto_reconnect(self, mc: LibraryMeshCore) -> None:
        """Disable library-managed reconnects so manual teardown fully releases transport."""
        connection_manager = getattr(mc, "connection_manager", None)
        if connection_manager is None:
            return

        if hasattr(connection_manager, "auto_reconnect"):
            connection_manager.auto_reconnect = False
            connection_manager.othex_auto_reconnect = False  # Othex: nor after ``link_held``

        reconnect_task = getattr(connection_manager, "_reconnect_task", None)
        if reconnect_task is None or not isinstance(reconnect_task, asyncio.Task | asyncio.Future):
            return

        reconnect_task.cancel()
        try:
            await reconnect_task
        except asyncio.CancelledError:
            pass
        finally:
            connection_manager._reconnect_task = None

    async def connect(self) -> None:
        """Connect to the radio using the configured transport."""
        if self._meshcore is not None:
            await self.disconnect()

        connection_type = settings.connection_type
        if connection_type == "tcp":
            await self._connect_tcp()
        elif connection_type == "ble":
            await self._connect_ble()
        else:
            await self._connect_serial()

    async def _connect_serial(self) -> None:
        """Connect to the radio over serial."""
        try:
            await self._othex_open_serial()
        except BaseException:
            self.othex_serial_port = None  # free for another radio again
            raise

    async def _othex_open_serial(self) -> None:
        port = settings.serial_port

        # Auto-detect if no port specified
        if not port:
            logger.info("No serial port specified, auto-detecting...")
            # Othex: the ports of the other radios in the profile are theirs
            from app.othex import radios

            theirs: list[str] = []

            async def take(device: str) -> bool:
                if await radios.manager.take_port(device, self):
                    return True
                theirs.append(device)
                return False

            port = await find_radio_port(settings.serial_baudrate, take)
            if not port:
                raise RuntimeError(
                    "No MeshCore radio found. Please specify MESHCORE_SERIAL_PORT."
                    + (f"{NOT_TRIED}{', '.join(theirs)}." if theirs else "")
                )

        logger.debug(
            "Connecting to radio at %s (baud %d)",
            port,
            settings.serial_baudrate,
        )
        self.othex_serial_port = port
        mc = await MeshCore.create_serial(
            port=port,
            baudrate=settings.serial_baudrate,
            # Othex: the library would restore a dropped link by itself on the same
            # object, and nobody would notice that the radio was away or is another one.
            # connection_monitor_loop connects anew instead, with the whole setup.
            auto_reconnect=False,
        )
        self._meshcore = _answered(mc)
        self._connection_info = f"Serial: {port}"
        self._last_connected = True
        self._setup_complete = False
        logger.debug("Serial connection established")

    async def _connect_tcp(self) -> None:
        """Connect to the radio over TCP."""
        host = settings.tcp_host
        port = settings.tcp_port

        logger.debug("Connecting to radio at %s:%d (TCP)", host, port)
        mc = await MeshCore.create_tcp(
            host=host,
            port=port,
            auto_reconnect=False,  # Othex: see _connect_serial
        )
        self._meshcore = _answered(mc)
        self._connection_info = f"TCP: {host}:{port}"
        self._last_connected = True
        self._setup_complete = False
        logger.debug("TCP connection established")

    async def _connect_ble(self) -> None:
        """Connect to the radio over BLE."""
        address = settings.ble_address
        pin = settings.ble_pin

        logger.debug("Connecting to radio at %s (BLE)", address)
        mc = await MeshCore.create_ble(
            address=address,
            pin=pin,
            auto_reconnect=False,  # Othex: see _connect_serial
        )
        self._meshcore = _answered(mc)
        self._connection_info = f"BLE: {address}"
        self._last_connected = True
        self._setup_complete = False
        logger.debug("BLE connection established")

    async def disconnect(self) -> None:
        """Disconnect from the radio."""
        from app.radio_sync import stop_background_contact_reconciliation

        clear_keys()
        self._reset_reconnect_error_broadcasts()
        if self._meshcore is None:
            return

        await stop_background_contact_reconciliation()
        await self._acquire_operation_lock("disconnect", blocking=True)
        try:
            clear_keys()  # Othex: a set-up that was still running may have read the key meanwhile
            mc = self._meshcore
            if mc is None:
                return

            logger.debug("Disconnecting from radio")
            await self._disable_meshcore_auto_reconnect(mc)
            try:
                await teardown.disconnect(mc)  # Othex
            finally:
                await self._disable_meshcore_auto_reconnect(mc)

            if self._meshcore is mc:
                self._meshcore = None
            self._reset_connected_runtime_state()
            logger.debug("Radio disconnected")
        finally:
            self._release_operation_lock("disconnect")

    async def reconnect(self, *, broadcast_on_success: bool = True) -> bool:
        """Attempt to reconnect to the radio.

        Returns True if reconnection was successful, False otherwise.
        Uses a lock to prevent concurrent reconnection attempts.
        """
        from app.websocket import broadcast_health

        # Lazily initialize lock (can't create in __init__ before event loop exists)
        if self._reconnect_lock is None:
            self._reconnect_lock = asyncio.Lock()

        async with self._reconnect_lock:
            if not self._connection_desired:
                logger.info("Reconnect skipped because connection is paused by operator")
                return False

            # If we became connected while waiting for the lock (another
            # reconnect succeeded ahead of us), skip the redundant attempt.
            if self.is_connected:
                logger.debug("Already connected after acquiring lock, skipping reconnect")
                return True

            logger.info("Attempting to reconnect to radio...")

            try:
                # Disconnect if we have a stale connection
                if self._meshcore is not None:
                    try:
                        await self.disconnect()
                    except Exception:
                        pass

                # Try to connect (will auto-detect if no port specified)
                await self.connect()

                if not self._connection_desired:
                    logger.info("Reconnect completed after pause request; disconnecting transport")
                    await self.disconnect()
                    return False

                if self.is_connected:
                    logger.info("Radio reconnected successfully at %s", self._connection_info)
                    self._reset_reconnect_error_broadcasts()
                    if broadcast_on_success:
                        broadcast_health(True, self._connection_info)
                    return True
                else:
                    logger.warning("Reconnection failed: not connected after connect()")
                    return False

            except Exception as e:
                log_message, frontend_detail, include_traceback = _format_reconnect_failure(e)
                logger.warning(log_message, exc_info=include_traceback)
                self._broadcast_reconnect_error_if_needed(frontend_detail)
                return False

    async def start_connection_monitor(self) -> None:
        """Start background task to monitor connection and auto-reconnect."""
        from app.services.radio_lifecycle import connection_monitor_loop

        if self._reconnect_task is not None:
            return

        self._reconnect_task = asyncio.create_task(connection_monitor_loop(self))
        logger.info("Radio connection monitor started")

    async def stop_connection_monitor(self) -> None:
        """Stop the connection monitor task."""
        if self._reconnect_task is not None:
            self._reconnect_task.cancel()
            try:
                await self._reconnect_task
            except asyncio.CancelledError:
                pass
            self._reconnect_task = None
            logger.info("Radio connection monitor stopped")


radio_manager = RadioManager()
