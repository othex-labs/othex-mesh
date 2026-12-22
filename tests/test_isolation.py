"""Othex 1.2.1: running the tests never touches an installation, another computer or a radio."""

import asyncio
import os
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from meshcore import MeshCore

from app.config import settings
from tests.conftest import _guard_proactor

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("upper", [True, False])
def test_what_the_environment_names_is_left_alone(tmp_path, upper):
    """A shell set up for a real installation: its database and its radio stay untouched."""
    home = tmp_path / "installation"
    home.mkdir()
    database = home / "meshcore.db"
    with sqlite3.connect(database) as conn:
        conn.execute("CREATE TABLE precious (x)")
    conn.close()
    before = database.read_bytes()

    with socket.create_server(("127.0.0.1", 0)) as radio:
        radio.settimeout(0.2)
        names = {
            "MESHCORE_DATABASE_PATH": str(database),
            "MESHCORE_TCP_HOST": "127.0.0.1",
            "MESHCORE_TCP_PORT": str(radio.getsockname()[1]),
        }
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PYTEST")}
        env |= {k if upper else k.lower(): v for k, v in names.items()}
        if not upper:
            env.pop("MESHCORE_DATABASE_PATH", None)
        run = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-n0", "-p", "no:cacheprovider"]
            + ["tests/test_http_quality.py"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert run.returncode == 0, run.stdout[-2000:]
        with pytest.raises(TimeoutError):
            radio.accept()
    assert database.read_bytes() == before
    assert [f.name for f in home.iterdir()] == ["meshcore.db"]


def test_the_settings_are_the_built_in_ones():
    assert (settings.tcp_host, settings.serial_port, settings.ble_address) == ("", "", "")
    assert Path(settings.database_path).parent.name.startswith("meshcore-pytest-")


async def test_no_radio_and_no_other_computer_is_reached():
    with pytest.raises(OSError, match="off in tests"):
        await MeshCore.create_tcp("192.0.2.1", 5000)
    with pytest.raises(OSError, match="off in tests"):
        await MeshCore.create_serial("/dev/ttyUSB0")
    with pytest.raises(OSError, match="off in tests"):
        await MeshCore.create_ble("00:00:5E:00:53:01")
    with pytest.raises(OSError, match="off in tests"):
        await MeshCore.create_ble()
    with pytest.raises(OSError, match="off in tests"):
        socket.getaddrinfo("mesh.example", 443)


class _Datagrams(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.error = asyncio.get_running_loop().create_future()

    def error_received(self, exc) -> None:
        if not self.error.done():
            self.error.set_result(exc)


async def test_asyncio_sends_no_datagram_to_another_computer():
    loop = asyncio.get_running_loop()
    transport, protocol = await loop.create_datagram_endpoint(
        _Datagrams, local_addr=("127.0.0.1", 0)
    )
    try:
        transport.sendto(b"x", ("192.0.2.1", 9))
        error = await asyncio.wait_for(protocol.error, 5)
        assert "network is off in tests" in str(error)
    finally:
        transport.close()
    with pytest.raises(OSError, match="off in tests"):
        await loop.create_datagram_endpoint(_Datagrams, remote_addr=("192.0.2.1", 9))


def test_the_windows_proactor_is_held_back_too(monkeypatch):
    """The same calls as asyncio's own proactor, on every system."""
    went_out = []

    class Proactor:
        def connect(self, conn, address):
            went_out.append(address)

        def sendto(self, conn, buf, flags=0, addr=None):
            went_out.append(addr)

    _guard_proactor(monkeypatch, Proactor)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        with pytest.raises(OSError, match="off in tests"):
            Proactor().connect(sock, ("192.0.2.1", 9))
        with pytest.raises(OSError, match="off in tests"):
            Proactor().sendto(sock, b"x", addr=("192.0.2.1", 9))
        assert went_out == []
        Proactor().connect(sock, ("127.0.0.1", 9))
        Proactor().sendto(sock, b"x", addr=("127.0.0.1", 9))
        Proactor().sendto(sock, b"x", 0, None)  # a connected one
    assert went_out == [("127.0.0.1", 9), ("127.0.0.1", 9), None]
