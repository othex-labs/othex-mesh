"""Tests for othex-radio-link: framing, peer allow-list, read-only filter,
one-client rule, radio loss, reconnect and queue drain (fake radio)."""

from __future__ import annotations

import asyncio
import importlib
import sys
from pathlib import Path

import pytest

LINK_DIR = Path(__file__).resolve().parents[2] / "othex" / "radio-link"
if str(LINK_DIR) not in sys.path:
    sys.path.insert(0, str(LINK_DIR))

link = importlib.import_module("othex_radio_link")


# ----------------------------------------------------------------- framing


def test_frame_roundtrip_and_split_reads():
    frames = [b"\x01\x03app", bytes(range(200)), b"\x0a"]
    stream = b"".join(link.encode_frame(link.FROM_RADIO, f) for f in frames)
    dec = link.FrameDecoder(link.FROM_RADIO)
    out: list[bytes] = []
    for i in range(len(stream)):  # one byte at a time
        out += dec.feed(stream[i : i + 1])
    assert out == frames


def test_frame_decoder_skips_console_junk_and_bad_lengths():
    dec = link.FrameDecoder(link.TO_RADIO)
    junk = b"boot: hello world\r\n"
    bogus = b"<\x00\x00"  # zero length is not a header
    huge = b"<\xff\xff"  # over the max frame size
    good = link.encode_frame(link.TO_RADIO, b"\x16\x03")
    assert dec.feed(junk + bogus + huge + good) == [b"\x16\x03"]
    assert dec.junk_bytes > 0


def test_encode_frame_rejects_empty_and_oversize():
    with pytest.raises(ValueError):
        link.encode_frame(link.TO_RADIO, b"")
    with pytest.raises(ValueError):
        link.encode_frame(link.TO_RADIO, b"x" * 0x10000)


# ----------------------------------------------------------------- policy


def _link(**kw):
    backend = link.FakeBackend(traffic=False, seed=7)
    kw.setdefault("allow", ["100.64.0.10/32", "127.0.0.1/32"])
    return link.Link(backend, ["127.0.0.1"], 0, **kw)


def test_peer_allow_list():
    lk = _link()
    assert lk.peer_allowed("100.64.0.10")
    assert lk.peer_allowed("127.0.0.1")
    assert lk.peer_allowed("::ffff:127.0.0.1")
    assert not lk.peer_allowed("100.64.0.11")
    assert not lk.peer_allowed("192.168.1.5")
    assert not lk.peer_allowed("not-an-ip")


def test_read_only_filter_allows_reads_blocks_transmits():
    lk = _link(read_only=True)
    for code in (1, 4, 10, 20, 22, 31):
        assert lk.filter_command(bytes([code])) is None
    for code in (2, 3, 7, 9, 15, 32, 36, 37, 66):  # sends, advert, edits, trace, pin, cli
        err = lk.filter_command(bytes([code, 0]))
        assert err is not None and err[0] == link.RESP_CODE_ERR
    assert _link(read_only=False).filter_command(b"\x07") is None


# ----------------------------------------------------------------- TCP end to end


async def _start(lk):
    task = asyncio.create_task(lk.backend.run())
    await lk.bind()
    for _ in range(50):
        if lk.backend.connected:
            break
        await asyncio.sleep(0.01)
    port = lk.servers[0].sockets[0].getsockname()[1]
    return task, port


async def _stop(lk, task):
    for srv in lk.servers:
        srv.close()
    await lk.backend.close()
    task.cancel()


async def _request(reader, writer, frame: bytes, timeout=3.0) -> bytes:
    writer.write(link.encode_frame(link.TO_RADIO, frame))
    await writer.drain()
    dec = link.FrameDecoder(link.FROM_RADIO)
    while True:
        data = await asyncio.wait_for(reader.read(4096), timeout)
        assert data, "link closed"
        frames = dec.feed(data)
        # skip unsolicited pushes (0x80+)
        frames = [f for f in frames if f[0] < 0x80]
        if frames:
            return frames[0]


async def test_tcp_session_reads_and_blocks_transmit(tmp_path):
    lk = _link(read_only=True, status_path=str(tmp_path / "status.json"))
    task, port = await _start(lk)
    try:
        r, w = await asyncio.open_connection("127.0.0.1", port)
        resp = await _request(r, w, b"\x16\x03")  # DEVICE_QUERY
        assert resp[0] == 13  # DEVICE_INFO
        resp = await _request(r, w, b"\x07\x00")  # ADVERT -> blocked by the link
        assert resp[0] == link.RESP_CODE_ERR
        assert lk.stats.blocked == 1
        assert lk.backend.radio.transmitted == []
        assert (tmp_path / "status.json").exists()
        w.close()
    finally:
        await _stop(lk, task)


async def test_second_client_replaces_first():
    lk = _link()
    task, port = await _start(lk)
    try:
        r1, w1 = await asyncio.open_connection("127.0.0.1", port)
        await _request(r1, w1, b"\x16\x03")
        r2, w2 = await asyncio.open_connection("127.0.0.1", port)
        await _request(r2, w2, b"\x16\x03")
        assert await asyncio.wait_for(r1.read(10), 3) == b""  # first one closed
        assert lk.stats.client_sessions == 2
        w2.close()
    finally:
        await _stop(lk, task)


async def test_refuses_peer_not_on_allow_list():
    lk = _link(allow=["100.64.0.10/32"])
    task, port = await _start(lk)
    try:
        r, w = await asyncio.open_connection("127.0.0.1", port)
        assert await asyncio.wait_for(r.read(10), 3) == b""
        assert lk.stats.rejected_peers == 1
    finally:
        await _stop(lk, task)


async def test_radio_loss_drops_client_then_reconnect_drains_queue():
    lk = _link()
    task, port = await _start(lk)
    try:
        r, w = await asyncio.open_connection("127.0.0.1", port)
        await _request(r, w, b"\x16\x03")
        # radio goes away: the client must be closed at once
        lk.backend._set_state(False, "test: radio lost")
        while await asyncio.wait_for(r.read(4096), 3):
            pass  # read whatever was in flight; must end in EOF
        assert lk.client is None
        # while down, new clients are refused
        r2, w2 = await asyncio.open_connection("127.0.0.1", port)
        assert await asyncio.wait_for(r2.read(10), 3) == b""
        # radio back: reconnect and drain the offline queue
        lk.backend._set_state(True, "test: radio back")
        r3, w3 = await asyncio.open_connection("127.0.0.1", port)
        drained = []
        for _ in range(20):
            resp = await _request(r3, w3, b"\x0a")  # SYNC_NEXT_MESSAGE
            if resp[0] == 10:  # NO_MORE_MSGS
                break
            drained.append(resp)
        assert len(drained) >= 3
        assert all(f[0] in (7, 8, 16, 17) for f in drained)
        resp = await _request(r3, w3, b"\x0a")
        assert resp[0] == 10  # queue stays empty
        w3.close()
    finally:
        await _stop(lk, task)


async def test_meshcore_py_client_through_link():
    """The real client library used by the server talks through the link."""
    from meshcore import MeshCore

    lk = _link()
    task, port = await _start(lk)
    mc = None
    try:
        mc = await asyncio.wait_for(MeshCore.create_tcp("127.0.0.1", port), 10)
        assert mc is not None and mc.self_info.get("name")
        res = await mc.commands.get_contacts(timeout=10)
        assert res.payload and len(res.payload) >= 5
        res = await mc.commands.send_advert(flood=False)
        assert res.type.name == "ERROR"  # read-only link says no
        assert lk.backend.radio.transmitted == []
    finally:
        if mc is not None:
            await mc.disconnect()
        await _stop(lk, task)


# ----------------------------------------------------------------- listen addresses

TS = {"100.64.0.20", "fd7a:115c:a1e0::1"}


def test_listen_refuses_wildcard_lan_and_names():
    for bad in (
        "0.0.0.0",
        "::",
        "192.168.1.5",
        "10.0.0.2",
        "8.8.8.8",
        "my-laptop",
        "",
        "::ffff:127.0.0.1",
    ):
        with pytest.raises(link.ListenError):
            link.check_listen(bad)
        with pytest.raises(link.ListenError):
            link.resolve_listen(bad, lambda: TS)
    with pytest.raises(link.ListenError):
        link.Link(link.FakeBackend(traffic=False, seed=7), ["0.0.0.0"], 0, allow=["127.0.0.1/32"])


def test_listen_loopback_and_verified_tailscale_only():
    assert link.resolve_listen("127.0.0.1", lambda: set()) == "127.0.0.1"
    assert link.resolve_listen("localhost", lambda: set()) == "127.0.0.1"
    assert link.resolve_listen("::1", lambda: set()) == "::1"
    # keyword: the IPv4 on the Tailscale interface, or nothing (fail closed)
    assert link.resolve_listen("tailscale", lambda: TS) == "100.64.0.20"
    assert link.resolve_listen("auto", lambda: TS) == "100.64.0.20"
    assert link.resolve_listen("tailscale", lambda: set()) is None
    # a literal tailnet address only while it is on the Tailscale interface
    assert link.resolve_listen("100.64.0.20", lambda: TS) == "100.64.0.20"
    assert link.resolve_listen("100.64.0.21", lambda: TS) is None
    assert link.resolve_listen("fd7a:115c:a1e0::1", lambda: TS) == "fd7a:115c:a1e0::1"


def test_tailscale_interface_filter_ignores_cgnat_elsewhere():
    pairs = [
        ("Tailscale", "100.64.0.20"),
        ("Tailscale", "fe80::1%12"),  # link-local on the right interface: not a tailnet address
        ("tailscale0", "fd7a:115c:a1e0::5"),
        ("Ethernet", "100.70.1.2"),  # carrier NAT on a LAN interface
        ("wlan0", "192.168.1.5"),
    ]
    assert link.tailscale_iface_addresses(pairs) == {"100.64.0.20", "fd7a:115c:a1e0::5"}


async def test_bind_fails_closed_without_tailscale_interface():
    lk = link.Link(
        link.FakeBackend(traffic=False, seed=7),
        ["tailscale"],
        0,
        allow=["100.64.0.10/32"],
        tailscale_lookup=lambda: set(),
    )
    await lk.bind()
    assert lk.servers == [] and lk.bound == []


# ----------------------------------------------------------------- frame limits


def test_strict_decoder_enforces_firmware_limit():
    dec = link.FrameDecoder(link.TO_RADIO, max_frame=link.MAX_CMD_FRAME, strict=True)
    ok = b"\x01" + b"x" * (link.MAX_CMD_FRAME - 1)
    assert dec.feed(link.encode_frame(link.TO_RADIO, ok)) == [ok]
    with pytest.raises(link.FrameError):
        link.FrameDecoder(link.TO_RADIO, max_frame=176, strict=True).feed(
            b"<\xb1\x00" + b"\x01" * 177
        )
    with pytest.raises(link.FrameError):
        link.FrameDecoder(link.TO_RADIO, max_frame=176, strict=True).feed(b"junk<\x01\x00\x16")
    with pytest.raises(link.FrameError):
        link.FrameDecoder(link.TO_RADIO, max_frame=176, strict=True).feed(b"<\x00\x00")


def test_read_only_filter_checks_read_command_lengths():
    lk = _link(read_only=True)
    # what meshcore_py actually sends
    for frame in (
        b"\x01\x03      mccli",
        b"\x04",
        b"\x04" + (123).to_bytes(4, "little"),
        b"\x16\x03",
        b"\x1c",
        b"\x1e" + b"k" * 32,
        b"\x1f\x00",
        b"\x2a\x00" + b"k" * 32,
        b"\x38\x01",
        b"\x0a",
    ):
        assert lk.filter_command(frame) is None, frame
    for frame in (b"\x04" + b"\x00" * 5, b"\x0a\x00", b"\x16\x03\x00", b"\x1e" + b"k" * 33):
        err = lk.filter_command(frame)
        assert err == bytes([link.RESP_CODE_ERR, link.ERR_CODE_ILLEGAL_ARG]), frame


async def test_oversize_frame_drops_client():
    lk = _link()
    task, port = await _start(lk)
    try:
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(b"<" + (177).to_bytes(2, "little") + b"\x01" * 177)
        await w.drain()
        assert await asyncio.wait_for(r.read(10), 3) == b""
        assert lk.stats.frames_to_radio == 0
        assert lk.client is None
    finally:
        await _stop(lk, task)


# ----------------------------------------------------------------- session handover


class GateBackend(link.RadioBackend):
    """Radio whose first write blocks until released."""

    name = "gate"

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[bytes] = []
        self.gate = asyncio.Event()
        self.first = asyncio.Event()

    async def run(self) -> None:
        self._set_state(True, "up")
        await asyncio.Event().wait()

    async def send(self, frame: bytes) -> None:
        self.sent.append(frame)
        if len(self.sent) == 1:
            self.first.set()
            await self.gate.wait()


async def test_replaced_client_cannot_write_after_handover():
    backend = GateBackend()
    lk = link.Link(backend, ["127.0.0.1"], 0, allow=["127.0.0.1/32"])
    task, port = await _start(lk)
    try:
        r1, w1 = await asyncio.open_connection("127.0.0.1", port)
        # two frames in one read: the second is decoded before the handover
        w1.write(
            link.encode_frame(link.TO_RADIO, b"\x16\x03")
            + link.encode_frame(link.TO_RADIO, b"\x05")
        )
        await w1.drain()
        await asyncio.wait_for(backend.first.wait(), 3)
        r2, w2 = await asyncio.open_connection("127.0.0.1", port)
        await asyncio.sleep(0.1)  # new session is waiting for the write in flight
        assert lk.generation == 1
        backend.gate.set()
        assert await asyncio.wait_for(r1.read(10), 3) == b""
        await asyncio.sleep(0.05)
        assert backend.sent == [b"\x16\x03"]  # the old session's second frame never went out
        assert lk.generation == 2 and lk.client is not None and lk.client.generation == 2
        w2.write(link.encode_frame(link.TO_RADIO, b"\x14"))
        await w2.drain()
        for _ in range(50):
            if len(backend.sent) == 2:
                break
            await asyncio.sleep(0.01)
        assert backend.sent == [b"\x16\x03", b"\x14"]
        w2.close()
    finally:
        await _stop(lk, task)


async def test_forward_refuses_stale_session():
    backend = GateBackend()
    backend.gate.set()
    lk = link.Link(backend, ["127.0.0.1"], 0, allow=["127.0.0.1/32"])
    backend.connected = True
    stale = link.Client(None, None, "old", 1)  # type: ignore[arg-type]
    lk.generation = 2
    lk.client = link.Client(None, None, "new", 2)  # type: ignore[arg-type]
    assert await lk._forward(stale, b"\x05") is False
    assert await lk._forward(lk.client, b"\x05") is True
    assert backend.sent == [b"\x05"]


# ----------------------------------------------------------------- pairing


def test_pairing_decision_compares_pins():
    assert link.pairing_decision("PROVIDE_PIN", None, "123456") == "pin"
    assert link.pairing_decision("CONFIRM_PIN_MATCH", "123456", "123456") == "accept"
    assert link.pairing_decision("CONFIRM_PIN_MATCH", "012345", "012345") == "accept"
    assert link.pairing_decision("CONFIRM_PIN_MATCH", "654321", "123456") == "decline"
    assert link.pairing_decision("CONFIRM_PIN_MATCH", None, "123456") == "decline"
    assert link.pairing_decision("CONFIRM_ONLY", None, "123456") == "decline"
    assert link.pairing_decision("DISPLAY_PIN", "123456", "123456") == "decline"
    assert link.pairing_decision("PROVIDE_PASSWORD_CREDENTIAL", None, "123456") == "decline"


def test_pin_never_on_the_command_line():
    with pytest.raises(SystemExit):
        link.main(["--pair", "--pin", "123456"])


def test_pin_file_is_read_and_deleted(tmp_path):
    f = tmp_path / "pin.txt"
    f.write_text("123 456\n", encoding="utf-8")
    seen = {}

    async def fake_pair(address, pin):
        seen["args"] = (address, pin)
        return 0

    assert link.run_pair("AA:BB", str(f), pair=fake_pair) == 0
    assert seen["args"] == ("AA:BB", "123456")
    assert not f.exists()


def test_pin_file_delete_failure_stops_pairing(tmp_path, monkeypatch, capsys):
    f = tmp_path / "pin.txt"
    f.write_text("123456", encoding="utf-8")

    def refuse(self, *a, **k):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(link.Path, "unlink", refuse)
    called = []

    async def fake_pair(address, pin):
        called.append(pin)
        return 0

    assert link.run_pair("AA:BB", str(f), pair=fake_pair) != 0
    assert called == []
    out = capsys.readouterr().out
    assert "could not delete" in out and "123456" not in out


def test_interactive_pin_is_hidden_and_validated(capsys):
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        return "12x"

    async def fake_pair(address, pin):  # pragma: no cover - must not run
        raise AssertionError("paired with a bad PIN")

    assert link.run_pair("AA:BB", None, pair=fake_pair, ask=ask) != 0
    assert prompts and "12x" not in capsys.readouterr().out
    assert link.run_pair.__defaults__[-1] is link.getpass.getpass


def test_config_with_byte_order_mark(tmp_path):
    """Windows PowerShell 5 'Set-Content -Encoding UTF8' adds a BOM; the bridge must still start."""
    cfg = tmp_path / "config.json"
    cfg.write_bytes(b"\xef\xbb\xbf" + b'{"backend": "fake", "read_only": false, "port": 5050}')
    loaded = link.load_config(str(cfg))
    assert loaded["backend"] == "fake" and loaded["read_only"] is False


# ----------------------------------------------------------------- config types


def _write_cfg(tmp_path, **values):
    import json

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(values), encoding="utf-8")
    return str(cfg)


@pytest.mark.parametrize("bad", ["false", "true", 0, 1, None, [], {}])
def test_read_only_must_be_a_json_boolean(tmp_path, bad):
    path = _write_cfg(tmp_path, backend="fake", read_only=bad)
    with pytest.raises(link.ConfigError, match="read_only"):
        link.load_config(path)


def test_live_style_config_still_loads(tmp_path):
    """A Windows bridge config: BOM, read_only false, listen tailscale, allow /32."""
    cfg = tmp_path / "config.json"
    cfg.write_bytes(
        b"\xef\xbb\xbf"
        + b'{"backend": "ble", "ble_address": "AA:BB:CC:DD:EE:FF", "listen": ["tailscale"],'
        + b' "port": 5050, "allow": ["100.64.0.10/32"], "read_only": false,'
        + b' "log_file": "logs\\\\link.log", "status_file": "logs\\\\status.json"}'
    )
    loaded = link.load_config(str(cfg))
    assert loaded["read_only"] is False and loaded["listen"] == ["tailscale"]
    assert link.load_config(None)["read_only"] is True


@pytest.mark.parametrize(
    "values",
    [
        {"port": "5050"},
        {"port": True},
        {"port": 70000},
        {"serial_baud": 1.5},
        {"backend": "bt"},
        {"listen": "tailscale"},
        {"listen": []},
        {"listen": ["0.0.0.0"]},
        {"allow": "100.64.0.10"},
        {"allow": [123]},
        {"allow": ["100.64.0.10/24"]},
        {"fake_traffic": "no"},
        {"ble_address": 5},
        {"surprise": 1},
    ],
)
def test_config_value_types_are_checked(tmp_path, values):
    with pytest.raises(link.ConfigError):
        link.load_config(_write_cfg(tmp_path, **values))


def test_bad_config_refuses_to_start_and_says_why(tmp_path, monkeypatch):
    log_file = tmp_path / "logs" / "link.log"
    path = _write_cfg(tmp_path, backend="fake", read_only="false", log_file=str(log_file))
    started = []
    monkeypatch.setattr(link.asyncio, "run", lambda *a, **k: started.append(a))
    assert link.main(["--config", path]) == 2
    assert started == []
    assert "read_only must be true or false" in log_file.read_text(encoding="utf-8")
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    assert link.main(["--config", str(tmp_path / "broken.json")]) == 2


def test_link_refuses_non_boolean_read_only():
    with pytest.raises(TypeError):
        link.Link(
            link.FakeBackend(traffic=False, seed=7),
            ["127.0.0.1"],
            0,
            allow=["127.0.0.1"],
            read_only="false",
        )  # type: ignore[arg-type]


# ----------------------------------------------------------------- allow-list entries


def test_allow_bare_address_is_one_host_and_cidr_must_be_canonical():
    import ipaddress

    assert link.parse_allow("100.64.0.10") == ipaddress.ip_network("100.64.0.10/32")
    assert link.parse_allow(" fd7a:115c:a1e0::1 ") == ipaddress.ip_network("fd7a:115c:a1e0::1/128")
    assert link.parse_allow("100.64.0.0/10") == ipaddress.ip_network("100.64.0.0/10")
    assert link.parse_allow("100.64.0.10/32") == ipaddress.ip_network("100.64.0.10/32")
    for bad in ("100.64.0.10/24", "fd7a::1/64", "myhost", "", "fe80::1%12", "100.64.0.10/33"):
        with pytest.raises(ValueError):
            link.parse_allow(bad)
    with pytest.raises(ValueError):
        link.Link(link.FakeBackend(traffic=False, seed=7), ["127.0.0.1"], 0, allow=["10.0.0.5/8"])
    lk = _link(allow=["100.64.0.10"])
    assert lk.peer_allowed("100.64.0.10") and not lk.peer_allowed("100.64.0.11")


# ----------------------------------------------------------------- slow clients


class _StuckTransport:
    def __init__(self) -> None:
        self.aborted = False

    def abort(self) -> None:
        self.aborted = True


class _StuckWriter:
    """A peer that never reads: drain() never finishes."""

    def __init__(self) -> None:
        self.transport = _StuckTransport()
        self.written: list[bytes] = []

    def is_closing(self) -> bool:
        return self.transport.aborted

    def write(self, data: bytes) -> None:
        self.written.append(data)

    async def drain(self) -> None:
        await asyncio.Event().wait()

    def close(self) -> None:
        pass


async def test_client_that_stops_reading_is_dropped_after_drain_timeout(monkeypatch):
    monkeypatch.setattr(link, "DRAIN_TIMEOUT", 0.1)
    w = _StuckWriter()
    c = link.Client(None, w, "slow", 1)  # type: ignore[arg-type]
    c.start_writer()
    assert c.write_frame(b"\x80hello")
    for _ in range(100):
        if w.transport.aborted:
            break
        await asyncio.sleep(0.01)
    assert w.transport.aborted and c.stalled and c.closed
    assert not c.write_frame(b"\x80more")


async def test_client_queue_is_bounded():
    w = _StuckWriter()
    c = link.Client(None, w, "slow", 1)  # type: ignore[arg-type]
    c.start_writer()
    results = [c.write_frame(b"\x80" + b"x" * 100) for _ in range(link.OUT_QUEUE_FRAMES + 10)]
    assert results[: link.OUT_QUEUE_FRAMES] == [True] * link.OUT_QUEUE_FRAMES
    assert not any(results[link.OUT_QUEUE_FRAMES :])
    assert w.transport.aborted and c.stalled and c.queued_bytes == 0
    c.close()


async def test_stalled_tcp_client_is_cut_off_and_link_keeps_working(monkeypatch):
    import socket

    monkeypatch.setattr(link, "DRAIN_TIMEOUT", 0.3)
    lk = _link()
    task, port = await _start(lk)
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.setblocking(False)
        await asyncio.get_running_loop().sock_connect(sock, ("127.0.0.1", port))
        r, w = await asyncio.open_connection(sock=sock)  # never reads
        for _ in range(100):
            if lk.client is not None:
                break
            await asyncio.sleep(0.01)
        assert lk.client is not None
        peak = 0
        for _ in range(5000):  # up to ~55 MB of pushes, far more than any buffer
            if lk.client is None:
                break
            for _ in range(64):
                lk._from_radio(b"\x80" + b"x" * 170)
            if lk.client is not None:
                peak = max(peak, lk.client.queued_bytes)
            await asyncio.sleep(0)
        for _ in range(100):
            if lk.client is None:
                break
            await asyncio.sleep(0.01)
        assert lk.client is None
        assert lk.stats.slow_clients_dropped == 1
        assert peak <= link.OUT_QUEUE_BYTES
        w.close()
        # a well-behaved client still gets in and is served
        r2, w2 = await asyncio.open_connection("127.0.0.1", port)
        assert (await _request(r2, w2, b"\x16\x03"))[0] == 13
        w2.close()
    finally:
        await _stop(lk, task)


# ----------------------------------------------------------------- listener follows address


class _FakeServer:
    def __init__(self, addr: str) -> None:
        self.addr = addr
        self.closed = False

    def close(self) -> None:
        self.closed = True


async def test_listener_follows_tailscale_address_change():
    current: dict = {"addrs": {"100.64.0.20"}}

    def lookup():
        if current["addrs"] is None:
            raise OSError("lookup failed")
        return set(current["addrs"])

    lk = link.Link(
        link.FakeBackend(traffic=False, seed=7),
        ["tailscale", "127.0.0.1"],
        5050,
        allow=["100.64.0.10"],
        tailscale_lookup=lookup,
    )
    made: list[_FakeServer] = []

    async def serve(addr):
        made.append(_FakeServer(addr))
        return made[-1]

    lk._serve = serve  # type: ignore[method-assign]
    assert await lk.bind() is True
    assert sorted(lk.bound) == ["100.64.0.20", "127.0.0.1"]
    assert await lk.bind() is True and len(made) == 2  # nothing changed, nothing rebound

    current["addrs"] = {"100.64.0.99"}  # Tailscale gave this machine a new address
    assert await lk.bind() is True
    assert sorted(lk.bound) == ["100.64.0.99", "127.0.0.1"]
    assert made[0].closed and not made[1].closed

    current["addrs"] = None  # a failed lookup closes nothing
    assert await lk.bind() is False
    assert sorted(lk.bound) == ["100.64.0.99", "127.0.0.1"]

    current["addrs"] = set()  # interface gone: stop listening there
    assert await lk.bind() is False
    assert lk.bound == ["127.0.0.1"] and made[2].closed


# ----------------------------------------------------------------- PIN file cleanup


@pytest.mark.parametrize("content", [b"\xff\xfe\xfa not utf-8", b"12a456", b"1234567", b""])
def test_bad_pin_file_is_always_deleted(tmp_path, content, capsys):
    f = tmp_path / "pin.txt"
    f.write_bytes(content)

    async def fake_pair(address, pin):  # pragma: no cover - must not run
        raise AssertionError("paired with a bad PIN file")

    assert link.run_pair("AA:BB", str(f), pair=fake_pair) == 3
    assert not f.exists()
    assert "Pairing not started" in capsys.readouterr().out


def test_unreadable_pin_file_is_still_deleted(tmp_path, monkeypatch):
    f = tmp_path / "pin.txt"
    f.write_text("123456", encoding="utf-8")

    def refuse(self, *a, **k):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(link.Path, "read_bytes", refuse)

    async def fake_pair(address, pin):  # pragma: no cover - must not run
        raise AssertionError("paired without a PIN")

    assert link.run_pair("AA:BB", str(f), pair=fake_pair) == 3
    assert not f.exists()
