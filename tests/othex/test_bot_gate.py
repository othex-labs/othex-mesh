"""Switched off halfway through a request: nothing is connected to or sent after that.

The network is a stand-in below httpx (fake DNS, fake sockets), so these tests see what
would really be connected to and sent. Two use a small server on this computer.
"""

from __future__ import annotations

import asyncio
import json
import ssl

import httpcore
import httpx
import pytest

from app.othex.bot import gatednet
from app.othex.bot.llm import SWITCHED_OFF, LlmClient
from app.othex.bot.lookup import BlockedError, Lookups, pinned_page_transport
from app.othex.bot.weather import UNAVAILABLE, WeatherClient

pytestmark = pytest.mark.asyncio

PUBLIC = "93.184.216.34"


class Stream(httpcore.AsyncNetworkStream):
    def __init__(self, net: Net) -> None:
        self.net = net

    async def read(self, max_bytes, timeout=None):
        return b""

    async def write(self, buffer, timeout=None):
        self.net.sent.append(buffer)

    async def aclose(self):
        self.net.closed += 1

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        assert isinstance(ssl_context, ssl.SSLContext)
        self.net.step("tls")
        return self

    def get_extra_info(self, info):
        return None


class Net:
    """Records what is looked up, connected to and sent; ``off_at`` names the step during
    which the bot is switched off."""

    def __init__(self) -> None:
        self.off_at = ""
        self.off = False
        self.asked: list[str] = []
        self.connected: list[str] = []
        self.sent: list[bytes] = []
        self.closed = 0

    def step(self, name: str) -> None:
        if name == self.off_at:
            self.off = True

    async def resolve(self, host, port):
        self.asked.append(host)
        self.step("dns")
        return [PUBLIC]

    async def connect_tcp(self, host, port, **_kw):
        self.connected.append(host)
        self.step("connect")
        return Stream(self)


@pytest.fixture
def net(monkeypatch):
    net = Net()
    monkeypatch.setattr(gatednet, "system_resolve", net.resolve)

    async def connect_tcp(_self, host, port, **kw):
        return await net.connect_tcp(host, port, **kw)

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect_tcp)
    return net


async def ask_api(net, _key):
    transport = httpx.AsyncHTTPTransport(trust_env=False)
    look = Lookups(transport=transport).session(stop=lambda: net.off)
    with pytest.raises((BlockedError, httpx.HTTPError)) as failed:
        await look.lk.get_api("https://api.duckduckgo.com/", params={"q": "blue boats"})
    return isinstance(failed.value, BlockedError)


async def ask_page(net, _key):
    look = Lookups(
        page_transport=pinned_page_transport(net.resolve, net), resolve=net.resolve
    ).session(stop=lambda: net.off)
    with pytest.raises((BlockedError, httpx.HTTPError)) as failed:
        await look.lk.get_page("https://pages.acme.example/x")
    return isinstance(failed.value, BlockedError)


async def ask_weather(net, _key):
    assert await WeatherClient().lookup("Springfield", stop=lambda: net.off) == UNAVAILABLE
    return net.off


async def ask_model(net, key):
    result = await LlmClient().ask(
        "how are blue boats made?",
        base_url="https://ai.acme.example/v1",
        model="m",
        key_file=key,
        stop=lambda: net.off,
    )
    assert not result.ok
    return result.error == SWITCHED_OFF


@pytest.fixture
def key(tmp_path):
    file = tmp_path / "key"
    file.write_text("made-up-key")
    file.chmod(0o600)
    return str(file)


@pytest.mark.parametrize("ask", [ask_api, ask_page, ask_weather, ask_model])
class TestSwitchedOffHalfway:
    async def test_while_the_host_is_looked_up(self, net, key, ask):
        net.off_at = "dns"
        assert await ask(net, key)
        assert len(net.asked) == 1
        assert net.connected == [] and net.sent == []

    @pytest.mark.parametrize("step", ["connect", "tls"])
    async def test_while_it_connects(self, net, key, ask, step):
        net.off_at = step
        assert await ask(net, key)
        assert net.connected == [PUBLIC]
        assert net.sent == [] and net.closed == 1

    async def test_left_on_it_is_sent(self, net, key, ask):
        assert not await ask(net, key)
        assert net.connected == [PUBLIC] and net.sent


async def test_nothing_is_asked_when_connections_cannot_be_checked():
    """Another httpx, built differently inside: an error, not an unchecked connection."""
    async with httpx.AsyncClient(trust_env=False) as client:
        del client._transport._pool._network_backend
        with pytest.raises(httpx.HTTPError):
            gatednet.gate(client, lambda: None)


class Dial:
    """Addresses that answer after a time, or not at all (None), or fail ("no")."""

    def __init__(self, **answers) -> None:
        self.answers = {k.replace("_", "."): v for k, v in answers.items()}
        self.net = Net()
        self.tried: list[str] = []
        self.dropped: list[str] = []

    async def connect_tcp(self, host, port, **_kw):
        self.tried.append(host)
        after = self.answers[host]
        if after == "no":
            raise httpcore.ConnectError(f"{host} refused")
        try:
            await asyncio.sleep(3600 if after is None else after)
        except asyncio.CancelledError:
            self.dropped.append(host)
            raise
        stream = Stream(self.net)
        stream.host = host
        return stream

    async def connect(self, addrs, monkeypatch, timeout=5.0):
        async def resolve(_host, _port):
            return addrs

        monkeypatch.setattr(gatednet, "system_resolve", resolve)
        monkeypatch.setattr(gatednet, "NEXT_ADDRESS_SECONDS", 0.02)
        backend = gatednet._ByAddress(self, lambda: None)
        return await backend.connect_tcp("acme.example", 443, timeout=timeout)


class TestSeveralAddresses:
    async def test_a_silent_one_does_not_hold_up_the_next(self, monkeypatch):
        dial = Dial(a_1=None, a_2=0)
        assert (await dial.connect(["a.1", "a.2"], monkeypatch)).host == "a.2"
        await asyncio.sleep(0)
        assert dial.dropped == ["a.1"]

    async def test_a_lookup_cancelled_as_one_connects_leaves_nothing_open(self, monkeypatch):
        dial, closed = Dial(a_1=None, a_2=0), []
        monkeypatch.setattr(Stream, "aclose", lambda s: closed.append(s) or asyncio.sleep(0))
        real = dial.connect_tcp

        async def slow_to_stop(host, port, **kw):
            try:
                return await real(host, port, **kw)
            except asyncio.CancelledError:
                await asyncio.sleep(0.05)
                raise

        monkeypatch.setattr(dial, "connect_tcp", slow_to_stop)
        lookup = asyncio.create_task(dial.connect(["a.1", "a.2"], monkeypatch))
        while not dial.dropped:  # a.2 is there, a.1 is told to stop
            await asyncio.sleep(0)
        lookup.cancel()
        result = (await asyncio.gather(lookup, return_exceptions=True))[0]
        assert closed or getattr(result, "host", "") == "a.2"  # closed, or in use
        await asyncio.sleep(0.1)
        assert not gatednet._closing

    async def test_after_a_refusal_the_next_is_tried(self, monkeypatch):
        dial = Dial(a_1="no", a_2=0)
        assert (await dial.connect(["a.1", "a.2"], monkeypatch)).host == "a.2"

    async def test_the_first_is_enough(self, monkeypatch):
        dial = Dial(a_1=0, a_2=0)
        assert (await dial.connect(["a.1", "a.2"], monkeypatch)).host == "a.1"
        assert dial.tried == ["a.1"]

    async def test_all_refused(self, monkeypatch):
        with pytest.raises(httpcore.ConnectError, match="a.1 refused"):
            await Dial(a_1="no", a_2="no").connect(["a.1", "a.2"], monkeypatch)

    async def test_none_answers_in_time(self, monkeypatch):
        dial = Dial(a_1=None, a_2=None)
        with pytest.raises(httpcore.ConnectTimeout):
            await dial.connect(["a.1", "a.2"], monkeypatch, timeout=0.1)
        assert sorted(dial.dropped) == ["a.1", "a.2"]

    async def test_no_address(self, monkeypatch):
        with pytest.raises(httpcore.ConnectError):
            await Dial().connect([], monkeypatch)

    async def test_a_name_that_is_not_known(self, monkeypatch):
        async def resolve(_host, _port):
            raise OSError("Name or service not known")

        monkeypatch.setattr(gatednet, "system_resolve", resolve)
        with pytest.raises(httpcore.ConnectError, match="not known"):
            await gatednet._ByAddress(Dial(), lambda: None).connect_tcp("acme.example", 443)

    async def test_both_kinds_in_turn(self):
        assert gatednet._in_turn(["::1", "::2", "a.1", "a.2", "a.3"]) == [
            "::1",
            "a.1",
            "::2",
            "a.2",
            "a.3",
        ]

    async def test_switched_off_before_the_next_one(self, monkeypatch):
        dial, off = Dial(a_1=None, a_2=0), []

        def check():
            if off:
                raise BlockedError("switched off")
            off.append(True)

        async def resolve(_host, _port):
            return ["a.1", "a.2"]

        monkeypatch.setattr(gatednet, "system_resolve", resolve)
        monkeypatch.setattr(gatednet, "NEXT_ADDRESS_SECONDS", 0.02)
        with pytest.raises(BlockedError):
            await gatednet._ByAddress(dial, check).connect_tcp("acme.example", 443)
        assert dial.tried == ["a.1"] and dial.dropped == ["a.1"]

    @pytest.mark.parametrize("order", [("a.1", "a.2"), ("a.2", "a.1")])
    async def test_switched_off_as_one_connects_and_another_fails(self, monkeypatch, order):
        """Both end in the same moment: the open one is closed again, unused."""
        dial, off, both = Dial(), [], asyncio.Event()

        class Open:
            async def aclose(self):
                dial.dropped.append("a.1")

        async def connect(addr):
            dial.tried.append(addr)
            if len(dial.tried) == 2:
                off.append(True)
                both.set()
            await both.wait()
            if addr == "a.2":
                raise httpcore.ConnectError("a.2 refused")
            return Open()

        def check():
            if off:
                raise BlockedError("switched off")

        monkeypatch.setattr(gatednet, "NEXT_ADDRESS_SECONDS", 0.02)
        for _ in range(20):  # the two come back in any order
            for seen in (dial.tried, dial.dropped, off, both):
                seen.clear()
            with pytest.raises(BlockedError):
                await gatednet._ByAddress(dial, check)._first(connect, list(order))
            assert dial.dropped == ["a.1"]


class TestSwitchedOffJustBefore:
    """The check comes right before each step, not some moments earlier."""

    async def test_a_connection_that_was_about_to_begin(self, net, monkeypatch):
        async def resolve(_host, _port):
            # runs before the task that connects does
            asyncio.get_running_loop().call_soon(setattr, net, "off", True)
            return [PUBLIC, "93.184.216.35"]

        def check():
            if net.off:
                raise BlockedError("switched off")

        monkeypatch.setattr(gatednet, "system_resolve", resolve)
        with pytest.raises(BlockedError):
            await gatednet._ByAddress(net, check).connect_tcp("acme.example", 443)
        assert net.connected == []

    async def test_a_proxy_that_just_connected_us(self, net, monkeypatch):
        """Nothing goes to the site behind it, not even the start of the encryption."""
        steps = []

        async def read(stream, max_bytes, timeout=None):
            stream.net.off = True
            return b"HTTP/1.1 200 Connection established\r\n\r\n"

        monkeypatch.setattr(Stream, "read", read)
        monkeypatch.setattr(net, "step", steps.append)

        def check():
            if net.off:
                raise BlockedError("switched off")

        async with httpx.AsyncClient(proxy="http://proxy.acme.example:3128") as client:
            gatednet.gate(client, check)
            with pytest.raises(BlockedError):
                await client.get("https://pages.acme.example/x")
        assert net.asked == ["proxy.acme.example"] and len(net.sent) >= 1
        assert b"CONNECT" in net.sent[0] and "tls" not in steps and net.closed >= 1


class TestARealServer:
    async def _ask(self, base_url, key):
        """One question to a small model server on this computer: (answer, request line)."""
        lines = []

        async def answer(reader, writer):
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            lines.append(head.split("\r\n")[0])
            size = int(head.lower().split("content-length: ")[1].split("\r\n")[0])
            await reader.readexactly(size)
            body = json.dumps({"choices": [{"message": {"content": "With paint."}}]}).encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n")
            writer.write(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(answer, "127.0.0.1", 0)
        async with server:
            port = server.sockets[0].getsockname()[1]
            result = await LlmClient().ask(
                "how are blue boats made?",
                base_url=base_url(port),
                model="m",
                key_file=key,
                stop=lambda: False,
            )
        return result, lines

    async def test_by_name(self, key):
        result, lines = await self._ask(lambda port: f"http://localhost:{port}/v1", key)
        assert result.ok and result.text == "With paint."
        assert lines == ["POST /v1/chat/completions HTTP/1.1"]

    async def test_a_proxy_of_the_environment_is_still_used(self, key, monkeypatch):
        def base_url(port):
            for name in ("NO_PROXY", "no_proxy", "http_proxy"):
                monkeypatch.delenv(name, raising=False)
            monkeypatch.setenv("HTTP_PROXY", f"http://localhost:{port}")
            return "http://ai.acme.example/v1"

        result, lines = await self._ask(base_url, key)
        assert result.ok
        assert lines == ["POST http://ai.acme.example/v1/chat/completions HTTP/1.1"]
