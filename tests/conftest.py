"""Pytest configuration and shared fixtures.

Othex: the suite never touches an installation, another computer or a radio, whatever the
environment names (tests/test_isolation.py):

- Every setting of the app in the environment is dropped before the app is imported, and what
  it stores goes to a new temporary folder.
- A socket may only connect or send (TCP, UDP, sendmsg) to a loopback address or a unix
  socket, and every name lookup only answers for localhost.
- No serial port is opened (pseudo-terminals are fine) and Bluetooth is off.

A code path that slips past the fakes of a test fails instead of going out.
"""

import asyncio
import ipaddress
import os
import shutil
import socket
import tempfile
from pathlib import Path

import httpx
import pytest

# This must come before anything of the app is imported: app.config reads the environment
# then, and the global Database instance binds to the path it finds.
_TEST_DB_DIR = Path(tempfile.mkdtemp(prefix="meshcore-pytest-"))
_TEST_DB_PATH = _TEST_DB_DIR / "meshcore.db"
for _name in [n for n in os.environ if n.upper().startswith("MESHCORE_")]:
    del os.environ[_name]
os.environ["MESHCORE_DATABASE_PATH"] = str(_TEST_DB_PATH)
os.environ["MESHCORE_OTHEX_MESHPIC_STATE"] = str(_TEST_DB_DIR / "meshpic-session.json")

from app.database import Database  # noqa: E402

_LOCAL_NAMES = {None, "", "localhost", "localhost.localdomain"}


class NetworkBarrier(OSError):
    """A test tried to reach the network."""


def _loopback(host) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host in _LOCAL_NAMES:
        return True
    try:
        return ipaddress.ip_address(str(host).split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _allowed(sock: socket.socket, address) -> bool:
    if sock.family == getattr(socket, "AF_UNIX", None):
        return True
    host = address[0] if isinstance(address, tuple) and address else address
    return _loopback(host)


def _guard_proactor(monkeypatch, cls) -> None:
    """Windows: asyncio's UDP goes out through its proactor, not through the socket."""
    real_connect, real_sendto = cls.connect, cls.sendto

    def connect(self, conn, address):
        if not _allowed(conn, address):
            raise NetworkBarrier(f"network is off in tests: connect to {address!r}")
        return real_connect(self, conn, address)

    def sendto(self, conn, buf, flags=0, addr=None):
        if not _allowed(conn, addr):
            raise NetworkBarrier(f"network is off in tests: sendto {addr!r}")
        return real_sendto(self, conn, buf, flags, addr)

    monkeypatch.setattr(cls, "connect", connect)
    monkeypatch.setattr(cls, "sendto", sendto)


@pytest.fixture(autouse=True)
def _network_barrier(monkeypatch):
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def connect(self, address):
        if not _allowed(self, address):
            raise NetworkBarrier(f"network is off in tests: connect to {address!r}")
        return real_connect(self, address)

    def connect_ex(self, address):
        if not _allowed(self, address):
            raise NetworkBarrier(f"network is off in tests: connect to {address!r}")
        return real_connect_ex(self, address)

    def getaddrinfo(host, *args, **kwargs):
        if not _loopback(host):
            raise socket.gaierror(socket.EAI_NONAME, f"DNS is off in tests: {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    real_sendto = socket.socket.sendto
    real_sendmsg = getattr(socket.socket, "sendmsg", None)

    def sendto(self, data, *args):
        address = args[-1] if args else None
        if not _allowed(self, address):
            raise NetworkBarrier(f"network is off in tests: sendto {address!r}")
        return real_sendto(self, data, *args)

    def sendmsg(self, buffers, ancdata=(), flags=0, address=None):
        if address is not None and not _allowed(self, address):
            raise NetworkBarrier(f"network is off in tests: sendmsg to {address!r}")
        return real_sendmsg(self, buffers, ancdata, flags, *([address] if address else []))

    def _name_lookup(real):
        def lookup_name(host, *args, **kwargs):
            if not _loopback(host):
                raise socket.gaierror(socket.EAI_NONAME, f"DNS is off in tests: {host!r}")
            return real(host, *args, **kwargs)

        return lookup_name

    def getnameinfo(sockaddr, flags):
        if not _loopback(sockaddr[0] if sockaddr else None):
            raise socket.gaierror(socket.EAI_NONAME, f"DNS is off in tests: {sockaddr!r}")
        return real_getnameinfo(sockaddr, flags)

    real_getnameinfo = socket.getnameinfo
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket.socket, "sendto", sendto)
    if real_sendmsg is not None:
        monkeypatch.setattr(socket.socket, "sendmsg", sendmsg)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    for name in ("gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        monkeypatch.setattr(socket, name, _name_lookup(getattr(socket, name)))
    monkeypatch.setattr(socket, "getnameinfo", getnameinfo)

    # Windows: asyncio connects without the socket's own connect
    proactor = getattr(asyncio, "ProactorEventLoop", None)
    if proactor is not None:
        real_sock_connect = proactor.sock_connect

        async def sock_connect(self, sock, address):
            if not _allowed(sock, address):
                raise NetworkBarrier(f"network is off in tests: connect to {address!r}")
            return await real_sock_connect(self, sock, address)

        monkeypatch.setattr(proactor, "sock_connect", sock_connect)
    if hasattr(asyncio, "IocpProactor"):
        _guard_proactor(monkeypatch, asyncio.IocpProactor)


@pytest.fixture(autouse=True)
def _no_real_radio(monkeypatch):
    """No serial port of this computer is opened, and nothing is looked for over Bluetooth."""
    import serial

    real_open = serial.Serial.open

    def open_port(self):
        if not str(self.port).startswith(("/dev/pts/", "/dev/ttys0")):  # pseudo-terminals
            raise serial.SerialException(f"serial ports are off in tests: {self.port}")
        return real_open(self)

    monkeypatch.setattr(serial.Serial, "open", open_port)

    async def no_bluetooth(*_args, **_kwargs):
        raise OSError("Bluetooth is off in tests")

    from bleak import BleakClient, BleakScanner

    monkeypatch.setattr(BleakClient, "connect", no_bluetooth)
    for name in ("start", "discover", "find_device_by_address", "find_device_by_name"):
        monkeypatch.setattr(BleakScanner, name, no_bluetooth)
    monkeypatch.setattr(BleakScanner, "find_device_by_filter", no_bluetooth)


@pytest.fixture(scope="session", autouse=True)
def cleanup_test_db_dir():
    """Clean up temporary pytest DB directory after the test session."""
    yield
    shutil.rmtree(_TEST_DB_DIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def _slot_memory(monkeypatch):
    """Othex: a connect setup tested without a database finds no saved slots, and a radio
    of one test is not known to the next."""
    from app.othex import channel_slots

    load = channel_slots.load

    async def load_if_connected(mc):
        return await load(mc) if channel_slots._db()._connection is not None else {}

    monkeypatch.setattr(channel_slots, "load", load_if_connected)
    monkeypatch.setattr(channel_slots, "_reads", {})
    monkeypatch.setattr(channel_slots, "_wanted", {})


@pytest.fixture(autouse=True)
def _radio_start_up_is_through(monkeypatch):
    """Othex: the app's radio refuses everything while it is starting. A test about that
    says so itself."""
    from app.radio import radio_manager

    monkeypatch.setattr(radio_manager, "_setup_complete", True)
    # a lock two tasks once waited for belongs to the event loop of that test
    monkeypatch.setattr(radio_manager, "_operation_lock", None)


@pytest.fixture(autouse=True)
def _no_radio_profile(monkeypatch):
    """Othex: an app one test started leaves its main radio's number behind."""
    from app.othex.radios import manager

    monkeypatch.setattr(manager, "primary_id", None)


@pytest.fixture(autouse=True)
def _no_open_radio_backlog():
    """Othex: a test that stubs out a radio's queue drain leaves its backlog open
    (as a drain cut short would); the next test starts with none."""
    yield
    from app.othex import push_alerts

    push_alerts._backlog_open.clear()


@pytest.fixture
async def test_db():
    """Create an in-memory test database with schema + migrations."""
    from app.repository import (
        channels,
        contact_telemetry,
        contacts,
        messages,
        raw_packets,
        repeater_telemetry,
        settings,
    )
    from app.repository import fanout as fanout_repo

    db = Database(":memory:")
    await db.connect()

    submodules = [
        contacts,
        channels,
        messages,
        raw_packets,
        settings,
        fanout_repo,
        repeater_telemetry,
        contact_telemetry,
    ]
    originals = [(mod, mod.db) for mod in submodules]

    for mod in submodules:
        mod.db = db

    # Also patch the db reference used by the packets router for VACUUM
    import app.routers.packets as packets_module

    original_packets_db = packets_module.db
    packets_module.db = db

    # Othex: the analyzer's records live in the same database as the messages
    from app.othex import meshheard

    original_meshheard_db = meshheard.db
    meshheard.db = db
    meshheard.reset_cache()

    try:
        yield db
    finally:
        for mod, original in originals:
            mod.db = original
        packets_module.db = original_packets_db
        meshheard.db = original_meshheard_db
        meshheard.reset_cache()
        await db.disconnect()


@pytest.fixture
def client():
    """Create an httpx AsyncClient for testing the app."""
    from app.main import app

    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@pytest.fixture
def captured_broadcasts():
    """Capture WebSocket broadcasts for verification."""
    broadcasts = []

    def mock_broadcast(event_type: str, data: dict, **kwargs):
        broadcasts.append({"type": event_type, "data": data})

    return broadcasts, mock_broadcast
