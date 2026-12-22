"""Requests that end when the bot is switched off, also halfway through a connection.

Asking before a request is not enough: its host is looked up after that, which can take
seconds, and then it is connected to and sent. :func:`gate` makes a client ask again right
before each of those steps, so no further connection is begun and nothing more is sent once
the answer is no. A connection just being opened then is closed again, unused.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from itertools import zip_longest
from typing import Any

import httpcore
import httpx

Check = Callable[[], None]  # raises when nothing more may go out
Resolver = Callable[[str, int], Awaitable[list[str]]]

# How long one address may take before the next one is tried next to it (RFC 8305)
NEXT_ADDRESS_SECONDS = 0.25


async def system_resolve(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def gate(client: httpx.AsyncClient, check: Check, *, look_up: bool = True) -> None:
    """Have ``client`` call ``check`` before it connects and before it sends anything.

    ``look_up=False``: its connections look the host up and check in between by themselves.
    A transport without sockets (a test's) stays as it is. Proxies are kept. When the
    connections cannot be checked (another httpx), nothing is asked: an ``httpx`` error.
    """
    for transport in (client._transport, *client._mounts.values()):
        pool: Any = getattr(transport, "_pool", None)
        backend = getattr(pool, "_network_backend", None)
        if backend is None and isinstance(transport, httpx.AsyncHTTPTransport):
            raise httpx.TransportError("connections cannot be checked with this httpx")
        if backend is not None:
            if look_up:
                backend = _ByAddress(backend, check)
            pool._network_backend = _Gated(backend, check)


class _GatedStream(httpcore.AsyncNetworkStream):
    def __init__(self, inner: httpcore.AsyncNetworkStream, check: Check) -> None:
        self._inner = inner
        self._check = check

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self._inner.read(max_bytes, timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._check()
        await self._inner.write(buffer, timeout)

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def start_tls(
        self, ssl_context: Any, server_hostname: str | None = None, timeout: float | None = None
    ) -> httpcore.AsyncNetworkStream:
        await still_open(self._inner, self._check)
        inner = await self._inner.start_tls(ssl_context, server_hostname, timeout)
        return await gated_stream(inner, self._check)

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)


async def still_open(stream: httpcore.AsyncNetworkStream, check: Check) -> None:
    """Ask again; ``stream`` is closed right away when the answer is no by now."""
    try:
        check()
    except BaseException:
        await stream.aclose()
        raise


async def gated_stream(
    inner: httpcore.AsyncNetworkStream, check: Check
) -> httpcore.AsyncNetworkStream:
    await still_open(inner, check)
    return _GatedStream(inner, check)


class _Gated(httpcore.AsyncNetworkBackend):
    def __init__(self, inner: Any, check: Check) -> None:
        self._inner = inner
        self._check = check

    async def connect_tcp(self, *args: Any, **kwargs: Any) -> httpcore.AsyncNetworkStream:
        self._check()
        return await gated_stream(await self._inner.connect_tcp(*args, **kwargs), self._check)

    async def connect_unix_socket(self, *args: Any, **kwargs: Any) -> httpcore.AsyncNetworkStream:
        self._check()
        stream = await self._inner.connect_unix_socket(*args, **kwargs)
        return await gated_stream(stream, self._check)

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def _is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _in_turn(addrs: list[str]) -> list[str]:
    """IPv4 and IPv6 in turn, starting with the system's first choice."""
    first = [a for a in addrs if (":" in a) == (":" in addrs[0])]
    other = [a for a in addrs if a not in first]
    return [a for pair in zip_longest(first, other) for a in pair if a is not None]


_closing: set[asyncio.Future] = set()  # kept here until they are done


async def _close_all(connecting: set[asyncio.Future]) -> None:
    """Close what the ended tries of :meth:`_ByAddress._first` opened all the same."""
    for late in await asyncio.gather(*connecting, return_exceptions=True):
        if not isinstance(late, BaseException):
            with contextlib.suppress(Exception):
                await late.aclose()


class _ByAddress(httpcore.AsyncNetworkBackend):
    """Looks the host up itself, so that the check comes between that and the connection.
    Several addresses are tried as usual: the next one soon, the first to answer wins."""

    def __init__(self, inner: Any, check: Check) -> None:
        self._inner = inner
        self._check = check

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        async def connect(addr: str) -> httpcore.AsyncNetworkStream:
            self._check()  # in the task that connects, with no wait in between
            return await self._inner.connect_tcp(
                addr,
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

        if _is_address(host):
            return await connect(host)
        try:
            async with asyncio.timeout(timeout):
                addrs = await system_resolve(host, port)
                if not addrs:
                    raise httpcore.ConnectError(f"no address for {host}")
                return await self._first(connect, _in_turn(addrs))
        except TimeoutError as exc:
            raise httpcore.ConnectTimeout(str(exc)) from exc
        except OSError as exc:
            raise httpcore.ConnectError(str(exc)) from exc

    async def _first(self, connect: Callable[[str], Awaitable[Any]], addrs: list[str]) -> Any:
        left = list(addrs)
        running: set[asyncio.Future] = set()
        failed: BaseException | None = None
        winner = None
        used = False
        try:
            while winner is None and (left or running):
                if left:
                    running.add(asyncio.ensure_future(connect(left.pop(0))))
                done, _ = await asyncio.wait(
                    running,
                    timeout=NEXT_ADDRESS_SECONDS if left else None,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in done:
                    if winner is None and task.exception() is None:
                        winner = task
                    elif task.exception() is not None:
                        running.discard(task)
                        failed = failed or task.exception()
                        self._check()  # refused: do not wait for the others either
            if winner is None:
                assert failed is not None  # every address failed
                raise failed
            used = True
            running.discard(winner)
            return winner.result()
        finally:
            for task in running:
                task.cancel()
            # On its own, so that it is done whatever happens to this lookup; and with no
            # wait here for one that is used, which a cancellation could leave open.
            closing = asyncio.ensure_future(_close_all(running))
            _closing.add(closing)
            closing.add_done_callback(_closing.discard)
            if not used:
                await asyncio.shield(closing)

    async def connect_unix_socket(self, *args: Any, **kwargs: Any) -> httpcore.AsyncNetworkStream:
        return await self._inner.connect_unix_socket(*args, **kwargs)

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)
