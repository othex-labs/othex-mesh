"""Othex multi-radio profiles: extra (secondary) radios feeding one archive.

Design
------
* One database is one profile. The core app's own radio connection
  (``app.radio.radio_manager``) stays the PRIMARY radio and is not touched.
* Every extra radio is a :class:`SecondaryLink`: its own meshcore ``MeshCore``
  over TCP (a radio link) or serial, with its own reconnect loop.
* Packets a secondary hears go through the core app's packet processor, so channel
  messages dedup exactly like repeats heard by the primary (payload hash for the
  raw packet, then type + channel + text + sender time for the message row).
  Each radio that heard a message gets a row in ``othex_message_heard`` with its
  path, SNR and RSSI.
* DMs: every radio has its own keypair. The core app's packet processor only holds
  the primary's private key, so a secondary's own DMs come from its firmware
  (``CONTACT_MSG_RECV``) through the core app's DM ingest, tagged ``received`` for
  that radio ("via radio X"). Secondaries never export their private key.
* Contact routes are per radio (``othex_radio_contacts``). A secondary never
  writes routes into the core app's ``contacts`` table, so the primary's learned
  routes are not overwritten; it only adds contacts the profile does not know.
* Sending reuses the core app's send services with :class:`SecondaryRuntime`, a
  small stand-in for the core app's RadioManager bound to one secondary.
* The read-only guard (``app.othex.readonly``) wraps meshcore's command choke
  point at class level, so it covers every secondary as well.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import HTTPException

from app.othex import onair
from app.othex import radio_store as store
from app.othex.gate import ListeningMeshCore, hand_over, held_until
from app.othex.queue_tap import open_tap, queue_tap

logger = logging.getLogger(__name__)

STATUS_EVENT = "othex_radio"
HEARD_EVENT = "othex_heard"  # a heard-by / sent row was stored for a message
ROUTES_EVENT = "othex_routes"
CONNECT_TIMEOUT = 15.0
BACKOFF_BASE = 2.0
BACKOFF_MAX = 60.0
LIVENESS_POLL = 5.0
BATTERY_READ_EVERY = 300.0
LAST_SEEN_WRITE_EVERY = 30
DRAIN_LIMIT = 500
SLOT_READ_TRIES = 2  # a failed channel-slot read is retried once
SLOT_MISSES_STOP = 3  # this many unreadable slots in a row: leave the rest unknown
SLOT_NOT_FOUND = 2  # firmware error code for a channel index past its last slot
SLOT_PROBE_MAX = 64  # slot count not reported: read until the radio says "no such slot"
CHANNEL_SECRET_LEN = 16
SERIAL_BAUD = 115200
SCOPE_APPLY_TIMEOUT = 5.0

PUBLIC_KEY = re.compile(r"[0-9a-fA-F]{64}")

READ_ONLY_SERIAL_REFUSED = (
    "Read-only mode: this serial port cannot be opened without the reset lines; "
    "use the radio link for serial in read-only mode"
)
SERIAL_GUARD_MISSING = (
    "Read-only mode: the safe serial opener is not installed, so this serial radio "
    "is not opened (it could reset the radio); use the radio link instead"
)


def _set_up(rt: Any) -> bool:
    """The main radio is connected and its start-up went through (as /api/health says).
    After a failed one the app tries again; until then it is still starting."""
    return (
        bool(getattr(rt, "is_connected", False))
        and not bool(getattr(rt, "is_setup_in_progress", False))
        and bool(getattr(rt, "is_setup_complete", True))
    )


def _now() -> int:
    return int(time.time())


# ====================================================================== serial without reset

_serial_guard_installed = False


def install_serial_no_reset() -> None:
    """Read-only mode: open serial radios with DTR and RTS low, so opening never resets.

    meshcore's ``SerialConnection`` opens the port with pyserial's defaults (both
    control lines raised) and lowers RTS only afterwards, which resets many ESP32
    boards. This wraps ``SerialConnection.connect`` at class level, so it covers the
    main radio, the core app's serial auto-detect probe and every extra radio. Writable
    mode keeps the core app's behaviour. Idempotent.
    """
    global _serial_guard_installed
    if _serial_guard_installed:
        return
    from meshcore.serial_cx import SerialConnection

    original = SerialConnection.connect

    async def let_go(cx, opening: asyncio.Future) -> None:
        # A thread opens the port, and that cannot be stopped: only an open port can be
        # closed, and until then no other radio may have it.
        while cx.transport is None and not opening.done():
            await asyncio.sleep(0.01)
        opening.cancel()
        await asyncio.gather(opening, return_exceptions=True)

    async def connect(self, timeout: float = 10.0):
        from app.othex import readonly, teardown

        way = _connect_serial_no_reset if readonly.listen_sync_enabled() else original
        opening = asyncio.ensure_future(way(self, timeout))
        try:
            return await asyncio.shield(opening)
        except asyncio.CancelledError:
            await teardown.to_the_end(let_go(self, opening))
            raise

    connect.__othex_no_reset__ = True  # type: ignore[attr-defined]
    SerialConnection.connect = connect
    _serial_guard_installed = True


def serial_guard_active() -> bool:
    """True when serial radios open through the no-reset opener in read-only modes."""
    try:
        from meshcore.serial_cx import SerialConnection
    except ImportError:
        return False
    return _serial_guard_installed and bool(
        getattr(SerialConnection.connect, "__othex_no_reset__", False)
    )


async def _connect_serial_no_reset(cx, timeout: float = 10.0):
    """Open ``cx.port`` like the radio link does: an unopened Serial, lines low, then open."""
    try:
        import serial  # pyserial
        from serial_asyncio_fast import connection_for_serial

        protocol_cls = cx.MCSerialClientProtocol
        connected = cx._connected_event
    except (ImportError, AttributeError) as exc:
        logger.warning("%s (%s)", READ_ONLY_SERIAL_REFUSED, exc)
        raise ConnectionError(READ_ONLY_SERIAL_REFUSED) from exc
    if not isinstance(cx.port, str) or "://" in cx.port:
        logger.warning("%s: %s", READ_ONLY_SERIAL_REFUSED, cx.port)
        raise ConnectionError(READ_ONLY_SERIAL_REFUSED)

    def _open():
        ser = serial.Serial()
        ser.port = cx.port
        ser.baudrate = cx.baudrate
        ser.dtr = False  # set before open(): on ESP32 boards a raised line resets the radio
        ser.rts = False
        ser.open()
        return ser

    connected.clear()
    loop = asyncio.get_running_loop()
    ser = await loop.run_in_executor(None, _open)
    try:
        await connection_for_serial(loop, lambda: protocol_cls(cx), ser)
        await asyncio.wait_for(connected.wait(), timeout=timeout)
    except BaseException:
        transport = getattr(cx, "transport", None)
        with contextlib.suppress(Exception):
            if transport is not None:
                transport.close()
            else:
                ser.close()
        raise
    logger.info("Serial %s opened without touching DTR/RTS (read-only)", cx.port)
    return cx.port


def _broadcast(data: dict) -> None:
    try:
        from app.websocket import broadcast_event

        broadcast_event(STATUS_EVENT, data)
    except Exception:  # no loop / no clients: status is also served over HTTP
        logger.debug("radio status broadcast skipped", exc_info=True)


@asynccontextmanager
async def telling_a_new_name(mc: Any):
    """When the main radio has another name afterwards, also after an error, every open page
    reads the list again: the message box counts the name (extra radios: ``keep_identity``)."""

    def name() -> Any:
        info = getattr(mc, "self_info", None)
        return info.get("name") if isinstance(info, dict) else None

    before = name()
    try:
        yield
    finally:
        if name() != before:
            try:
                await manager._refresh_primary_identity()
                if manager.primary_id is not None:
                    _broadcast(await manager.status_of(manager.primary_id))
            except Exception as exc:  # the change itself is done
                logger.warning("New radio name not told to the open pages: %s", type(exc).__name__)


def _link_facts(link: Any) -> dict:
    """Othex card facts for an extra radio: start-up progress, device, battery, slots."""
    if link is None:
        return {"ready": False, "sync": None}
    starting = bool(link.online and not link.ready)
    sync = None
    if starting and link.sync_stage:
        sync = {"stage": link.sync_stage, "done": link.sync_done, "total": link.sync_total}
    dev = link.device or {}
    return {
        "ready": bool(link.ready),
        "sync": sync,
        "model": dev.get("model"),
        "firmware": dev.get("firmware_version") or dev.get("firmware_build"),
        "battery_mv": link.battery_mv if link.online else None,
        "slots_used": len(link.key_by_slot) if link.ready else None,
        "slots_total": link.max_channels if link.online else None,
        "contacts_used": link.contacts_used if link.ready else None,
        "contacts_max": dev.get("max_contacts") if link.online else None,
    }


async def _primary_contacts_on_radio() -> int | None:
    """Contacts the main radio holds (from its last read; no radio access)."""
    try:
        from app.repository import contacts as contacts_repo

        async with contacts_repo.db.readonly() as conn:
            async with conn.execute("SELECT COUNT(*) FROM contacts WHERE on_radio = 1") as cur:
                row = await cur.fetchone()
        return int(row[0]) if row else None
    except Exception:
        return None


def _broadcast_heard(message_id: int) -> None:
    try:
        from app.websocket import broadcast_event

        broadcast_event(HEARD_EVENT, {"message_id": int(message_id)})
    except Exception:  # no loop / no clients: the chat asks again when it renders
        logger.debug("heard-by broadcast skipped", exc_info=True)


def routes_changed(public_key: str | None) -> None:
    """A radio learned or lost a way to this contact (None: maybe to any), so another one
    may be the best to send with now: open chats on Auto ask again."""
    try:
        from app.websocket import broadcast_event

        broadcast_event(ROUTES_EVENT, {"public_key": public_key.lower() if public_key else None})
    except Exception:  # no loop / no clients: asked again when the chat is opened
        logger.debug("routes broadcast skipped", exc_info=True)


async def note_identity(radio_id: int, pubkey: str | None, name: str | None, seen_at: int) -> None:
    """Which radio answers there. The ways another one knew are gone: open chats ask again."""
    if await store.set_identity(radio_id, pubkey, name, seen_at):
        routes_changed(None)
        _broadcast({"id": radio_id, "pubkey": pubkey})  # open pages read the list again


def default_changed(radio_id: int | None) -> None:
    """The default radio was saved: every page that follows it shows the new one."""
    _broadcast({"default_radio_id": radio_id})


async def record_heard(message_id: int, radio_id: int, kind: str = "heard", **fields: Any) -> bool:
    """Store a heard-by row; tell open chats so their "heard by" / "via" label refreshes."""
    inserted = await store.record_heard(message_id, radio_id, kind, **fields)
    if inserted:
        _broadcast_heard(message_id)
        if kind == "received":  # a DM that reached this radio: see contact_freshness
            await _dm_came_in(message_id)
    return inserted


async def _dm_came_in(message_id: int) -> None:
    from app.repository import MessageRepository

    try:
        message = await MessageRepository.get_by_id(message_id)
    except Exception:
        logger.debug("Contact of message %s not read", message_id, exc_info=True)
        return
    if message is not None and message.type == "PRIV":
        routes_changed(message.conversation_key)


def primary_connection() -> tuple[str, str | None, int | None]:
    """Transport, address and port of the core app's own radio from server settings."""
    from app.config import settings

    kind = settings.connection_type
    if kind == "tcp":
        return "tcp", settings.tcp_host, settings.tcp_port
    if kind == "ble":
        return "ble", settings.ble_address, None
    return "serial", settings.serial_port or None, None


def endpoint_of(row: dict) -> dict:
    """``row`` with the serial port the main radio is on when it was found, not set (or the
    one that is being tried right now)."""
    if not row.get("is_primary") or row.get("transport") != "serial" or row.get("address"):
        return row
    from app.radio import radio_manager

    return {**row, "address": radio_manager.othex_serial_port}


def main_radio_is_searched() -> bool:
    """Is one port after the other tried for the main radio, or the found one being opened?"""
    from app.config import settings
    from app.radio import radio_manager

    return (
        not settings.serial_port
        and radio_manager.othex_serial_port is not None
        and radio_manager.meshcore is None
    )


async def other_serial_ports() -> list[str]:
    """The ports of the switched-on radios next to the main one. Raises when they cannot be
    read: then nobody knows which ports are free."""
    try:
        await store.ensure_schema()
        rows = await store.list_radios()
    except Exception as exc:
        raise RuntimeError(
            "The serial ports in My radios could not be read, so none is tried for the main radio"
        ) from exc
    return [
        r["address"]
        for r in rows
        if r["transport"] == "serial" and r["enabled"] and r["address"] and not r["is_primary"]
    ]


def _norm_host(host: str) -> str:
    import ipaddress

    try:
        return str(ipaddress.ip_address(host.strip()))
    except ValueError:
        return host.strip().lower()


def same_endpoint(a: dict, b: dict) -> bool:
    """Two radio rows point at the same radio link or serial port."""
    if not a.get("address") or not b.get("address") or a.get("transport") != b.get("transport"):
        return False
    if a["transport"] == "serial":
        from app.radio import same_serial_port

        return same_serial_port(a["address"], b["address"])
    if _norm_host(a["address"]) != _norm_host(b["address"]):
        return False
    return a["transport"] != "tcp" or int(a.get("port") or 0) == int(b.get("port") or 0)


SAME_AS_PRIMARY = "Same connection as the main radio; not started"


def _slot_state(payload: dict) -> str:
    """'empty' only for the full empty form (no name, 16 zero bytes); 'occupied' for a
    non-zero 16-byte secret, with a name or without (the radio receives on it either
    way); anything else is 'unknown'."""
    name = payload.get("channel_name")
    secret = payload.get("channel_secret")
    if not isinstance(name, str) or not isinstance(secret, (bytes, bytearray)):
        return "unknown"
    if len(secret) != CHANNEL_SECRET_LEN:
        return "unknown"
    if any(secret):
        return "occupied"
    return "unknown" if name.strip("\x00") else "empty"


def _path_info(raw: bytes) -> tuple[str, int | None]:
    try:
        from app.decoder import parse_packet

        info = parse_packet(raw)
    except Exception:
        info = None
    if info is None:
        return "", None
    return (info.path.hex() if info.path else ""), info.path_length


# ====================================================================== runtime facade


class SecondaryRuntime:
    """Duck-typed RadioManager for the core app's send services, bound to one radio."""

    is_setup_in_progress = False

    def __init__(self, link: SecondaryLink) -> None:
        self._link = link

    @property
    def meshcore(self):
        return self._link.mc

    @property
    def path_hash_mode_supported(self) -> bool:
        """True once THIS radio reported its hash mode (so it can be restored after a send)."""
        return self._link.path_hash_mode_supported

    @property
    def is_connected(self) -> bool:
        return self._link.online

    @property
    def path_hash_mode(self) -> int:
        return self._link.path_hash_mode

    @path_hash_mode.setter
    def path_hash_mode(self, value: int) -> None:
        self._link.path_hash_mode = value

    @property
    def firmware_ver_code(self) -> int | None:
        return self._link.fw_ver

    def require_connected(self):
        mc = self._link.mc
        gone = self._link._lost.is_set() or not getattr(mc, "is_connected", True)
        if not self._link.online or mc is None or gone:  # what it told before stays in mc
            raise HTTPException(status_code=423, detail=f"{self._link.label} is offline")
        if not self._link.ready:  # Othex: still reading its slots, contacts and queue
            raise HTTPException(status_code=423, detail=f"{self._link.label} is still starting")
        return mc

    @asynccontextmanager
    async def radio_operation(
        self,
        name: str,
        *,
        pause_polling: bool = False,
        suspend_auto_fetch: bool = False,
        blocking: bool = True,
    ):
        from app.radio import RadioDisconnectedError, RadioOperationBusyError

        if not blocking and self._link.op_lock.locked():
            raise RadioOperationBusyError(f"{self._link.label} is busy ({name})")
        async with self._link.op_lock:
            mc = self._link.mc
            if mc is None or not mc.is_connected:
                raise RadioDisconnectedError("Radio disconnected")
            if not self._link.ready:  # it connected anew while this waited
                starting = f"{self._link.label} is still starting"
                if not blocking:
                    raise RadioOperationBusyError(starting)
                raise HTTPException(status_code=423, detail=starting)
            try:
                yield mc
            finally:
                await self._link.keep_identity()

    # channel slots: reuse what the radio already holds, else take a slot it CONFIRMED
    # empty. A slot whose read failed is unknown and never written: it may hold a
    # channel the operator set up on the radio.
    def plan_channel_send_slot(self, channel_key: str, preferred_slot: int = 0):
        link = self._link
        key = channel_key.upper()
        if key in link.slot_by_key:
            return link.slot_by_key[key], False, None
        if (idx := self._free_slot()) is not None:
            # pending until the write is confirmed: a lost answer must not leave
            # it looking free for the next send
            link.slot_empty.discard(idx)
            link.slot_unknown.add(idx)
            if link.queue_unread:
                link.slots_filled.add(idx)
            return idx, True, None
        detail = f"{link.label} has no free channel slot for this channel"
        if link.slot_unknown:
            detail += " (some slots could not be read, so they are left alone)"
        elif link.slots_held:
            detail += " while messages for its earlier channels wait on the radio"
        raise HTTPException(status_code=422, detail=detail)

    def _free_slot(self) -> int | None:
        link = self._link
        # those it held as the main radio come last: what is queued for them at the next
        # connect may be from either channel
        for idx in sorted(link.slot_empty, key=lambda i: (i in link.slots_saved, i)):
            if idx not in link.key_by_slot and idx not in link.slots_held:
                return idx
        return None

    async def othex_note_filled(self, mc, key: str) -> None:
        """Before a send loads an empty slot with messages left on the radio: one of them
        may name it, by a channel nobody knows any more. Raises when it cannot be saved."""
        from app.othex import channel_slots

        link = self._link
        if key in link.slot_by_key or not link.queue_unread:
            return
        noted = None  # in this radio's own name, also when another one noted it before
        while (slot := self._free_slot()) not in (None, noted):
            await channel_slots.fill(mc, slot)
            noted = slot

    def note_channel_slot_loaded(self, channel_key: str, slot: int) -> None:
        self._link.set_slot(slot, channel_key.upper(), prefer=True)

    def note_channel_slot_used(self, channel_key: str) -> None:
        return None

    def invalidate_cached_channel_slot(self, channel_key: str) -> None:
        link = self._link
        slot = link.slot_by_key.get(channel_key.upper())
        if slot is not None:  # contents no longer known: never treat it as free
            link.key_by_slot.pop(slot, None)
            link.slot_unknown.add(slot)
            link.remap_slots()


# ====================================================================== one secondary


class SecondaryLink:
    def __init__(self, manager: ProfileRadios, row: dict) -> None:
        self.manager = manager
        self.row = row
        self.id: int = row["id"]
        self.mc: Any = None
        self.online = False
        self.ready = False  # online, synced and drained
        self.connecting = False
        self.last_error: str | None = None
        self._identity: tuple[Any, Any] = (None, None)  # key and name as last stored
        self.last_rx: int | None = None
        self.last_packet: int | None = None  # Othex: a packet heard this connection, not connect
        self.connects = 0
        self.drained = 0
        self.drain_stopped = False  # a queued message could not be stored: stop reading
        self.op_lock = asyncio.Lock()
        # channel slots: what each occupied slot holds (incoming messages name a slot),
        # the slot to send each key on, confirmed empty slots, and unknown ones (read
        # failed or a write not yet confirmed)
        self.key_by_slot: dict[int, str] = {}
        self.slot_by_key: dict[str, int] = {}
        self.slot_empty: set[int] = set()
        self.slot_unknown: set[int] = set()
        self.slots_complete = False  # every slot of a known slot count was read
        # what empty slots held before they were cleared, while the queue may still name
        # them (this was the main radio then): no send gets one of these
        self.slots_held: dict[int, str] = {}
        # what any slot held before it was cleared: when it holds another channel by now, a
        # queued message may be from either
        self.slots_before: dict[int, str] = {}
        self.slots_saved: dict[int, str] = {}  # the same, also once the queue is read out
        # empty ones a send was given with the queue unread (``channel_slots.filled``)
        self.slots_filled: set[int] = set()
        self.max_channels: int | None = None  # as the radio reported it this connection
        # Othex: what the radio said about itself at connect, and how far start-up is
        self.device: dict[str, Any] = {}
        self.battery_mv: int | None = None
        self._battery_asked = 0.0
        self.contacts_used: int | None = None
        self.sync_stage: str | None = None  # slots / contacts / queue while starting
        self.sync_done = 0
        self.sync_total: int | None = None
        self.path_hash_mode = 0
        self.path_hash_mode_supported = False
        self.fw_ver: int | None = None
        self.runtime = SecondaryRuntime(self)
        self._subs: list[Any] = []
        self._stop = asyncio.Event()
        self._lost = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._seen_written = 0
        # raw packets and firmware messages of this radio are stored one at a time,
        # so the same arrival seen both ways is matched, not counted twice
        self._ingest_lock = asyncio.Lock()
        self.blocked_reason: str | None = None  # set when the link must not start

    @property
    def label(self) -> str:
        return self.row.get("label") or f"Radio {self.id}"

    @property
    def pubkey(self) -> str | None:
        """The public key of the radio connected right now (not the stored row)."""
        info = getattr(self.mc, "self_info", None) if self.mc is not None else None
        key = (info or {}).get("public_key") if isinstance(info, dict) else None
        return key.lower() if isinstance(key, str) and key else None

    @property
    def queue_unread(self) -> bool:
        """The radio still has, or may have, messages from before this connection."""
        return self.drain_stopped or queue_tap(self.mc) is not None

    # -------------------------------------------------------------- channel slots
    def remap_slots(self, prefer: dict[str, int] | None = None) -> None:
        """Send on the lowest slot holding a key, unless a slot was just loaded."""
        by_key: dict[str, int] = {}
        for idx in sorted(self.key_by_slot):
            by_key.setdefault(self.key_by_slot[idx], idx)
        for key, idx in (prefer or {}).items():
            if self.key_by_slot.get(idx) == key:
                by_key[key] = idx
        self.slot_by_key = by_key

    def set_slot(self, slot: int, key: str, prefer: bool = False) -> None:
        self.key_by_slot[slot] = key
        self.slot_empty.discard(slot)
        self.slot_unknown.discard(slot)
        self.remap_slots({key: slot} if prefer else None)

    def _reset_device(self) -> None:
        """Nothing carries over from the last connection: it may be another radio."""
        self.max_channels = None
        self.fw_ver = None
        self.path_hash_mode = 0
        self.path_hash_mode_supported = False
        self.key_by_slot = {}
        self.slot_by_key = {}
        self.slot_empty = set()
        self.slot_unknown = set()
        self.slots_complete = False
        self.slots_held = {}
        self.slots_before = {}
        # Othex: the card facts are this radio's only once it answers again
        self.device = {}
        self.battery_mv = None
        self.contacts_used = None
        self.last_packet = None

    # -------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self.blocked_reason:
            self.last_error = self.blocked_reason
            return
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._run(), name=f"othex-radio-{self.id}")

    async def stop(self) -> None:
        self._stop.set()
        self._lost.set()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self._close()

    async def _run(self) -> None:
        attempt = 0
        while not self._stop.is_set():
            ok = False
            self.connecting = True
            try:
                ok = await self._connect_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # keep trying; report calmly in the list
                self.last_error = str(exc)[:200] or exc.__class__.__name__
                logger.info("Radio %s: connect failed: %s", self.label, self.last_error)
                await self._close()
            finally:
                self.connecting = False
            if ok:
                attempt = 0
                await self._wait_lost()
                await self._close()
                if self._stop.is_set():
                    break
                self.last_error = "Link dropped; reconnecting"
            delay = min(BACKOFF_MAX, BACKOFF_BASE * (2**attempt))
            attempt = min(attempt + 1, 10)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), delay)

    def _build(self):
        """A MeshCore instance for this radio, not yet connected."""
        transport = self.row["transport"]
        if transport == "tcp":
            from meshcore.tcp_cx import TCPConnection

            cx = TCPConnection(self.row["address"], int(self.row["port"]))
        elif transport == "serial":
            from meshcore.serial_cx import SerialConnection

            from app.othex import readonly

            if readonly.listen_sync_enabled() and not serial_guard_active():
                # fail closed: the core app's opener raises DTR/RTS, which resets many boards
                raise ConnectionError(SERIAL_GUARD_MISSING)
            cx = SerialConnection(self.row["address"], SERIAL_BAUD, cx_dly=0.1)
        else:
            raise RuntimeError("Bluetooth radios connect through a radio link (TCP)")
        return ListeningMeshCore(cx)

    async def _open(self):
        """Connect, holding the instance first so _close() can always tear it down."""
        mc: Any = self._build()
        mc.othex_extra = self.id  # see channel_slots
        self.mc = mc
        self._wrap_reset_path(mc)
        async with asyncio.timeout(CONNECT_TIMEOUT):  # in this task: stop() waits for the end
            return await mc.connect()

    async def _connect_once(self) -> bool:
        from meshcore import EventType

        res = await self._open()
        mc = self.mc
        if res is None or mc is None:
            self.last_error = "No answer from the radio"
            await self._close()
            return False
        self._lost.clear()
        self.drain_stopped = False
        self._reset_device()
        known = asyncio.Event()  # what comes in waits until it is noted which radio this is
        self._subs = [
            mc.subscribe(EventType.DISCONNECTED, self._on_disconnected),
            mc.subscribe(EventType.RX_LOG_DATA, held_until(known, self._on_rx_log)),
            mc.subscribe(EventType.ACK, held_until(known, self._on_ack)),
            mc.subscribe(EventType.PATH_UPDATE, held_until(known, self._on_path_update)),
        ]
        hand_over(mc)  # what came in before they were subscribed
        info = mc.self_info or {}
        now = _now()
        try:
            await note_identity(self.id, info.get("public_key"), info.get("name"), now)
            self._identity = (info.get("public_key"), info.get("name"))
        finally:
            known.set()
        self.last_rx = now
        self._seen_written = now
        async with self.op_lock:
            self.online = True
            self.connects += 1
            self.last_error = None
            _broadcast(await self.manager.status_of(self.id))
            await self._read_device()
            await self._apply_flood_scope()
            await self._sync_channels()
            await self._recall_slots()
            self._sync_step("contacts", 0, None)
            await self._sync_contacts()
            self._sync_step("queue", 0, None)
            if self.slot_unknown or not self.slots_complete:
                # a queued channel message for an unreadable slot could not be placed,
                # and reading it would remove it from the radio: leave the queue alone
                self._halt_queue(
                    "Some channel slots could not be read; queued messages stay on the radio"
                    if self.slot_unknown
                    else "The radio did not report all its channel slots; "
                    "queued messages stay on the radio"
                )
                self.drained = 0
            else:
                tap = open_tap(mc, dict(self.key_by_slot))
                self.drained = await self._drain_queue(tap)
                if tap.unread:
                    self._finish_queue(tap)
        if queue_tap(mc) is None:
            await self._go_live(mc)
        self.sync_stage = None
        self.ready = True
        _broadcast(await self.manager.status_of(self.id))
        logger.info("Radio %s online (%d queued messages drained)", self.label, self.drained)
        return True

    async def keep_identity(self) -> None:
        """After an operation: the name the radio reports now, for the list, the confirms and
        the composer, also while it is offline. Whatever asked for it (a save, a send, a page)."""
        from app.othex import onair

        info = getattr(self.mc, "self_info", None)
        if not isinstance(info, dict) or onair.settings_unread(self.mc):
            return
        now = (info.get("public_key"), info.get("name"))
        if now == self._identity or self.manager.links.get(self.id) is not self:
            return
        try:
            await note_identity(self.id, now[0], now[1], _now())
            self._identity = now
            _broadcast(await self.manager.status_of(self.id))
        except Exception:
            logger.warning("Radio %s: its new name was not saved", self.label, exc_info=True)

    async def _go_live(self, mc) -> None:
        """The queue is read out (or stays on the radio): new messages from here on."""
        from meshcore import EventType

        self._subs.append(mc.subscribe(EventType.CONTACT_MSG_RECV, self._on_contact_msg))
        self._subs.append(mc.subscribe(EventType.CHANNEL_MSG_RECV, self._on_channel_msg))
        if self.drain_stopped:
            # the radio keeps the rest of its queue; nothing more is read until reconnect
            logger.warning("Radio %s: queue reading stopped, live packets only", self.label)
        else:
            await mc.start_auto_message_fetching()

    async def _wait_lost(self) -> None:
        while not self._stop.is_set() and not self._lost.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._lost.wait(), LIVENESS_POLL)
            if self.mc is None or not self.mc.is_connected:
                break
            if not self._stop.is_set() and not self._lost.is_set():
                await self._refresh_battery()

    async def _refresh_battery(self) -> None:
        """The battery now and then, when the radio is free: it drains while connected."""
        if time.monotonic() - self._battery_asked < BATTERY_READ_EVERY or self.op_lock.locked():
            return
        before = self.battery_mv
        async with self.op_lock:
            await self._read_battery()
        if self.battery_mv != before:
            await self._broadcast_status()

    async def _close(self) -> None:
        from app.othex import teardown
        from app.othex.channel_slots import keep_unplaced
        from app.othex.push_alerts import queued_on_radio
        from app.othex.queue_tap import store_rest

        tap = queue_tap(self.mc)
        if tap is not None and tap.task is not None:
            tap.task.cancel()  # asks for nothing more
        if self.mc is not None:
            await teardown.close_link(self.mc)  # what came in so far reaches the tap
        if tap is not None:
            with contextlib.suppress(Exception), queued_on_radio():
                # already off the radio: store them now
                await store_rest(tap, self._store_queued, lambda e: keep_unplaced(tap.mc, e))
        mc, self.mc = self.mc, None
        was_online = self.online
        self.online = False
        self.ready = False
        for sub in self._subs:
            with contextlib.suppress(Exception):
                sub.unsubscribe()
        self._subs = []
        self.key_by_slot = {}
        self.slot_by_key = {}
        self.slot_empty = set()
        self.slot_unknown = set()
        self.slots_complete = False
        self.slots_held = {}
        self.slots_before = {}
        self.slots_filled = set()
        self.sync_stage = None
        if mc is not None:
            try:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(mc.stop_auto_message_fetching(), 3)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(mc.disconnect(), 5)
            finally:
                _force_close(mc)  # also on timeout or cancel: no dispatcher or port left behind
        if was_online:
            if self.last_rx:
                with contextlib.suppress(Exception):
                    await store.touch_last_seen(self.id, self.last_rx)
            with contextlib.suppress(Exception):
                _broadcast(await self.manager.status_of(self.id))

    # -------------------------------------------------------------- setup reads
    async def _read_device(self) -> None:
        from meshcore import EventType

        try:
            res = await self.mc.commands.send_device_query()
        except Exception:
            return
        if res is None or res.type == EventType.ERROR or not isinstance(res.payload, dict):
            return
        p = res.payload
        if isinstance(p.get("max_channels"), int) and p["max_channels"] > 0:
            self.max_channels = p["max_channels"]
        self.device = {
            k: p.get(src) if isinstance(p.get(src), (str, int)) else None
            for k, src in (
                ("model", "model"),
                ("firmware_version", "ver"),
                ("firmware_build", "fw_build"),
                ("max_contacts", "max_contacts"),
            )
        }
        await self._read_battery()
        if isinstance(p.get("fw ver"), int):
            self.fw_ver = p["fw ver"]
        if isinstance(p.get("path_hash_mode"), int):
            self.path_hash_mode = p["path_hash_mode"]
            self.path_hash_mode_supported = True
            onair.note(self.mc, onair.PATH, self.path_hash_mode)

    async def _read_battery(self) -> None:
        """A plain read the radio answers in every mode."""
        from meshcore import EventType

        self._battery_asked = time.monotonic()
        try:
            res = await asyncio.wait_for(self.mc.commands.get_bat(), 5)
        except Exception:
            return
        if res is not None and res.type != EventType.ERROR and isinstance(res.payload, dict):
            level = res.payload.get("level")
            if isinstance(level, int) and level > 0:
                self.battery_mv = level

    def _sync_step(self, stage: str, done: int, total: int | None) -> None:
        """Start-up progress for the radio cards ("reading slots 12/40")."""
        changed = stage != self.sync_stage
        self.sync_stage, self.sync_done, self.sync_total = stage, done, total
        if changed or done % 4 == 0 or (total is not None and done >= total):
            with contextlib.suppress(Exception):
                asyncio.get_running_loop().create_task(self._broadcast_status())

    async def _broadcast_status(self) -> None:
        with contextlib.suppress(Exception):
            _broadcast(await self.manager.status_of(self.id))

    async def _apply_flood_scope(self) -> None:
        """Writable mode: set the global flood scope on this radio, as the core app does for
        the main radio, so a per-send scope override is restored to the right baseline."""
        from app.othex import readonly

        if readonly.listen_sync_enabled():  # read-only or protected radio
            return
        try:
            from app.region_scope import normalize_region_scope
            from app.repository import AppSettingsRepository
            from app.services.flood_scope import not_taken, set_radio_flood_scope

            scope = normalize_region_scope((await AppSettingsRepository.get()).flood_scope)
            result = await asyncio.wait_for(
                set_radio_flood_scope(self.mc, scope, fw_ver=self.fw_ver), SCOPE_APPLY_TIMEOUT
            )
            if scope and (failure := not_taken(result)) is not None:
                logger.warning(
                    "Radio %s did not take the region %r: %s", self.label, scope, failure
                )
        except Exception as exc:
            logger.warning("Radio %s: could not apply the flood scope: %s", self.label, exc)

    async def _read_slot(self, idx: int) -> tuple[str, Any]:
        """One channel slot: ('occupied', payload), ('empty', None), ('absent', None)
        when the radio says the slot does not exist, or ('unknown', None).

        Only an answer for the slot asked about counts, and a slot is empty only
        when it shows no name AND an all-zero 16-byte secret; anything else unclear
        is unknown, so it is never written.
        """
        from meshcore import EventType

        for _ in range(SLOT_READ_TRIES):
            try:
                res = await self.mc.commands.get_channel(idx)
            except Exception:
                continue
            if (
                res is not None
                and res.type == EventType.ERROR
                and isinstance(res.payload, dict)
                and res.payload.get("error_code") == SLOT_NOT_FOUND
            ):
                return "absent", None
            if res is None or res.type != EventType.CHANNEL_INFO:
                continue
            payload = res.payload if isinstance(res.payload, dict) else {}
            if payload.get("channel_idx") != idx:
                continue  # a late answer for another slot
            state = _slot_state(payload)
            if state != "unknown":
                return state, (payload if state == "occupied" else None)
        return "unknown", None

    async def _sync_channels(self) -> None:
        """Map this radio's channel slots; add channels the profile lacks.

        A slot that cannot be read is left unknown: it is never written and its
        queued messages are not guessed at.
        """
        from app.othex.chanradio import is_dismissed
        from app.othex.readonly import slot_channel_name
        from app.repository import ChannelRepository

        by_slot: dict[int, str] = {}
        empty: set[int] = set()
        unknown: set[int] = set()
        misses = 0
        known_count = self.max_channels is not None
        limit = self.max_channels if self.max_channels is not None else SLOT_PROBE_MAX
        reached_end = False
        for idx in range(limit):
            self._sync_step("slots", idx, limit if known_count else None)
            if misses >= SLOT_MISSES_STOP:
                if not known_count:
                    break  # the slot count stays unknown
                unknown.add(idx)
                continue
            state, payload = await self._read_slot(idx)
            if state == "absent":
                reached_end = True  # past the radio's last slot
                break
            if state == "unknown":
                misses += 1
                unknown.add(idx)
                continue
            misses = 0
            if state == "empty":
                empty.add(idx)
                continue
            key = bytes(payload["channel_secret"]).hex().upper()
            name = slot_channel_name(payload.get("channel_name"), key)
            by_slot[idx] = key
            # a radio channel removed from the app only stays out (chanradio.py)
            if await ChannelRepository.get_by_key(key) is None and not await is_dismissed(key):
                await ChannelRepository.upsert(
                    key=key, name=name, is_hashtag=name.startswith("#"), on_radio=False
                )
        if unknown:
            logger.warning(
                "Radio %s: channel slots %s could not be read; they are left alone",
                self.label,
                sorted(unknown),
            )
        self.key_by_slot, self.slot_empty, self.slot_unknown = by_slot, empty, unknown
        self.remap_slots()
        self.slots_complete = (known_count or reached_end) and not unknown

    async def _recall_slots(self) -> None:
        """What slots held if this was the main radio, which clears them: messages in a queue
        that was not read out since may name them by that. Raises when it cannot be loaded or
        noted: the connect is tried again, and nothing is read off the radio."""
        from app.othex import channel_slots

        mc = self.mc
        memory = await channel_slots.load(mc)
        if memory:
            await channel_slots.note_extra(mc)
        known = {*self.key_by_slot, *self.slot_empty, *self.slot_unknown}
        for idx in sorted({*memory, *channel_slots.wanted(mc)} - known):
            state, payload = await self._read_slot(idx)
            if state == "occupied":
                self.set_slot(idx, bytes(payload["channel_secret"]).hex().upper())
            elif state == "empty":
                self.slot_empty.add(idx)
            elif state == "unknown" and idx in memory:
                self.slot_unknown.add(idx)  # the queue stays on the radio
        self.slots_held = {i: key for i, key in memory.items() if i not in self.key_by_slot}
        self.slots_before = self.slots_saved = memory
        self.slots_filled = await channel_slots.filled(mc)
        for idx, key in self.key_by_slot.items():
            channel_slots.note_read(mc, idx, key)
        channel_slots.note_memory(mc, memory, self.slots_filled)
        for idx in self.slot_empty:
            channel_slots.note_read(mc, idx, channel_slots.FREE)

    async def _key_for_slot(self, idx: Any) -> str | None:
        """Channel key held in slot ``idx``; a slot not mapped yet is read once more."""
        if not isinstance(idx, int) or isinstance(idx, bool):
            return None
        key = self.key_by_slot.get(idx)
        if key is not None or self.mc is None or not self.mc.is_connected:
            return key
        state, payload = await self._read_slot(idx)
        if state == "absent":
            self.slot_unknown.discard(idx)
        elif state == "empty":
            self.slot_unknown.discard(idx)
            self.slot_empty.add(idx)
        elif state == "occupied":
            key = bytes(payload["channel_secret"]).hex().upper()
            self.set_slot(idx, key)
        return key

    async def _store_route(self, public_key: str, data: dict, updated_at: int) -> None:
        """This radio's route to a contact, or a reset when the radio floods to it."""
        from app.models import ContactUpsert

        row = ContactUpsert.from_radio_dict(public_key.lower(), data, on_radio=False)
        if row.direct_path_len is not None and row.direct_path_len >= 0:
            await store.upsert_radio_contact_route(
                self.id,
                public_key,
                row.direct_path,
                row.direct_path_len,
                row.direct_path_hash_mode if row.direct_path_hash_mode is not None else -1,
                updated_at,
            )
        else:
            await store.reset_radio_contact_route(self.id, public_key, updated_at)

    async def _sync_contacts(self) -> None:
        """Add contacts the profile lacks; keep this radio's routes separately."""
        from meshcore import EventType

        from app.models import ContactUpsert
        from app.repository import ContactRepository

        try:
            res = await self.mc.commands.get_contacts(timeout=15)
        except Exception:
            return
        if res is None or res.type == EventType.ERROR or not isinstance(res.payload, dict):
            return
        now = _now()
        seen: set[str] = set()
        for public_key, data in res.payload.items():
            if not isinstance(data, dict) or len(str(public_key)) != 64:
                continue
            seen.add(public_key.lower())
            await self._store_route(public_key, data, int(data.get("lastmod") or now))
            if await ContactRepository.get_by_key(public_key.lower()) is None:
                row = ContactUpsert.from_radio_dict(public_key.lower(), data, on_radio=False)
                # no route fields: the primary keeps its own routing
                await ContactRepository.upsert(
                    row.model_copy(
                        update={
                            "direct_path": None,
                            "direct_path_len": None,
                            "direct_path_hash_mode": None,
                        }
                    )
                )
        self.contacts_used = len(seen)
        # a complete snapshot: routes to contacts the radio no longer holds are gone
        await store.reset_routes_not_in(self.id, seen, now)
        routes_changed(None)

    def _wrap_reset_path(self, mc) -> None:
        """When a send resets this radio's route to a contact, forget the stored route."""
        commands = getattr(mc, "commands", None)
        original = getattr(commands, "reset_path", None)
        if original is None:
            return
        radio_id = self.id

        async def reset_path(key, *args, **kwargs):
            res = await original(key, *args, **kwargs)
            pk = _key_hex(key)
            if pk and res is not None and getattr(res.type, "name", "") == "OK":
                with contextlib.suppress(Exception):
                    await store.reset_radio_contact_route(radio_id, pk, _now())
                    routes_changed(pk)
            return res

        commands.reset_path = reset_path  # pyright: ignore[reportOptionalMemberAccess]

    # -------------------------------------------------------------- queued messages
    async def _store_queued(self, event) -> bool:
        from meshcore import EventType

        if event.type == EventType.CHANNEL_MSG_RECV:
            return await self._store_channel(event.payload or {})
        return await self._store_dm(event.payload or {})

    async def _drain_queue(self, tap) -> int:
        """Pull messages the radio stored while nobody was connected.

        Reading a queued message removes it from the radio, so each one is stored
        before the next is read, and the drain stops at the first message that cannot
        be stored or mapped to a channel; the rest stay on the radio.
        """
        from app.othex import channel_slots
        from app.othex.push_alerts import queue_done, queued_on_radio

        def stop() -> bool:
            self._halt_queue("Stopped reading queued messages: one could not be stored")
            return True

        with queued_on_radio(self.mc):  # no chime for the backlog
            count = await tap.read(
                self._store_queued,
                stop,
                limit=DRAIN_LIMIT,
            )
            if not tap.unread:
                queue_done()
                if not self.drain_stopped:  # else the rest is still on the radio
                    self.slots_held = {}
                    self.slots_before = {}
                    self.slots_filled = set()
                    await channel_slots.forget_filled(tap.mc)
        return count

    def _finish_queue(self, tap) -> None:
        """Read the rest of a queue whose first read was cut short, in the background."""
        from app.othex.queue_tap import finish_later

        mc = tap.mc

        async def read_again() -> None:
            async with self.op_lock:
                if self.mc is mc and queue_tap(mc) is tap:
                    self.drained += await self._drain_queue(tap)

        async def finished() -> None:
            async with self.op_lock:
                if self.mc is mc:
                    await self._go_live(mc)
            await self._broadcast_status()

        tap.task = asyncio.create_task(
            finish_later(
                tap,
                current=lambda: self.mc is mc,
                connected=lambda: bool(mc.is_connected),
                read_again=read_again,
                finished=finished,
                store=self._store_queued,
            )
        )

    def _halt_queue(self, reason: str) -> None:
        self.drain_stopped = True
        self.last_error = reason
        logger.warning("Radio %s: %s", self.label, reason)

    async def _halt_fetching(self, reason: str) -> None:
        """A live firmware message was lost: stop pulling more off the radio."""
        if self.drain_stopped:
            return
        self._halt_queue(reason)
        mc = self.mc
        if mc is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(mc.stop_auto_message_fetching(), 3)
        with contextlib.suppress(Exception):
            _broadcast(await self.manager.status_of(self.id))

    async def _store_channel(self, payload: dict) -> bool:
        """A channel message decoded by this radio's firmware (queued or live).

        Returns False when it cannot be placed (unknown slot). The raw packet for
        the same arrival may already have stored it: then only this radio's heard
        row is added, and the core app's duplicate handling (path and echo counts) is
        not run a second time.
        """
        from app.othex import channel_slots
        from app.radio_sync import _split_channel_sender_and_text
        from app.repository import ChannelRepository, MessageRepository
        from app.services.messages import create_fallback_channel_message
        from app.websocket import broadcast_event

        received_at = _now()
        ts = payload.get("sender_timestamp")
        sender_timestamp = ts if ts is not None else received_at
        sender_name, text = _split_channel_sender_and_text(payload.get("text", ""))
        full = f"{sender_name}: {text}" if sender_name else text
        idx = payload.get("channel_idx")
        mc = self.mc
        tap = queue_tap(mc)
        # a queued message belongs to the channel its slot held at connect; one that came
        # in since is stored from its raw packet, under the channel the slot holds now
        key = tap.slots.get(idx) if tap is not None and idx is not None else None
        now_key = self.key_by_slot.get(idx) if key is not None and idx is not None else None
        if (
            now_key is not None
            and now_key != key
            and await channel_slots.stored_under(full, sender_timestamp) == now_key
        ):
            key = now_key
        if key is None:
            key = await self._key_for_slot(idx)
        before = self.slots_before.get(idx) if isinstance(idx, int) else None
        if key is None and isinstance(idx, int):
            # empty, or it cannot be asked: any channel may have had this slot
            key = await channel_slots.stored_under(full, sender_timestamp)
            if key is None:
                gone = mc is None or not mc.is_connected
                empty = idx in self.slot_empty
                why = channel_slots.UNREAD if gone else channel_slots.UNKNOWN
                await channel_slots.keep_aside(
                    mc, idx, full, sender_timestamp, channel_slots.EMPTY if empty else why
                )
                return gone or empty  # else the rest stays on the radio
        elif (
            key is not None
            and idx is not None
            and (idx in self.slots_filled or (before and before.upper() != key.upper()))
        ):
            # from either of two channels, or from any, unless its raw packet told
            told = await channel_slots.stored_under(full, sender_timestamp)
            if told is None or (
                idx not in self.slots_filled
                and told.upper() not in (key.upper(), (before or key).upper())
            ):
                await channel_slots.keep_aside(mc, idx, full, sender_timestamp)
                return True
            key = told
        if key is None:
            return False
        async with self._ingest_lock:
            existing = await MessageRepository.get_by_content(
                msg_type="CHAN", conversation_key=key, text=full, sender_timestamp=sender_timestamp
            )
            if existing is not None:
                if not await store.radio_heard(existing.id, self.id):
                    await self._record_channel_heard(existing.id, payload, received_at)
                return True
            channel = await ChannelRepository.get_by_key(key)
            msg = await create_fallback_channel_message(
                conversation_key=key,
                message_text=text,
                sender_timestamp=sender_timestamp,
                received_at=received_at,
                path=payload.get("path"),
                path_len=payload.get("path_len"),
                txt_type=payload.get("txt_type", 0),
                sender_name=sender_name,
                channel_name=channel.name if channel else None,
                broadcast_fn=broadcast_event,
            )
            if msg is None:  # stored meanwhile by another radio
                msg = await MessageRepository.get_by_content(
                    msg_type="CHAN",
                    conversation_key=key,
                    text=full,
                    sender_timestamp=sender_timestamp,
                )
            if msg is None:
                return False
            await self._record_channel_heard(msg.id, payload, received_at)
        await self.manager.note_seen(self.id)
        return True

    async def _record_channel_heard(self, message_id: int, payload: dict, at: int) -> None:
        await record_heard(
            message_id,
            self.id,
            "heard",
            path=payload.get("path"),
            path_len=payload.get("path_len"),
            snr=payload.get("SNR"),
            heard_at=at,
        )

    async def _store_dm(self, payload: dict) -> bool:
        """A DM addressed to THIS radio's key, decrypted by its firmware.

        Returns False only when the message could not be stored; skipped kinds
        (CLI replies, repeaters) count as handled.
        """
        from app.models import CONTACT_TYPE_ROOM
        from app.repository import ContactRepository
        from app.services.dm_ingest import (
            ingest_fallback_direct_message,
            resolve_direct_message_sender_metadata,
            resolve_fallback_direct_message_context,
        )
        from app.websocket import broadcast_event

        txt_type = payload.get("txt_type", 0)
        if txt_type == 1:  # CLI reply, handled elsewhere
            return True
        sender = payload.get("public_key") or payload.get("pubkey_prefix", "")
        received_at = _now()
        ctx = await resolve_fallback_direct_message_context(
            sender_public_key=sender,
            received_at=received_at,
            broadcast_fn=broadcast_event,
            contact_repository=ContactRepository,
            log=logger,
        )
        if ctx.skip_storage:
            return True
        ts = payload.get("sender_timestamp")
        sender_timestamp = ts if ts is not None else received_at
        text = payload.get("text", "")
        signature = payload.get("signature")
        sender_name, sender_key = ctx.sender_name, ctx.sender_key
        if (
            ctx.contact is not None
            and ctx.contact.type == CONTACT_TYPE_ROOM
            and txt_type == 2
            and isinstance(signature, str)
            and signature
        ):
            sender_name, sender_key = await resolve_direct_message_sender_metadata(
                sender_public_key=signature,
                received_at=received_at,
                broadcast_fn=broadcast_event,
                contact_repository=ContactRepository,
                log=logger,
            )
        msg = await ingest_fallback_direct_message(
            conversation_key=ctx.conversation_key,
            text=text,
            sender_timestamp=sender_timestamp,
            received_at=received_at,
            path=payload.get("path"),
            path_len=payload.get("path_len"),
            txt_type=txt_type,
            signature=signature,
            sender_name=sender_name,
            sender_key=sender_key,
            broadcast_fn=broadcast_event,
            update_last_contacted_key=ctx.contact.public_key.lower() if ctx.contact else None,
        )
        # a duplicate: the same author's stored message (room posts differ by author)
        message_id = (
            msg.id
            if msg is not None
            else await store.find_incoming_dm(
                ctx.conversation_key, text, sender_timestamp, sender_key
            )
        )
        if message_id is None:
            return False
        await record_heard(
            message_id,
            self.id,
            "received",
            path=payload.get("path"),
            path_len=payload.get("path_len"),
            snr=payload.get("SNR"),
            heard_at=received_at,
        )
        if len(ctx.conversation_key) == 64:
            await store.touch_radio_contact(self.id, ctx.conversation_key, received_at)
            routes_changed(ctx.conversation_key)
        return True

    # -------------------------------------------------------------- live events
    async def _on_disconnected(self, event) -> None:
        self._lost.set()

    async def _on_ack(self, event) -> None:
        from app.event_handlers import on_ack

        await on_ack(event)

    async def _on_contact_msg(self, event) -> None:
        from app.othex.push_alerts import adopt_running_drain

        try:
            with adopt_running_drain():  # a late reply to a drain cut short is queued too
                stored = await self._store_dm(event.payload or {})
        except Exception:
            logger.warning("Radio %s: could not store a DM", self.label, exc_info=True)
            stored = False
        if not stored:
            await self._halt_fetching("Stopped reading messages: a direct message was not stored")

    async def _on_channel_msg(self, event) -> None:
        from app.othex.push_alerts import adopt_running_drain

        try:
            with adopt_running_drain():
                stored = await self._store_channel(event.payload or {})
        except Exception:
            logger.warning("Radio %s: could not store a channel message", self.label, exc_info=True)
            stored = False
        if not stored:
            await self._halt_fetching("Stopped reading messages: a channel message was not stored")

    async def _on_path_update(self, event) -> None:
        """The radio learned (or dropped) a route: refresh this radio's stored route."""
        from meshcore import EventType

        pk = str((event.payload or {}).get("public_key") or "").lower()
        mc = self.mc
        if len(pk) != 64 or mc is None:
            return
        try:
            async with self.op_lock:
                res = await mc.commands.get_contact_by_key(bytes.fromhex(pk))
            if res is None or res.type == EventType.ERROR or not isinstance(res.payload, dict):
                return
            await self._store_route(pk, res.payload, _now())
            routes_changed(pk)
        except Exception:
            logger.warning("Radio %s: path update failed", self.label, exc_info=True)

    async def _on_rx_log(self, event) -> None:
        from app.othex.meshobs import current_radio
        from app.packet_processor import process_raw_packet

        payload = event.payload or {}
        raw_hex = payload.get("payload")
        if not raw_hex:
            return
        try:
            raw = bytes.fromhex(raw_hex)
            snr, rssi = payload.get("snr"), payload.get("rssi")
            async with self._ingest_lock:
                if await heard_own_send(self.id, raw, snr, rssi):
                    return
                token = current_radio.set(self.id)  # Othex 1.2.0: stats know who heard it
                try:
                    result = await process_raw_packet(raw_bytes=raw, snr=snr, rssi=rssi)
                finally:
                    current_radio.reset(token)
                await note_rx(self.id, raw, result, snr, rssi, "heard")
        except Exception:
            logger.warning("Radio %s: packet handling failed", self.label, exc_info=True)


# ====================================================================== shared helpers


def _force_close(mc) -> None:
    """Synchronous last resort: stop the dispatcher task and drop the transport."""
    with contextlib.suppress(Exception):
        mc.stop()
    with contextlib.suppress(Exception):
        cx = mc.connection_manager.connection
        transport = getattr(cx, "transport", None)
        if transport is not None:
            transport.close()
            cx.transport = None


def _key_hex(key: Any) -> str | None:
    """A full contact key (64 hex) from what meshcore commands accept."""
    if isinstance(key, dict):
        key = key.get("public_key")
    if isinstance(key, (bytes, bytearray)):
        key = bytes(key).hex()
    if isinstance(key, str) and len(key) == 64:
        return key.lower()
    return None


async def own_send_heard_locally(raw: bytes) -> int | None:
    """Id of our own outgoing channel message when ``raw`` is its original, zero-hop
    transmission (heard straight from the sending radio, not echoed by a repeater)."""
    from app.decoder import PayloadType, parse_packet, try_decrypt_packet_with_channel_key
    from app.repository import ChannelRepository, MessageRepository

    info = parse_packet(raw)
    if info is None or info.payload_type != PayloadType.GROUP_TEXT or info.path_length != 0:
        return None
    for channel in await ChannelRepository.get_all():
        try:
            key = bytes.fromhex(channel.key)
        except ValueError:
            continue
        dec = try_decrypt_packet_with_channel_key(raw, key)
        if dec is None:
            continue
        text = f"{dec.sender}: {dec.message}" if dec.sender else dec.message
        msg = await MessageRepository.get_by_content(
            msg_type="CHAN",
            conversation_key=channel.key,
            text=text,
            sender_timestamp=dec.timestamp,
            outgoing=True,
        )
        if msg is not None:
            return msg.id
    return None


async def heard_own_send(radio_id: int, raw: bytes, snr: float | None, rssi: int | None) -> bool:
    """Another radio of this profile heard our own send directly.

    That is a local observation, not a repeater echo: record it for the radio
    and skip the core app's duplicate handling, which would count it as an echo
    (and stop the echo watchdog from resending). Returns True when handled.
    """
    message_id = await own_send_heard_locally(raw)
    if message_id is None:
        return False
    await manager.note_seen(radio_id)
    await record_heard(message_id, radio_id, "heard", path="", path_len=0, snr=snr, rssi=rssi)
    _offer_heard(raw, snr, rssi, radio_id)
    return True


def _offer_heard(raw: bytes, snr: float | None, rssi: int | None, radio_id: int) -> None:
    """Othex 1.2.0: the stats count this reception too; the core handler, which
    feeds them, is skipped for it. The main radio is recorded as itself (no id)."""
    from app.othex import meshobs

    token = meshobs.current_radio.set(None if radio_id == manager.primary_id else radio_id)
    try:
        meshobs.offer({"timestamp": int(time.time()), "data": raw.hex(), "snr": snr, "rssi": rssi})
    finally:
        meshobs.current_radio.reset(token)


async def primary_heard_own_send(raw: bytes, snr: float | None, rssi: int | None) -> bool:
    """Hook for the core app's RX handler: the main radio heard another local radio's send."""
    if manager.primary_id is None or not manager.links:
        return False
    return await heard_own_send(manager.primary_id, raw, snr, rssi)


async def note_primary_dm(
    message: Any,
    conversation_key: str,
    text: str,
    sender_timestamp: int | None,
    sender_key: str | None,
    path: str | None,
    path_len: int | None,
) -> None:
    """Hook for the core app's firmware DM handler: the main radio received this DM."""
    primary_id = manager.primary_id
    if primary_id is None:
        return
    message_id = getattr(message, "id", None)
    if message_id is None:
        message_id = await store.find_incoming_dm(
            conversation_key, text, sender_timestamp, sender_key
        )
    if message_id is None or await store.radio_heard(message_id, primary_id):
        return
    await record_heard(message_id, primary_id, "received", path=path, path_len=path_len)


async def note_rx(
    radio_id: int,
    raw: bytes,
    result: Any,
    snr: float | None,
    rssi: int | None,
    kind: str = "heard",
) -> int | None:
    """Record that ``radio_id`` heard the message behind a processed packet."""
    await manager.note_seen(radio_id)
    if not isinstance(result, dict) or result.get("packet_id") is None:
        return None
    message_id = result.get("message_id")
    if not message_id:
        from app.repository import RawPacketRepository

        message_id = await RawPacketRepository.get_linked_message_id(result["packet_id"])
    if not message_id:
        return None
    path, path_len = _path_info(raw)
    await record_heard(
        int(message_id),
        radio_id,
        kind,
        path=path,
        path_len=path_len,
        snr=snr,
        rssi=rssi,
        heard_at=result.get("timestamp") or _now(),
    )
    return int(message_id)


async def note_primary_rx(raw: bytes, result: Any, snr: float | None, rssi: int | None) -> None:
    """Hook for the core app's RX handler: heard-by rows for the primary radio."""
    primary_id = manager.primary_id
    if primary_id is None:
        return
    kind = "heard"
    if (
        isinstance(result, dict)
        and result.get("decrypted")
        and result.get("payload_type") == "TEXT_MESSAGE"
    ):
        kind = "received"  # decrypted with the primary's own key
    await note_rx(primary_id, raw, result, snr, rssi, kind)


# ====================================================================== manager


class ProfileRadios:
    """All radio sources of this profile (the primary plus secondaries)."""

    def __init__(self) -> None:
        self.links: dict[int, SecondaryLink] = {}
        # radios of the profile without one: why, and whether it is about to get one
        self.no_link: dict[int, tuple[str, bool]] = {}
        self.primary_id: int | None = None
        self._primary_rx: int | None = None
        self._main_key: str | None = None
        self._seen_written: dict[int, int] = {}
        self.started = False
        # add, update, remove, start and stop run one at a time, so a link is never
        # replaced while another change is still stopping it
        self._lifecycle = asyncio.Lock()

    async def _ensure_primary(self) -> None:
        await store.ensure_schema()
        transport, address, port = primary_connection()
        self.primary_id = await store.ensure_primary(transport, address, port)

    async def start(self) -> None:
        async with self._lifecycle:
            await self._ensure_primary()
            for row in await store.list_radios():
                if row["is_primary"]:
                    continue
                if row["enabled"]:
                    await self._start_link(row)
                else:
                    self.no_link[row["id"]] = (f"{row['label']} is switched off", False)
            self.started = True

    async def stop(self) -> None:
        async with self._lifecycle:
            links = list(self.links.values())
            self.links.clear()
            self.no_link.clear()
            for link in links:
                await link.stop()
            self.started = False

    async def _blocked_reason(self, row: dict) -> str | None:
        """Why an enabled radio must not start: it shares a connection with another.

        Checked before every start: a link serves one client, so two loops on one
        endpoint would keep kicking each other (or the main radio) off.
        """
        for other in await store.list_radios():
            if other["id"] == row["id"] or not same_endpoint(row, endpoint_of(other)):
                continue
            if other["is_primary"]:
                return SAME_AS_PRIMARY
            running = self.links.get(other["id"])
            if running is not None and not running.blocked_reason:
                return f"Same connection as {other['label']}; not started"
        return None

    async def take_port(self, port: str, main: Any) -> bool:
        """The search for the main radio is about to open ``port``: it is the main radio's from
        now on, unless another radio has it. No radio is saved or started in between."""
        from app.radio import same_serial_port

        async with self._lifecycle:
            if any(same_serial_port(port, other) for other in await other_serial_ports()):
                return False
            main.othex_serial_port = port
            return True

    async def _start_link(self, row: dict) -> SecondaryLink:
        link = SecondaryLink(self, row)
        link.blocked_reason = await self._blocked_reason(row)
        if link.blocked_reason:
            # e.g. the main radio's settings now point at this radio's link
            logger.warning("Radio %s: %s", row.get("label"), link.blocked_reason)
        self.links[row["id"]] = link
        self.no_link.pop(row["id"], None)
        link.start()
        return link

    # -------------------------------------------------------------- CRUD
    async def add(
        self,
        label: str,
        transport: str,
        address: str | None,
        port: int | None,
        enabled: bool = True,
        check: Callable[[], Awaitable[None]] | None = None,
    ) -> dict:
        """``check`` may refuse it (raise); no other save comes between it and this one."""
        async with self._lifecycle:
            if check is not None:
                await check()
            row = await store.add_radio(label, transport, address, port, enabled)
            if enabled:
                await self._start_link(row)
            else:
                self.no_link[row["id"]] = (f"{row['label']} is switched off", False)
        return await self.status_of(row["id"])

    async def update(
        self,
        radio_id: int,
        check: Callable[[dict, dict], Awaitable[dict]] | None = None,
        **fields: Any,
    ) -> dict:
        """``check(row, fields)`` says what to save, or raises. It sees the radio as it is
        stored now, and no other save comes in between."""
        async with self._lifecycle:
            before = await store.get_radio(radio_id)
            if before is None:
                raise KeyError(radio_id)
            if check is not None:
                fields = await check(before, fields)
            reconnect = any(k in fields for k in ("transport", "address", "port", "enabled"))
            # a save that repeats the connection is no move to another one
            fields = {
                k: v
                for k, v in fields.items()
                if k not in ("transport", "address", "port") or v != before[k]
            }
            moved = any(k in fields for k in ("transport", "address", "port"))
            row = await store.update_radio(radio_id, **fields)
            if row is None:
                raise KeyError(radio_id)
            if not row["is_primary"]:
                link = self.links.get(radio_id)
                if link is not None and not reconnect:
                    link.row = row
                else:
                    soon = bool(row["enabled"])
                    now = "is still starting" if soon else "is switched off"
                    self.no_link[radio_id] = (f"{row['label']} {now}", soon)
                    if link is not None:
                        self.links.pop(radio_id, None)
                        await link.stop()
                    if moved:  # again: the old link may have noted its radio while it stopped
                        await store.forget_identity(radio_id)
                    row = await store.get_radio(radio_id)  # as stored now, not as asked
                    if row is not None and row["enabled"]:
                        await self._start_link(row)
        status = await self.status_of(radio_id)
        _broadcast(status)
        return status

    async def remove(self, radio_id: int) -> None:
        async with self._lifecycle:
            link = self.links.pop(radio_id, None)
            if link is not None:
                await link.stop()
            self.no_link.pop(radio_id, None)
            await store.delete_radio(radio_id)
        _broadcast({"id": radio_id, "removed": True})

    # -------------------------------------------------------------- state
    def _primary_runtime(self):
        from app.services.radio_runtime import radio_runtime

        return radio_runtime

    def primary_online(self) -> bool:
        try:
            rt = self._primary_runtime()
            return _set_up(rt)
        except Exception:
            return False

    async def note_seen(self, radio_id: int) -> None:
        now = _now()
        if radio_id == self.primary_id:
            self._primary_rx = now
        else:
            link = self.links.get(radio_id)
            if link is not None:
                link.last_rx = now
                link.last_packet = now
        if now - self._seen_written.get(radio_id, 0) >= LAST_SEEN_WRITE_EVERY:
            self._seen_written[radio_id] = now
            await store.touch_last_seen(radio_id, now)

    async def note_main_radio(self, mc: Any) -> None:
        """The main radio has connected and nothing it sends is handled yet: note which one
        it is. What another radio learned there is forgotten now, not at the next look at the
        list, so everything this one hears counts for it."""
        info = getattr(mc, "self_info", None)
        key = info.get("public_key") if isinstance(info, dict) else None
        if not isinstance(info, dict) or not isinstance(key, str) or not PUBLIC_KEY.fullmatch(key):
            return
        if self._main_key not in (None, key.lower()):  # what is shown was the one before's
            from app.services.radio_stats import forget_latest_radio_stats

            self._primary_rx = None
            forget_latest_radio_stats()
        self._main_key = key.lower()
        try:
            if self.primary_id is None:  # connected before the manager started
                async with self._lifecycle:
                    if self.primary_id is None:
                        await self._ensure_primary()
            if self.primary_id is not None:
                await note_identity(self.primary_id, key, info.get("name"), _now())
        except Exception:
            logger.warning("Othex: which main radio is connected was not noted", exc_info=True)

    async def _refresh_primary_identity(self) -> None:
        if self.primary_id is None or not self.primary_online():
            return
        try:
            mc = self._primary_runtime().meshcore
            info = (mc.self_info or {}) if mc is not None else {}
        except Exception:
            info = {}
        if info.get("public_key"):
            await note_identity(
                self.primary_id,
                info.get("public_key"),
                info.get("name"),
                self._primary_rx or _now(),
            )
            await store.ensure_profile_name(info.get("name") or "")

    def _decorate(self, row: dict, profile_name: str | None) -> dict:
        d = dict(row)
        if row["is_primary"]:
            d["online"] = self.primary_online()
            d["connecting"] = False
            d["last_error"] = None
            if d["online"]:
                d["last_seen"] = max(d.get("last_seen") or 0, self._primary_rx or _now())
            # Othex: the card's "last packet" is a heard packet, never the connect time
            d["last_packet"] = self._primary_rx if d["online"] else None
            d.update(self._primary_facts())
        else:
            link = self.links.get(row["id"])
            d["online"] = bool(link and link.online)
            d["connecting"] = bool(link and link.connecting and not link.online)
            d["last_error"] = link.last_error if link else None
            if link and link.last_rx:
                d["last_seen"] = max(d.get("last_seen") or 0, link.last_rx)
            d["last_packet"] = link.last_packet if link and link.online else None
            d.update(_link_facts(link))
            d["starting"] = self._starting(row["id"])  # also between two links
            if d["online"] and link is not None:  # a rename the radio took counts at once
                info = getattr(link.mc, "self_info", None) or {}
                if info.get("name") is not None and info.get("public_key") == d.get("pubkey"):
                    d["name"] = info["name"]
        d["name_matches_profile"] = (
            None if not (d.get("name") and profile_name) else d["name"] == profile_name
        )
        return d

    def _primary_facts(self) -> dict:
        """Othex card facts for the main radio: start-up, device, battery and slot use."""
        try:
            rt = self._primary_runtime()
            connected = bool(getattr(rt, "is_connected", False))
            ready = _set_up(rt)
            try:
                used = len({str(k).upper() for k, _ in rt.get_channel_send_cache_snapshot()})
            except Exception:
                used = None
            from app.services.radio_stats import get_latest_radio_stats

            battery = get_latest_radio_stats().get("battery_mv")
            return {
                "ready": ready,
                "sync": (
                    {"stage": "setup", "done": 0, "total": None}
                    if connected and not ready
                    else None
                ),
                "model": getattr(rt, "device_model", None),
                "firmware": getattr(rt, "firmware_version", None)
                or getattr(rt, "firmware_build", None),
                "battery_mv": battery if isinstance(battery, int) and battery > 0 else None,
                "slots_used": used if connected else None,
                "slots_total": getattr(rt, "max_channels", None) if connected else None,
                "contacts_max": getattr(rt, "max_contacts", None) if connected else None,
            }
        except Exception:
            return {}

    async def list_status(self) -> list[dict]:
        await self._refresh_primary_identity()
        profile = await store.get_profile()
        rows = [self._decorate(r, profile["name"]) for r in await store.list_radios()]
        used = await _primary_contacts_on_radio()
        for d in rows:
            if d.get("is_primary"):
                d["contacts_used"] = used if d.get("online") else None
        return rows

    async def status_of(self, radio_id: int) -> dict:
        row = await store.get_radio(radio_id)
        if row is None:
            return {"id": radio_id, "removed": True}
        profile = await store.get_profile()
        return self._decorate(row, profile["name"])

    # -------------------------------------------------------------- picking a radio
    def _online_ids(self) -> list[int]:
        """Online radios, best first: the primary, then by most recent traffic."""
        ids: list[int] = []
        if self.primary_id is not None and self.primary_online():
            ids.append(self.primary_id)
        secondaries = [ln for ln in self.links.values() if ln.online and ln.ready]
        secondaries.sort(key=lambda ln: ln.last_rx or 0, reverse=True)
        ids += [ln.id for ln in secondaries]
        return ids

    def has_radio(self, radio_id: int) -> bool:
        """Is it in the profile, also when it is switched off or still starting?"""
        return radio_id == self.primary_id or radio_id in self.links or radio_id in self.no_link

    def _without_link(self, radio_id: int) -> HTTPException:
        if radio_id in self.no_link:
            return HTTPException(status_code=423, detail=self.no_link[radio_id][0])
        return HTTPException(status_code=404, detail="No such radio in this profile")

    def runtime_for(self, radio_id: int):
        if radio_id == self.primary_id:
            return self._primary_runtime()
        link = self.links.get(radio_id)
        if link is None:
            raise self._without_link(radio_id)
        return link.runtime

    def _starting(self, radio_id: int | None) -> bool:
        """Will it take a message soon: connected but not ready yet, or between two links?"""
        if radio_id is None:
            return False
        if radio_id == self.primary_id:
            linked = getattr(self._primary_runtime(), "is_connected", False) is True
            return linked and not self.primary_online()
        link = self.links.get(radio_id)
        if link is None:
            return self.no_link.get(radio_id, ("", False))[1]
        return bool(link.online and not link.ready)

    def _check_chosen(self, radio_id: int) -> int:
        if radio_id == self.primary_id:
            if not self.primary_online():
                now = "is still starting" if self._starting(radio_id) else "is offline"
                raise HTTPException(status_code=423, detail=f"The main radio {now}")
            return radio_id
        link = self.links.get(radio_id)
        if link is None:
            raise self._without_link(radio_id)
        if not link.online:
            raise HTTPException(status_code=423, detail=f"{link.label} is offline")
        if not link.ready:  # its routes and channel slots are still being read
            raise HTTPException(status_code=423, detail=f"{link.label} is still starting")
        return radio_id

    def _none_ready(self) -> HTTPException:
        """No radio takes a message now: the reason of one that soon will, if there is one."""
        for radio_id in [self.primary_id, *self.links, *self.no_link]:
            if radio_id is not None and self._starting(radio_id):
                try:
                    self._check_chosen(radio_id)
                except HTTPException as why:
                    return why
        return HTTPException(status_code=423, detail="No radio is online")

    def connected_pubkey(self, radio_id: int) -> str | None:
        """Public key of the radio connected for ``radio_id`` right now, if known."""
        if radio_id == self.primary_id:
            try:
                mc = self._primary_runtime().meshcore
                info = (mc.self_info or {}) if mc is not None else {}
            except Exception:
                return None
            key = info.get("public_key") if isinstance(info, dict) else None
            return key.lower() if isinstance(key, str) and key else None
        link = self.links.get(radio_id)
        return link.pubkey if link is not None else None

    def channel_slot_of(self, radio_id: int, channel_key: str) -> int | None:
        """The slot ``radio_id`` holds the channel in, from its last slot read (no radio access)."""
        key = channel_key.upper()
        if radio_id == self.primary_id:
            try:
                for k, slot in self._primary_runtime().get_channel_send_cache_snapshot():
                    if str(k).upper() == key:
                        return int(slot)
            except Exception:
                return None
            return None
        link = self.links.get(radio_id)
        if link is None:
            return None
        slot = {str(k).upper(): v for k, v in dict(link.slot_by_key).items()}.get(key)
        return int(slot) if slot is not None else None

    def rank_for_channel(self, channel_key: str | None = None) -> list[int]:
        """Online radios, best first; with a channel, the radios holding it in a slot lead.

        Ranking only: the send still checks the slot on the radio it lands on.
        """
        ids = self._online_ids()
        if not channel_key:
            return ids
        holding = [i for i in ids if self.channel_slot_of(i, channel_key) is not None]
        return holding + [i for i in ids if i not in holding]

    def pick_for_channel(self, radio_id: int | None = None, channel_key: str | None = None) -> int:
        if radio_id is not None:
            return self._check_chosen(radio_id)
        ids = self.rank_for_channel(channel_key)
        if not ids:
            raise self._none_ready()
        return ids[0]

    async def pick_for_dm(self, contact_key: str, radio_id: int | None = None) -> int:
        """The online radio with the freshest path to the contact (else the best one)."""
        if radio_id is not None:
            return self._check_chosen(radio_id)
        ids = self._online_ids()
        if not ids:
            raise self._none_ready()
        await self._refresh_primary_identity()  # another main radio: its own routes only
        fresh = await store.contact_freshness(contact_key, self.primary_id)
        ranked = sorted(ids, key=lambda i: (fresh.get(i, 0), -ids.index(i)), reverse=True)
        return ranked[0]

    async def contact_now(self, contact, radio_id: int | None):
        """The contact as it is stored now, for a send that has the radio: while it waited,
        another radio may have come there, and the routes of the one before are gone."""
        from app.repository import ContactRepository

        if radio_id == self.primary_id:
            await self._refresh_primary_identity()
        fresh = await ContactRepository.get_by_key(contact.public_key)
        if fresh is None:
            raise HTTPException(status_code=404, detail="Contact not found")
        return await self.contact_for_radio(fresh, radio_id)

    async def contact_for_radio(self, contact, radio_id: int | None):
        """Contact as THIS radio should address it: its own learned route or flood."""
        if radio_id is None or radio_id == self.primary_id:
            return contact
        route = await store.get_radio_contact(radio_id, contact.public_key)
        path: str | None = None
        plen = -1
        mode = -1
        if (
            route is not None
            and route.get("out_path_len") is not None
            and route["out_path_len"] >= 0
        ):
            path, plen = route["out_path"], route["out_path_len"]
            mode = route["out_path_hash_mode"] if route["out_path_hash_mode"] is not None else -1
        return contact.model_copy(
            update={
                "direct_path": path,
                "direct_path_len": plen,
                "direct_path_hash_mode": mode,
                "route_override_path": None,
                "route_override_len": None,
                "route_override_hash_mode": None,
            }
        )


manager = ProfileRadios()
