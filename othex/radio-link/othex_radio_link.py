#!/usr/bin/env python3
"""othex-radio-link: serve a MeshCore companion radio (BLE or USB serial) as a
TCP companion endpoint, so a remote server can use its plain TCP transport.

Wire format on the TCP side is the same as MeshCore's serial / Wi-Fi companion:
  app -> radio:  '<' + uint16 LE length + frame
  radio -> app:  '>' + uint16 LE length + frame
Over BLE (Nordic UART service) each write / notify is exactly one frame, so the
link only adds or strips that 3-byte header.

Safety:
  * listens only on loopback or on an address that is assigned to this
    machine's Tailscale interface; wildcard and LAN addresses are refused, and
    if the Tailscale interface cannot be identified nothing is opened
  * accepts only peers on the allow-list (127.0.0.1 by default; add the
    server's Tailscale IP to let it in)
  * one client at a time (a new allowed client replaces the old one, so a
    server that lost a half-open socket can always get back in); the old
    session is cancelled and can no longer reach the radio
  * frames from the client larger than the firmware's 176-byte limit, or not
    framed correctly, drop the connection
  * frames to the client wait in a small bounded queue; a client that stops
    reading is dropped instead of letting memory grow
  * --read-only (default ON) lets through only commands that read from the
    radio; anything that would transmit or change settings gets an error
    frame back and is logged. Turn it off with --allow-transmit.

Standard library only, plus `bleak` for BLE and `pyserial` for USB serial.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import collections
import contextlib
import getpass
import ipaddress
import json
import logging
import logging.handlers
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

VERSION = "1.0.0"
LOG = logging.getLogger("othex-radio-link")

NUS_SERVICE = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
NUS_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  # we write here
NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  # radio notifies here

MAX_FRAME = 300  # radio -> app (serial): firmware MAX_FRAME_SIZE is 176; leave headroom
MAX_CMD_FRAME = 176  # app -> radio: firmware MAX_FRAME_SIZE (BaseSerialInterface.h)
SEND_TIMEOUT = 15.0  # seconds one write to the radio may take before the session is dropped

# Companion command codes (firmware examples/companion_radio/MyMesh.cpp)
CMD_NAMES = {
    1: "APP_START",
    2: "SEND_TXT_MSG",
    3: "SEND_CHANNEL_TXT_MSG",
    4: "GET_CONTACTS",
    5: "GET_DEVICE_TIME",
    6: "SET_DEVICE_TIME",
    7: "SEND_SELF_ADVERT",
    8: "SET_ADVERT_NAME",
    9: "ADD_UPDATE_CONTACT",
    10: "SYNC_NEXT_MESSAGE",
    11: "SET_RADIO_PARAMS",
    12: "SET_RADIO_TX_POWER",
    13: "RESET_PATH",
    14: "SET_ADVERT_LATLON",
    15: "REMOVE_CONTACT",
    16: "SHARE_CONTACT",
    17: "EXPORT_CONTACT",
    18: "IMPORT_CONTACT",
    19: "REBOOT",
    20: "GET_BATT_AND_STORAGE",
    21: "SET_TUNING_PARAMS",
    22: "DEVICE_QUERY",
    23: "EXPORT_PRIVATE_KEY",
    24: "IMPORT_PRIVATE_KEY",
    25: "SEND_RAW_DATA",
    26: "SEND_LOGIN",
    27: "SEND_STATUS_REQ",
    28: "HAS_CONNECTION",
    29: "LOGOUT",
    30: "GET_CONTACT_BY_KEY",
    31: "GET_CHANNEL",
    32: "SET_CHANNEL",
    33: "SIGN_START",
    34: "SIGN_DATA",
    35: "SIGN_FINISH",
    36: "SEND_TRACE_PATH",
    37: "SET_DEVICE_PIN",
    38: "SET_OTHER_PARAMS",
    39: "SEND_TELEMETRY_REQ",
    40: "GET_CUSTOM_VARS",
    41: "SET_CUSTOM_VAR",
    42: "GET_ADVERT_PATH",
    43: "GET_TUNING_PARAMS",
    50: "SEND_BINARY_REQ",
    51: "FACTORY_RESET",
    52: "SEND_PATH_DISCOVERY_REQ",
    54: "SET_FLOOD_SCOPE_KEY",
    55: "SEND_CONTROL_DATA",
    56: "GET_STATS",
    57: "SEND_ANON_REQ",
    58: "SET_AUTOADD_CONFIG",
    59: "GET_AUTOADD_CONFIG",
    60: "GET_ALLOWED_REPEAT_FREQ",
    61: "SET_PATH_HASH_MODE",
    62: "SEND_CHANNEL_DATA",
    63: "SET_DEFAULT_FLOOD_SCOPE",
    64: "GET_DEFAULT_FLOOD_SCOPE",
    65: "SEND_RAW_PACKET",
    66: "RUN_CLI_COMMAND",
}

# Commands that only read from the radio: no RF transmit, no settings change.
# APP_START only identifies the client app; SYNC_NEXT_MESSAGE pops the offline
# queue (that is the point: the archive must receive those messages).
READ_ONLY_COMMANDS = frozenset({1, 4, 5, 10, 20, 22, 23, 28, 30, 31, 40, 42, 43, 56, 59, 60, 64})

# Longest frame each read command may have in read-only mode (command byte
# included). Taken from the firmware's parsing and meshcore_py's encoders; a
# longer frame is malformed. APP_START carries a free-form app name, so it is
# bounded only by MAX_CMD_FRAME.
READ_COMMAND_MAX_LEN = {
    4: 5,  # GET_CONTACTS + optional uint32 'since'
    5: 1,
    10: 1,
    20: 1,
    22: 2,  # DEVICE_QUERY + app protocol version
    23: 1,
    28: 33,  # HAS_CONNECTION (+ public key)
    30: 33,  # GET_CONTACT_BY_KEY + public key
    31: 2,  # GET_CHANNEL + index
    40: 1,
    42: 34,  # GET_ADVERT_PATH + reserved + public key
    43: 1,
    56: 2,  # GET_STATS + stats type
    59: 1,
    60: 1,
    64: 1,
}

RESP_CODE_ERR = 1
ERR_CODE_UNSUPPORTED_CMD = 1
ERR_CODE_ILLEGAL_ARG = 6


def cmd_name(code: int) -> str:
    return CMD_NAMES.get(code, f"CMD_{code}")


# --------------------------------------------------------------------------- framing


class FrameError(ValueError):
    """A strict decoder saw bytes that are not a valid frame."""


class FrameDecoder:
    """Turns a byte stream of `<marker> len16 frame` records into frames.

    Lenient (radio side): junk before a marker is skipped (radios sometimes
    print console text on the same UART) and oversized lengths reset the parser.
    Strict (client side): junk, a zero length or a length over max_frame raises
    FrameError, so the caller drops the connection instead of guessing where
    the next frame starts.
    """

    def __init__(self, marker: bytes, max_frame: int = MAX_FRAME, strict: bool = False) -> None:
        self.marker = marker[0]
        self.max_frame = max_frame
        self.strict = strict
        self.buf = bytearray()
        self.junk_bytes = 0

    def feed(self, data: bytes) -> list[bytes]:
        self.buf.extend(data)
        out: list[bytes] = []
        while True:
            idx = self.buf.find(bytes([self.marker]))
            if self.strict and self.buf and idx != 0:
                raise FrameError("bytes outside a frame")
            if idx < 0:
                self.junk_bytes += len(self.buf)
                self.buf.clear()
                return out
            if idx:
                self.junk_bytes += idx
                del self.buf[:idx]
            if len(self.buf) < 3:
                return out
            size = int.from_bytes(self.buf[1:3], "little")
            if self.strict and (size == 0 or size > self.max_frame):
                raise FrameError(f"frame length {size} (limit {self.max_frame})")
            if size == 0 or size > self.max_frame:
                # not a real header: drop the marker byte and rescan
                self.junk_bytes += 1
                del self.buf[:1]
                continue
            if len(self.buf) < 3 + size:
                return out
            out.append(bytes(self.buf[3 : 3 + size]))
            del self.buf[: 3 + size]


def encode_frame(marker: bytes, frame: bytes) -> bytes:
    if not frame or len(frame) > 0xFFFF:
        raise ValueError("bad frame length")
    return marker + len(frame).to_bytes(2, "little") + frame


TO_RADIO = b"<"
FROM_RADIO = b">"


# --------------------------------------------------------------------------- backends

FrameSink = Callable[[bytes], None]
StateSink = Callable[[bool, str], None]


class RadioBackend:
    """Owns the connection to the radio and keeps it up."""

    name = "radio"

    def __init__(self) -> None:
        self.connected = False
        self.on_frame: FrameSink = lambda f: None
        self.on_state: StateSink = lambda up, why: None
        self.detail = ""

    def _set_state(self, up: bool, why: str) -> None:
        if up != self.connected:
            self.connected = up
            self.on_state(up, why)

    async def run(self) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    async def send(self, frame: bytes) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    async def close(self) -> None:
        return None


class Backoff:
    def __init__(self, first: float = 2.0, top: float = 30.0) -> None:
        self.first, self.top, self.cur = first, top, first

    def reset(self) -> None:
        self.cur = self.first

    async def wait(self) -> None:
        await asyncio.sleep(self.cur)
        self.cur = min(self.top, self.cur * 2)


PAIRING_HINT = (
    "the radio is not paired with this computer. Pair it once: Start menu > Othex Mesh Bridge > "
    "Pair radio (or: python othex_radio_link.py --pair), and type the PIN shown on the radio's screen"
)


def _is_pairing_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "insufficient encryption" in text or "insufficient authentication" in text


async def windows_is_paired(address: str) -> bool | None:
    """True/False on Windows when the bond state is readable, else None."""
    if sys.platform != "win32" or not address:
        return None
    try:
        from winrt.windows.devices.bluetooth import BluetoothLEDevice  # noqa: PLC0415
        from winrt.windows.devices.enumeration import DeviceInformation  # noqa: PLC0415

        dev = await BluetoothLEDevice.from_bluetooth_address_async(
            int(address.replace(":", ""), 16)
        )
        if dev is None:
            return None
        info = await DeviceInformation.create_from_id_async(dev.device_information.id)
        return bool(info.pairing.is_paired)
    except Exception as exc:  # noqa: BLE001
        LOG.debug("pair-state check failed: %s", exc)
        return None


def _same_pin(shown: str | None, typed: str) -> bool:
    shown = "".join(str(shown or "").split())
    typed = "".join(typed.split())
    if not shown or not typed:
        return False
    if shown == typed:
        return True
    return shown.isdigit() and typed.isdigit() and int(shown) == int(typed)


def pairing_decision(kind: str, shown_pin: str | None, pin: str) -> str:
    """What to do with a Windows pairing request: 'pin', 'accept' or 'decline'.

    PROVIDE_PIN: answer with the PIN the user typed from the radio's screen.
    CONFIRM_PIN_MATCH: accept only when the PIN Windows shows equals that PIN.
    Anything else (CONFIRM_ONLY "just works", passwords, ...) is declined: the
    radio always shows a PIN, so an unauthenticated ceremony is not the radio.
    """
    if kind == "PROVIDE_PIN":
        return "pin" if pin else "decline"
    if kind == "CONFIRM_PIN_MATCH":
        return "accept" if _same_pin(shown_pin, pin) else "decline"
    return "decline"


def _enum_name(value) -> str:
    name = getattr(value, "name", None)
    return str(name) if name else str(value)


async def windows_pair(address: str, pin: str) -> int:
    """Bond Windows with the radio using the PIN shown on its screen."""
    from winrt.windows.devices.bluetooth import BluetoothLEDevice  # noqa: PLC0415
    from winrt.windows.devices.enumeration import (  # noqa: PLC0415
        DeviceInformation,
        DevicePairingKinds,
        DevicePairingProtectionLevel,
    )

    dev = await BluetoothLEDevice.from_bluetooth_address_async(int(address.replace(":", ""), 16))
    if dev is None:
        print(f"Radio {address} not found. Is it on and not connected to a phone?")
        return 2
    info = await DeviceInformation.create_from_id_async(dev.device_information.id)
    if info.pairing.is_paired:
        print("Already paired. Nothing to do.")
        return 0
    custom = info.pairing.custom

    def on_request(_sender, args):
        kind = args.pairing_kind
        if kind == DevicePairingKinds.PROVIDE_PIN:
            kind_name = "PROVIDE_PIN"
        elif kind == DevicePairingKinds.CONFIRM_PIN_MATCH:
            kind_name = "CONFIRM_PIN_MATCH"
        else:
            kind_name = _enum_name(kind)
        shown = None
        if kind_name == "CONFIRM_PIN_MATCH":
            shown = getattr(args, "pin", None)
        action = pairing_decision(kind_name, shown, pin)
        if action == "pin":
            try:
                args.accept_with_pin(pin)
            except AttributeError:
                args.accept(pin)
        elif action == "accept":
            args.accept()
        elif kind_name == "CONFIRM_PIN_MATCH":
            # args is left unaccepted, which declines the request
            print("Declined: the PIN Windows shows does not match the PIN you typed.")
        else:
            print(f"Declined an unexpected pairing request ({kind_name}).")

    token = custom.add_pairing_requested(on_request)
    try:
        kinds = DevicePairingKinds.PROVIDE_PIN | DevicePairingKinds.CONFIRM_PIN_MATCH
        result = await custom.pair_with_protection_level_async(
            kinds, DevicePairingProtectionLevel.ENCRYPTION_AND_AUTHENTICATION
        )
    finally:
        custom.remove_pairing_requested(token)
    status = getattr(result.status, "name", str(result.status))
    print(f"Pairing result: {status}")
    return 0 if status in ("PAIRED", "ALREADY_PAIRED") else 1


class BleBackend(RadioBackend):
    name = "ble"

    def __init__(
        self, address: str = "", device_name: str = "", scan_timeout: float = 12.0
    ) -> None:
        super().__init__()
        if not address and not device_name:
            raise ValueError("BLE needs --ble-address or --ble-name")
        self.address = address
        self.device_name = device_name
        self.scan_timeout = scan_timeout
        self._client = None
        self._write_lock = asyncio.Lock()
        self._gone: asyncio.Event | None = None
        self._stop = False
        self.needs_pairing = False

    async def _find(self):
        from bleak import BleakScanner

        if self.address:
            dev = await BleakScanner.find_device_by_address(self.address, timeout=self.scan_timeout)
            return dev
        want = self.device_name.lower()
        return await BleakScanner.find_device_by_filter(
            lambda d, ad: bool(d.name) and want in d.name.lower(), timeout=self.scan_timeout
        )

    async def run(self) -> None:
        from bleak import BleakClient

        backoff = Backoff()
        target = self.address or f"name~{self.device_name}"
        while not self._stop:
            client = None
            try:
                dev = await self._find()
                if dev is None:
                    self.detail = f"not seen: {target}"
                    LOG.info("BLE radio %s not seen (is it on, and free of other phones?)", target)
                    await backoff.wait()
                    continue
                gone = asyncio.Event()
                self._gone = gone
                loop = asyncio.get_running_loop()

                def _disc(_c, _gone=gone, _loop=loop):
                    _loop.call_soon_threadsafe(_gone.set)

                client = BleakClient(dev, disconnected_callback=_disc, timeout=20.0)
                await client.connect()
                self._client = client
                if await windows_is_paired(dev.address) is False:
                    self.needs_pairing = True
                    self.detail = "needs pairing"
                    LOG.warning("BLE radio %s: %s", dev.address, PAIRING_HINT)
                    await asyncio.sleep(50)  # stay quiet; checked again after the backoff
                    continue
                self.needs_pairing = False

                def _notify(_char, data: bytearray, _loop=loop):
                    frame = bytes(data)
                    if frame:
                        _loop.call_soon_threadsafe(self.on_frame, frame)

                await client.start_notify(NUS_TX, _notify)
                self.detail = f"{dev.name or ''} {dev.address}".strip()
                backoff.reset()
                self._set_state(True, f"BLE connected {self.detail}")
                await gone.wait()
                self._set_state(False, "BLE link dropped")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # bleak raises many types across platforms
                self.detail = f"error: {exc}"
                LOG.warning("BLE connect failed: %s", exc)
                self._set_state(False, f"BLE error: {exc}")
            finally:
                self._client = None
                if client is not None:
                    with contextlib.suppress(Exception):
                        await client.disconnect()
            if not self._stop:
                await backoff.wait()

    async def send(self, frame: bytes) -> None:
        client = self._client
        if client is None or not self.connected:
            raise ConnectionError("radio not connected")
        async with self._write_lock:
            try:
                await client.write_gatt_char(NUS_RX, frame, response=True)
            except Exception as exc:
                if _is_pairing_error(exc):
                    self.needs_pairing = True
                    LOG.warning("BLE write refused: %s", PAIRING_HINT)
                    if self._gone is not None:
                        self._gone.set()
                raise

    async def close(self) -> None:
        self._stop = True
        client = self._client
        if client is not None:
            with contextlib.suppress(Exception):
                await client.disconnect()


class SerialBackend(RadioBackend):
    """USB serial companion: the radio already speaks the '<'/'>' framing."""

    name = "serial"

    def __init__(self, port: str, baud: int = 115200, no_reset: bool = True) -> None:
        super().__init__()
        self.port = port
        self.baud = baud
        self.no_reset = no_reset
        self._ser = None
        self._stop = False
        self._write_lock = asyncio.Lock()

    def _open(self):
        import serial  # pyserial

        ser = serial.Serial()
        ser.port = self.port
        ser.baudrate = self.baud
        ser.timeout = 0.2
        ser.write_timeout = 2
        if self.no_reset:
            # Do not toggle DTR/RTS on open: on ESP32 boards that resets the radio.
            ser.dtr = False
            ser.rts = False
        ser.open()
        return ser

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        backoff = Backoff()
        while not self._stop:
            try:
                ser = await loop.run_in_executor(None, self._open)
            except Exception as exc:
                self.detail = f"cannot open {self.port}: {exc}"
                LOG.info("serial %s not available: %s", self.port, exc)
                await backoff.wait()
                continue
            self._ser = ser
            self.detail = f"{self.port} @ {self.baud}"
            backoff.reset()
            self._set_state(True, f"serial open {self.detail}")
            dec = FrameDecoder(FROM_RADIO)
            try:
                while not self._stop:
                    data = await loop.run_in_executor(None, lambda s=ser: s.read(s.in_waiting or 1))
                    if data:
                        for frame in dec.feed(data):
                            self.on_frame(frame)
            except Exception as exc:
                LOG.warning("serial read failed: %s", exc)
            finally:
                self._ser = None
                with contextlib.suppress(Exception):
                    ser.close()
                self._set_state(False, "serial closed")
            if not self._stop:
                await backoff.wait()

    async def send(self, frame: bytes) -> None:
        ser = self._ser
        if ser is None or not self.connected:
            raise ConnectionError("radio not connected")
        data = encode_frame(TO_RADIO, frame)
        loop = asyncio.get_running_loop()
        async with self._write_lock:
            await loop.run_in_executor(None, ser.write, data)

    async def close(self) -> None:
        self._stop = True


class FakeBackend(RadioBackend):
    """In-process radio emulator (fake_radio.py) for tests and demos."""

    name = "fake"

    def __init__(self, state_path: str = "", traffic: bool = True, seed: int | None = None) -> None:
        super().__init__()
        here = Path(__file__).resolve().parent
        if str(here) not in sys.path:
            sys.path.insert(0, str(here))
        from fake_radio import FakeRadio  # noqa: PLC0415

        self.radio = FakeRadio(state_path=state_path or None, seed=seed)
        self.traffic = traffic
        self._stop = False

    async def run(self) -> None:
        self.radio.set_sink(lambda f: self.on_frame(f))
        self.detail = f"fake radio '{self.radio.name}'"
        self._set_state(True, "fake radio up")
        if self.traffic:
            await self.radio.run_traffic()
        else:
            while not self._stop:
                await asyncio.sleep(3600)

    async def send(self, frame: bytes) -> None:
        if not self.connected:
            raise ConnectionError("radio not connected")
        await self.radio.handle_command(frame)

    async def close(self) -> None:
        self._stop = True


# --------------------------------------------------------------------------- TCP side


def _set_keepalive(sock: socket.socket) -> None:
    with contextlib.suppress(Exception):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, "SIO_KEEPALIVE_VALS"):
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 20000, 5000))  # type: ignore[attr-defined]
        else:
            for opt, val in (("TCP_KEEPIDLE", 20), ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 4)):
                if hasattr(socket, opt):
                    sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, opt), val)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


@dataclass
class Stats:
    started: float = field(default_factory=time.time)
    frames_to_radio: int = 0
    frames_from_radio: int = 0
    frames_dropped_no_client: int = 0
    blocked: int = 0
    rejected_peers: int = 0
    client_sessions: int = 0
    slow_clients_dropped: int = 0


def _abort_quietly(transport: asyncio.BaseTransport) -> None:
    with contextlib.suppress(Exception):
        transport.abort()  # type: ignore[attr-defined]


# Outgoing frames waiting for one client. Radio frames are small and few, so a
# client that lets this much pile up has stopped reading and is dropped.
OUT_QUEUE_FRAMES = 256
OUT_QUEUE_BYTES = 64 * 1024
DRAIN_TIMEOUT = 10.0  # seconds a client may take to accept queued bytes


class Client:
    """One TCP session. Frames to the client go through a bounded queue that a
    writer task empties; a client that stops reading is cut off."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        peer: str,
        generation: int = 0,
    ) -> None:
        self.reader, self.writer, self.peer = reader, writer, peer
        self.generation = generation
        self.task: asyncio.Task | None = None
        self.since = time.time()
        self.queue: collections.deque[bytes] = collections.deque()
        self.queued_bytes = 0
        self.closed = False
        self.stalled = False
        self._wake = asyncio.Event()
        self._writer_task: asyncio.Task | None = None

    def start_writer(self) -> None:
        self._writer_task = asyncio.create_task(self._pump())

    def write_frame(self, frame: bytes) -> bool:
        """Queue one frame for the client. False if it was not queued."""
        if self.closed or self.writer.is_closing():
            return False
        data = encode_frame(FROM_RADIO, frame)
        if len(self.queue) >= OUT_QUEUE_FRAMES or self.queued_bytes + len(data) > OUT_QUEUE_BYTES:
            self.drop_stalled(f"{len(self.queue)} frames waiting")
            return False
        self.queue.append(data)
        self.queued_bytes += len(data)
        self._wake.set()
        return True

    async def _pump(self) -> None:
        try:
            while not self.closed:
                await self._wake.wait()
                self._wake.clear()
                while self.queue and not self.closed:
                    data = self.queue.popleft()
                    self.queued_bytes -= len(data)
                    self.writer.write(data)
                    await asyncio.wait_for(self.writer.drain(), DRAIN_TIMEOUT)
        except TimeoutError:
            self.drop_stalled(f"not reading for {DRAIN_TIMEOUT:g} s")
        except (ConnectionError, OSError):
            self.close()

    def drop_stalled(self, why: str) -> None:
        """Cut off a client that stopped reading, without waiting on its socket."""
        if self.closed:
            return
        LOG.warning("dropping client %s: %s", self.peer, why)
        self.stalled = True
        self._shut()
        with contextlib.suppress(Exception):
            self.writer.transport.abort()

    def close(self) -> None:
        if self.closed:
            return
        self._shut()
        with contextlib.suppress(Exception):
            self.writer.close()
            # close() waits for unsent bytes; do not wait forever on a peer that never reads
            asyncio.get_running_loop().call_later(
                DRAIN_TIMEOUT, _abort_quietly, self.writer.transport
            )

    def _shut(self) -> None:
        self.closed = True
        self.queue.clear()
        self.queued_bytes = 0
        task = self._writer_task
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()


class Link:
    def __init__(
        self,
        backend: RadioBackend,
        listen: list[str],
        port: int,
        allow: list[str],
        read_only: bool = True,
        status_path: str = "",
        tailscale_lookup: Callable[[], set[str]] | None = None,
    ) -> None:
        for host in listen:
            check_listen(host)  # raises ListenError for wildcard / non-tailnet addresses
        self.backend = backend
        self.listen = listen
        self.tailscale_lookup = tailscale_lookup or tailscale_addresses
        self.port = port
        self.allow = [parse_allow(a) for a in allow]
        if not isinstance(read_only, bool):
            raise TypeError("read_only must be True or False")
        self.read_only = read_only
        self.status_path = status_path
        self.client: Client | None = None
        self.generation = 0
        # Held for every radio write and for a client handover, so a replaced
        # session can never write after the new one has taken over.
        self._handover = asyncio.Lock()
        self.stats = Stats()
        self.listeners: dict[str, asyncio.Server] = {}  # bound address -> server
        backend.on_frame = self._from_radio
        backend.on_state = self._radio_state

    # ---- radio events
    def _from_radio(self, frame: bytes) -> None:
        self.stats.frames_from_radio += 1
        client = self.client
        if client is None:
            self.stats.frames_dropped_no_client += 1
            return
        try:
            client.write_frame(frame)  # queued; a client that stopped reading is cut off
        except Exception as exc:
            LOG.warning("write to %s failed: %s", client.peer, exc)

    def _radio_state(self, up: bool, why: str) -> None:
        LOG.info("radio %s: %s", "UP" if up else "DOWN", why)
        if not up and self.client is not None:
            # make the server notice at once; it reconnects and resyncs later
            LOG.info("closing client %s because the radio went away", self.client.peer)
            self.client.close()
        self.write_status()

    # ---- access control
    def peer_allowed(self, ip: str) -> bool:
        try:
            addr = ipaddress.ip_address(ip.split("%")[0])
        except ValueError:
            return False
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return any(addr in net for net in self.allow)

    def filter_command(self, frame: bytes) -> bytes | None:
        """Return an error reply if this command must not reach the radio."""
        if not self.read_only:
            return None
        code = frame[0]
        if code not in READ_ONLY_COMMANDS:
            return bytes([RESP_CODE_ERR, ERR_CODE_UNSUPPORTED_CMD])
        if len(frame) > READ_COMMAND_MAX_LEN.get(code, MAX_CMD_FRAME):
            return bytes([RESP_CODE_ERR, ERR_CODE_ILLEGAL_ARG])
        return None

    # ---- sessions
    def is_active(self, client: Client) -> bool:
        return self.client is client and client.generation == self.generation

    def _retire(self, old: Client) -> None:
        """Close a replaced session and cancel its handler."""
        old.close()
        task = old.task
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    async def _forward(self, client: Client, frame: bytes) -> bool:
        """Send one frame to the radio for this session. False = end the session."""
        async with self._handover:
            if not self.is_active(client):
                LOG.info("dropped %s from replaced client %s", cmd_name(frame[0]), client.peer)
                return False
            self.stats.frames_to_radio += 1
            try:
                await asyncio.wait_for(self.backend.send(frame), SEND_TIMEOUT)
            except Exception as exc:
                LOG.warning("send %s to radio failed: %s", cmd_name(frame[0]), exc)
                return False
        return True

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername") or ("?", 0)
        ip = str(peer[0])
        if not self.peer_allowed(ip):
            self.stats.rejected_peers += 1
            LOG.warning("refused connection from %s (not on the allow-list)", ip)
            writer.close()
            return
        if not self.backend.connected:
            LOG.info("refused %s: radio not connected yet (%s)", ip, self.backend.detail)
            writer.close()
            return
        sock = writer.get_extra_info("socket")
        if sock is not None:
            _set_keepalive(sock)
        # Wait for any radio write in flight, then take over in one step.
        async with self._handover:
            old = self.client
            if old is not None:
                LOG.info("new client %s replaces %s", ip, old.peer)
                self._retire(old)
            self.generation += 1
            client = Client(reader, writer, ip, self.generation)
            client.task = asyncio.current_task()
            client.start_writer()
            self.client = client
        self.stats.client_sessions += 1
        LOG.info("client %s connected", ip)
        self.write_status()
        dec = FrameDecoder(TO_RADIO, max_frame=MAX_CMD_FRAME, strict=True)
        try:
            while self.is_active(client):
                data = await reader.read(4096)
                if not data:
                    break
                try:
                    frames = dec.feed(data)
                except FrameError as exc:
                    self.stats.blocked += 1
                    LOG.warning("dropping client %s: malformed frame (%s)", ip, exc)
                    break
                ok = True
                for frame in frames:
                    if not self.is_active(client):
                        ok = False
                        break
                    err = self.filter_command(frame)
                    if err is not None:
                        self.stats.blocked += 1
                        LOG.info(
                            "blocked %s, %d bytes (read-only link)", cmd_name(frame[0]), len(frame)
                        )
                        client.write_frame(err)
                        continue
                    if not await self._forward(client, frame):
                        ok = False
                        break
                if not ok:
                    break
        except (ConnectionError, asyncio.IncompleteReadError, OSError):
            pass
        finally:
            client.close()
            if self.client is client:
                self.client = None
                if client.stalled:
                    self.stats.slow_clients_dropped += 1
                LOG.info("client %s disconnected", ip)
            self.write_status()

    # ---- listeners
    @property
    def servers(self) -> list[asyncio.Server]:
        return list(self.listeners.values())

    @property
    def bound(self) -> list[str]:
        return list(self.listeners)

    async def _serve(self, addr: str) -> asyncio.Server:
        return await asyncio.start_server(self._handle, addr, self.port, reuse_address=True)

    async def bind(self) -> bool:
        """Match the listeners to the addresses the listen entries resolve to now:
        bind new ones, close ones no longer on the Tailscale interface (an address
        change). Sessions already connected are kept. True when every entry is bound."""
        found: set[str] = set()
        lookup_ok = True
        if any(check_listen(h) != "loopback" for h in self.listen):
            # ask the system once per pass, off the event loop (it may run a subprocess)
            try:
                found = set(await asyncio.to_thread(self.tailscale_lookup))
            except Exception as exc:  # noqa: BLE001
                lookup_ok = False
                LOG.warning("cannot read the Tailscale interface: %s", exc)
        wanted: list[str] = []
        complete = True
        for host in self.listen:
            addr = resolve_listen(host, lambda: found)
            if not addr:
                complete = False
                LOG.warning(
                    "listen address %s is not on this machine's Tailscale interface (yet);"
                    " not listening there, will check again",
                    host,
                )
                continue
            if addr not in wanted:
                wanted.append(addr)
        if lookup_ok:  # never close listeners on a failed lookup
            for addr in [a for a in self.listeners if a not in wanted]:
                self.listeners.pop(addr).close()
                LOG.info("stopped listening on %s:%d (address no longer here)", addr, self.port)
        for addr in wanted:
            if addr in self.listeners:
                continue
            try:
                srv = await self._serve(addr)
            except OSError as exc:
                complete = False
                LOG.warning("cannot listen on %s:%d: %s", addr, self.port, exc)
                continue
            self.listeners[addr] = srv
            LOG.info("listening on %s:%d", addr, self.port)
        self.write_status()
        return complete

    async def keep_bound(self, first: bool = True) -> None:
        """Re-check the listen addresses: every 15 s while one is missing, else every 60 s."""
        complete = first
        while True:
            await asyncio.sleep(60 if complete else 15)
            complete = await self.bind()

    def status(self) -> dict:
        s = self.stats
        return {
            "version": VERSION,
            "pid": os.getpid(),
            "backend": self.backend.name,
            "radio_connected": self.backend.connected,
            "radio": self.backend.detail,
            "needs_pairing": bool(getattr(self.backend, "needs_pairing", False)),
            "listening": [f"{a}:{self.port}" for a in self.bound],
            "client": self.client.peer if self.client else None,
            "read_only": self.read_only,
            "frames_to_radio": s.frames_to_radio,
            "frames_from_radio": s.frames_from_radio,
            "blocked_commands": s.blocked,
            "rejected_peers": s.rejected_peers,
            "client_sessions": s.client_sessions,
            "slow_clients_dropped": s.slow_clients_dropped,
            "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def write_status(self) -> None:
        if not self.status_path:
            return
        with contextlib.suppress(Exception):
            tmp = self.status_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.status(), fh, indent=1)
            os.replace(tmp, self.status_path)

    async def _status_loop(self) -> None:
        while True:
            await asyncio.sleep(10)
            self.write_status()

    async def run(self) -> None:
        complete = await self.bind()
        tasks = [
            asyncio.create_task(self.backend.run()),
            asyncio.create_task(self.keep_bound(complete)),
            asyncio.create_task(self._status_loop()),
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()
            for srv in self.servers:
                srv.close()
            self.listeners.clear()
            await self.backend.close()


TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")
TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
LISTEN_KEYWORDS = ("tailscale", "auto")


class ListenError(ValueError):
    """A listen address the bridge must never use."""


def _parse_ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(str(text).strip().split("%")[0])
    except ValueError:
        return None


def in_tailnet(text: str) -> bool:
    addr = _parse_ip(text)
    if addr is None:
        return False
    return addr in (TAILNET_V4 if addr.version == 4 else TAILNET_V6)


def tailscale_iface_addresses(pairs: Iterable[tuple[str, str]]) -> set[str]:
    """From (interface name, address) pairs keep tailnet addresses on Tailscale interfaces."""
    out: set[str] = set()
    for name, address in pairs:
        if "tailscale" in str(name).lower() and in_tailnet(address):
            out.add(str(_parse_ip(address)))
    return out


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flash under pythonw


def _pairs_psutil() -> list[tuple[str, str]] | None:
    try:
        import psutil  # noqa: PLC0415  (optional)
    except ImportError:
        return None
    return [
        (name, snic.address)
        for name, snics in psutil.net_if_addrs().items()
        for snic in snics
        if snic.family in (socket.AF_INET, socket.AF_INET6)
    ]


def _pairs_linux() -> list[tuple[str, str]]:
    import fcntl  # noqa: PLC0415
    import struct  # noqa: PLC0415

    pairs: list[tuple[str, str]] = []
    for _idx, name in socket.if_nameindex():
        if "tailscale" not in name.lower():
            continue
        with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            req = struct.pack("256s", name.encode()[:15])
            packed = fcntl.ioctl(s.fileno(), 0x8915, req)  # SIOCGIFADDR
            pairs.append((name, socket.inet_ntoa(packed[20:24])))
    with contextlib.suppress(OSError), open("/proc/net/if_inet6", encoding="ascii") as fh:
        for line in fh:
            parts = line.split()
            if len(parts) >= 6 and len(parts[0]) == 32:
                hexaddr = parts[0]
                text = ":".join(hexaddr[i : i + 4] for i in range(0, 32, 4))
                pairs.append((parts[5], text))
    return pairs


_PS_LIST_ADDRESSES = (
    "Get-NetIPAddress -ErrorAction SilentlyContinue | "
    "ForEach-Object { $_.InterfaceAlias + '|' + $_.IPAddress }"
)


def _pairs_windows() -> list[tuple[str, str]]:
    ps = os.path.join(
        os.environ.get("SYSTEMROOT", r"C:\Windows"),
        "System32",
        "WindowsPowerShell",
        "v1.0",
        "powershell.exe",
    )
    encoded = base64.b64encode(_PS_LIST_ADDRESSES.encode("utf-16-le")).decode("ascii")
    out = subprocess.run(
        [ps, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=20,
        creationflags=_no_window(),
    ).stdout
    pairs: list[tuple[str, str]] = []
    for line in out.splitlines():
        name, sep, address = line.strip().rpartition("|")
        if sep:
            pairs.append((name, address))
    return pairs


def _bindable(address: str) -> bool:
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.bind((address, 0))
        return True
    except OSError:
        return False


def _tailscale_cli_addresses() -> set[str]:
    """Addresses the Tailscale daemon reports, kept only if they are tailnet
    addresses actually assigned to this machine (a socket can bind to them)."""
    out = subprocess.run(
        ["tailscale", "ip"],
        capture_output=True,
        text=True,
        timeout=10,
        creationflags=_no_window(),
    ).stdout
    found = set()
    for word in out.split():
        if in_tailnet(word):
            addr = str(_parse_ip(word))
            if _bindable(addr):
                found.add(addr)
    return found


def tailscale_addresses() -> set[str]:
    """Addresses assigned to this machine's Tailscale interface.

    Identified by interface name ("tailscale0" on Linux, "Tailscale" on Windows)
    and the tailnet ranges, or failing that by the Tailscale daemon itself.
    Empty when the interface cannot be identified: the caller then listens
    nowhere (fail closed). Any address that is merely in 100.64.0.0/10 on some
    other interface (carrier NAT, a LAN) is never used.
    """
    sources: list[Callable[[], list[tuple[str, str]] | None]] = [_pairs_psutil]
    if sys.platform == "win32":
        sources.append(_pairs_windows)
    elif sys.platform.startswith("linux"):
        sources.append(_pairs_linux)
    for source in sources:
        try:
            pairs = source()
        except Exception as exc:  # noqa: BLE001
            LOG.debug("interface lookup %s failed: %s", source.__name__, exc)
            continue
        if pairs is None:
            continue
        found = tailscale_iface_addresses(pairs)
        if found:
            return found
    try:
        return _tailscale_cli_addresses()
    except Exception as exc:  # noqa: BLE001
        LOG.debug("tailscale ip failed: %s", exc)
        return set()


def check_listen(host: str) -> str:
    """Classify a configured listen entry: 'tailscale', 'loopback' or 'tailnet'.

    Raises ListenError for anything else (wildcards, LAN or public addresses,
    host names), so a bad config stops the bridge instead of exposing it.
    """
    text = str(host).strip()
    if text.lower() in LISTEN_KEYWORDS:
        return "tailscale"
    if text.lower() == "localhost":
        return "loopback"
    addr = _parse_ip(text) if "%" not in text else None
    if addr is None:
        raise ListenError(
            f"listen {host!r}: use 'tailscale', a loopback address, or this machine's"
            " Tailscale IP literally"
        )
    if addr.is_unspecified:
        raise ListenError(f"listen {host!r}: wildcard addresses are not allowed")
    if addr.version == 6 and addr.ipv4_mapped is not None:
        raise ListenError(f"listen {host!r}: use the plain IPv4 form")
    if addr.is_loopback:
        return "loopback"
    if in_tailnet(text):
        return "tailnet"
    raise ListenError(
        f"listen {host!r}: only loopback or this machine's Tailscale address is allowed"
    )


def parse_allow(entry: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    """One allow-list entry: a bare address is that one host (/32 or /128); a
    network must be written canonically (192.168.1.0/24, not 192.168.1.5/24)."""
    if not isinstance(entry, str):
        raise ValueError(f"allow {entry!r}: must be an IP address or network as text")
    text = entry.strip()
    if "/" not in text:
        addr = _parse_ip(text) if "%" not in text else None
        if addr is None:
            raise ValueError(f"allow {entry!r}: not an IP address")
        return ipaddress.ip_network(addr)
    try:
        return ipaddress.ip_network(text, strict=True)
    except ValueError as exc:
        raise ValueError(
            f"allow {entry!r}: not a network address ({exc});"
            " write one host as a plain address, or the network's first address"
        ) from None


def resolve_listen(host: str, lookup: Callable[[], set[str]] = tailscale_addresses) -> str | None:
    """The address to bind for a listen entry, or None if it is not available.

    'tailscale' / 'auto' -> this machine's Tailscale IPv4. A literal tailnet
    address is used only while it is assigned to the Tailscale interface.
    Raises ListenError for addresses that are never allowed.
    """
    kind = check_listen(host)
    text = str(host).strip()
    if kind == "loopback":
        return "127.0.0.1" if text.lower() == "localhost" else str(_parse_ip(text))
    found = {str(a) for a in (_parse_ip(x) for x in lookup()) if a is not None}
    if kind == "tailscale":
        v4 = sorted(a for a in found if ipaddress.ip_address(a).version == 4 and in_tailnet(a))
        return v4[0] if v4 else None
    addr = str(_parse_ip(text))
    return addr if addr in found else None


# --------------------------------------------------------------------------- CLI


DEFAULTS = {
    "backend": "ble",
    "ble_address": "",
    "ble_name": "",
    "serial_port": "",
    "serial_baud": 115200,
    "listen": ["tailscale"],
    "port": 5050,
    "allow": ["127.0.0.1/32"],
    "read_only": True,
    "log_file": "",
    "status_file": "",
    "fake_state": "",
    "fake_traffic": True,
}


class ConfigError(ValueError):
    """The config file (or a command-line value) is not usable; the bridge does not start."""


_STR_KEYS = ("ble_address", "ble_name", "serial_port", "log_file", "status_file", "fake_state")
_BOOL_KEYS = ("read_only", "fake_traffic")


def validate_config(cfg: dict) -> None:
    """Check every value's type. Booleans must be JSON true/false: a string such
    as "false" or a number never turns the read-only filter off."""
    for key in _BOOL_KEYS:
        if not isinstance(cfg[key], bool):
            raise ConfigError(f"{key} must be true or false (no quotes), not {cfg[key]!r}")
    for key in _STR_KEYS:
        if not isinstance(cfg[key], str):
            raise ConfigError(f"{key} must be text, not {cfg[key]!r}")
    if cfg["backend"] not in ("ble", "serial", "fake"):
        raise ConfigError(f"backend must be 'ble', 'serial' or 'fake', not {cfg['backend']!r}")
    for key, low, high in (("port", 1, 65535), ("serial_baud", 1, 10_000_000)):
        val = cfg[key]
        if isinstance(val, bool) or not isinstance(val, int) or not low <= val <= high:
            raise ConfigError(f"{key} must be a whole number from {low} to {high}, not {val!r}")
    for key in ("listen", "allow"):
        val = cfg[key]
        if not isinstance(val, list) or not val or not all(isinstance(x, str) for x in val):
            raise ConfigError(f"{key} must be a list of text entries, not {val!r}")
    for host in cfg["listen"]:
        try:
            check_listen(host)
        except ListenError as exc:
            raise ConfigError(str(exc)) from None
    for entry in cfg["allow"]:
        try:
            parse_allow(entry)
        except ValueError as exc:
            raise ConfigError(str(exc)) from None


def load_config(path: str | None) -> dict:
    cfg = dict(DEFAULTS)
    if path:
        # utf-8-sig: Windows PowerShell 5 writes a byte-order mark with -Encoding UTF8.
        try:
            with open(path, encoding="utf-8-sig") as fh:
                user = json.load(fh)
        except OSError as exc:
            raise ConfigError(f"cannot read {path}: {exc.strerror or exc}") from None
        except ValueError as exc:  # JSON or text decoding
            raise ConfigError(f"{path} is not valid JSON: {exc}") from None
        if not isinstance(user, dict):
            raise ConfigError(f"{path} must hold one JSON object")
        unknown = set(user) - set(DEFAULTS) - {"_comment"}
        if unknown:
            raise ConfigError(f"unknown config keys: {sorted(unknown)}")
        cfg.update({k: v for k, v in user.items() if k != "_comment"})
    validate_config(cfg)
    return cfg


def _report_config_error(path: str | None, message: str) -> None:
    """Show a startup config error on the console and, when the config names a
    log file, in that log (pythonw has no console)."""
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    with contextlib.suppress(Exception):
        with open(str(path), encoding="utf-8-sig") as fh:
            log_file = json.load(fh).get("log_file")
        if isinstance(log_file, str) and log_file:
            Path(log_file).parent.mkdir(parents=True, exist_ok=True)
            with open(log_file, "a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} ERROR {message}\n")


def setup_logging(log_file: str, verbose: bool) -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    if sys.stderr is not None:  # None under pythonw.exe (no console)
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        root.addHandler(sh)
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        root.addHandler(fh)
    logging.getLogger("bleak").setLevel(logging.WARNING)


def build_backend(cfg: dict) -> RadioBackend:
    kind = cfg["backend"]
    if kind == "ble":
        return BleBackend(address=cfg["ble_address"], device_name=cfg["ble_name"])
    if kind == "serial":
        if not cfg["serial_port"]:
            raise SystemExit("serial backend needs serial_port (e.g. COM5 or /dev/ttyACM0)")
        return SerialBackend(cfg["serial_port"], cfg["serial_baud"])
    if kind == "fake":
        return FakeBackend(state_path=cfg["fake_state"], traffic=cfg["fake_traffic"])
    raise SystemExit(f"unknown backend {kind!r}")


async def scan(seconds: float) -> None:
    from bleak import BleakScanner

    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    for _addr, (dev, adv) in sorted(found.items(), key=lambda kv: -(kv[1][1].rssi or -999)):
        uuids = [u.lower() for u in (adv.service_uuids or [])]
        mark = (
            "  <- MeshCore companion"
            if NUS_SERVICE in uuids or (dev.name or "").startswith("MeshCore")
            else ""
        )
        print(f"{dev.address}  rssi {adv.rssi:>4}  {dev.name or '-'}{mark}")


class PinError(Exception):
    """The pairing PIN could not be read or its file could not be removed."""


def _clean_pin(text: str) -> str:
    pin = "".join(str(text).split())
    if not (pin.isdigit() and 1 <= len(pin) <= 6):  # a BLE passkey is 0..999999
        raise PinError("the PIN must be the number (up to 6 digits) shown on the radio's screen")
    return pin


def read_pin_file(path: str) -> str:
    """Read the PIN from a file and delete the file. The file is removed on every
    path (unreadable, not text, not a valid PIN); failing to remove it is an error."""
    p = Path(path)
    try:
        try:
            raw = p.read_bytes()
        except OSError as exc:
            raise PinError(f"cannot read the PIN file {path}: {exc.strerror or exc}") from None
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise PinError("the PIN file is not plain text") from None
        return _clean_pin(text)
    finally:
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            # replaces any earlier error on purpose: the file must not be left behind
            raise PinError(
                f"could not delete the PIN file {path} ({exc.strerror or exc});"
                " delete it by hand. Pairing was not started."
            ) from None


def run_pair(
    address: str,
    pin_file: str | None,
    pair: Callable[[str, str], object] = windows_pair,
    ask: Callable[[str], str] = getpass.getpass,
) -> int:
    """Get the PIN (file or hidden prompt, never the command line) and pair."""
    try:
        if pin_file:
            pin = read_pin_file(pin_file)
        else:
            pin = _clean_pin(ask(f"PIN shown on the radio screen for {address} (hidden): "))
    except PinError as exc:
        print(f"Pairing not started: {exc}")
        return 3
    except (EOFError, KeyboardInterrupt):
        print("Pairing cancelled.")
        return 3
    return asyncio.run(pair(address, pin))


def main(argv: list[str] | None = None) -> int:
    for stream in (
        sys.stdout,
        sys.stderr,
    ):  # radio names often carry emoji; never crash on a console
        try:
            stream.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            pass
    # allow_abbrev=False: an old "--pin 123456" must not be taken as "--pin-file 123456"
    ap = argparse.ArgumentParser(
        description="Serve a MeshCore companion radio over TCP.", allow_abbrev=False
    )
    ap.add_argument("--config", help=f"JSON config file (keys: {', '.join(DEFAULTS)})")
    ap.add_argument("--backend", choices=["ble", "serial", "fake"])
    ap.add_argument("--ble-address")
    ap.add_argument("--ble-name")
    ap.add_argument("--serial-port")
    ap.add_argument("--serial-baud", type=int)
    ap.add_argument(
        "--listen",
        action="append",
        help="address to listen on: 'tailscale' (this machine's Tailscale IP), a loopback"
        " address, or the Tailscale IP itself; anything else is refused",
    )
    ap.add_argument("--port", type=int)
    ap.add_argument("--allow", action="append", help="peer IP or CIDR allowed to connect")
    ap.add_argument("--allow-transmit", action="store_true", help="turn OFF the read-only filter")
    ap.add_argument("--log-file")
    ap.add_argument("--status-file")
    ap.add_argument(
        "--scan", type=float, metavar="SECONDS", help="list nearby BLE devices and exit"
    )
    ap.add_argument(
        "--pair",
        action="store_true",
        help="Windows: pair with the BLE radio (asks for the PIN on its screen)",
    )
    ap.add_argument(
        "--pin-file",
        help="read the --pair PIN from this file, then delete it (else it is asked, hidden)",
    )
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--version", action="version", version=VERSION)
    a = ap.parse_args(argv)

    if a.scan:
        asyncio.run(scan(a.scan))
        return 0

    try:
        cfg = load_config(a.config)
    except ConfigError as exc:
        _report_config_error(a.config, f"refusing to start: config error: {exc}")
        return 2
    if a.pair:
        if sys.platform != "win32":
            print(
                "On Linux pair with: bluetoothctl -> scan on -> pair <address> (PIN from the radio screen) -> trust <address>"
            )
            return 2
        address = a.ble_address or cfg.get("ble_address")
        if not address:
            print("Set ble_address in config.json first (find it with --scan 10).")
            return 2
        return run_pair(address, a.pin_file)
    for key in (
        "backend",
        "ble_address",
        "ble_name",
        "serial_port",
        "serial_baud",
        "port",
        "log_file",
        "status_file",
    ):
        val = getattr(a, key)
        if val is not None:
            cfg[key] = val
    if a.listen:
        cfg["listen"] = a.listen
    if a.allow:
        cfg["allow"] = a.allow
    if a.allow_transmit:
        cfg["read_only"] = False

    setup_logging(cfg["log_file"], a.verbose)
    try:
        validate_config(cfg)  # again, with the command-line values
    except ConfigError as exc:
        LOG.error("refusing to start: %s", exc)
        return 2
    backend = build_backend(cfg)
    link = Link(
        backend,
        listen=list(cfg["listen"]),
        port=cfg["port"],
        allow=list(cfg["allow"]),
        read_only=cfg["read_only"],
        status_path=cfg["status_file"],
    )
    LOG.info(
        "othex-radio-link %s: backend=%s listen=%s port=%d allow=%s read_only=%s",
        VERSION,
        backend.name,
        cfg["listen"],
        cfg["port"],
        cfg["allow"],
        link.read_only,
    )
    try:
        asyncio.run(link.run())
    except KeyboardInterrupt:
        LOG.info("stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
