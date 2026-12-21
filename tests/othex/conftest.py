"""Othex tests never reach the network.

Every lookup (search, news, scores, prices, Wikipedia, pages) goes through a
fake HTTP transport that refuses the call, and DNS answers nothing, unless a
test installs its own fakes on ``engine.lookups``.

Under that, a real barrier: a socket may only connect or send (TCP, UDP,
sendmsg) to a loopback address or a unix socket, and every name lookup
(getaddrinfo, gethostbyname*, gethostbyaddr, getnameinfo) only answers for
localhost. A code path
that slips past the fakes fails the test instead of going out.
"""

import ipaddress
import socket

import httpx
import pytest

from app.othex.bot import lookup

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


def _refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("network is off in tests", request=request)


async def _no_dns(host: str, port: int) -> list[str]:
    raise OSError("DNS is off in tests")


@pytest.fixture(autouse=True)
def _no_lookup_network(monkeypatch):
    monkeypatch.setattr(lookup, "default_transport", lambda: httpx.MockTransport(_refuse))
    monkeypatch.setattr(
        lookup,
        "pinned_page_transport",
        lambda resolve=None, inner=None: httpx.MockTransport(_refuse),
    )
    monkeypatch.setattr(lookup, "system_resolve", _no_dns)


@pytest.fixture(autouse=True)
def _fresh_keyword_cache():
    """Ask keyword replies are cached for minutes: every test starts empty."""
    from app.othex.bot import keywords

    keywords.clear_cache()
    yield
    keywords.clear_cache()
