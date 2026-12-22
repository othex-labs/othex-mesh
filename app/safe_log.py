"""Othex 1.2.1: what went wrong with a delivery, without anything secret in it.

The text of an exception from an HTTP, MQTT or cloud library often quotes what it was
given: an address with a password or a token in it, a header, or what the server sent
back. Those texts land in the app's log, in the integration's status and from there in
the debug snapshot that people paste into public issues. So nothing here ever uses
such a text: the answers are fixed sentences, status codes, the operating system's
own error text and the names of exception classes.
"""

from __future__ import annotations

import logging
import os
import re
import socket
import ssl
from collections.abc import Iterator
from typing import Any

import aiomqtt
import httpx
import paho.mqtt.client as paho
from aiomqtt.exceptions import MqttConnectError

_MAX_DEPTH = 8
_CODE = re.compile(r"[A-Za-z.]{1,64}|[0-9]{3}")


def _chain(exc: BaseException) -> Iterator[BaseException]:
    """The exception and what led to it, also when that was hidden with "from None"."""
    todo, seen = [exc], set()
    while todo and len(seen) < _MAX_DEPTH:
        current = todo.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        if isinstance(current, BaseExceptionGroup):
            todo.extend(current.exceptions)
        for cause in (current.__cause__, current.__context__):
            if cause is not None:
                todo.append(cause)


def _mqtt(exc: aiomqtt.MqttError) -> str | None:
    code = getattr(exc, "rc", None)
    if isinstance(code, int):
        if isinstance(exc, MqttConnectError):
            return paho.connack_string(code)
        return paho.error_string(code)
    name = getattr(code, "getName", None)  # a paho ReasonCode: one of a fixed list
    return f"MQTT: {name()}" if callable(name) else None


def _specific(exc: BaseException) -> str | None:
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "Timed out"
    if isinstance(exc, ConnectionRefusedError):
        return "Connection refused"
    if isinstance(exc, socket.gaierror):
        return "Host name not found"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "The server's certificate was not accepted"
    if isinstance(exc, ssl.SSLError):
        return "TLS problem"
    if isinstance(exc, OSError) and isinstance(exc.errno, int):
        return os.strerror(exc.errno)
    if isinstance(exc, (httpx.InvalidURL, httpx.LocalProtocolError, httpx.UnsupportedProtocol)):
        return "The request settings are not valid (URL or headers)"
    if isinstance(exc, UnicodeError):
        return "The request settings are not valid (URL or headers)"
    if isinstance(exc, aiomqtt.MqttError):
        return _mqtt(exc)
    response: Any = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        return f"HTTP {status}"
    if isinstance(response, dict):  # an AWS error: only its code, "AccessDenied"
        error = response.get("Error")
        code = error.get("Code") if isinstance(error, dict) else None
        if isinstance(code, str) and _CODE.fullmatch(code):
            return code
    return None


def describe(exc: BaseException) -> str:
    """A short text for people about what went wrong. Never the exception's own text."""
    for current in _chain(exc):
        if text := _specific(current):
            return text
    return type(exc).__name__


def where(exc: BaseException) -> str:
    """The file and line it came from, for a log line that has no traceback."""
    tb = exc.__traceback__
    if tb is None:
        return "unknown place"
    while tb.tb_next is not None:
        tb = tb.tb_next
    return f"{os.path.basename(tb.tb_frame.f_code.co_filename)}:{tb.tb_lineno}"


def host_of(url: str | httpx.URL) -> str:
    """The server of an address, without the user name, path and query."""
    try:
        url = httpx.URL(url)
    except (httpx.InvalidURL, TypeError):
        return "an address that is not valid"
    port = f":{url.port}" if url.port is not None else ""
    return f"{url.scheme}://{url.host}{port}"


class _HostOnly(logging.Filter):
    """httpx logs every request at INFO: its address, where a password, a token or what
    somebody asked the bot can be, and the words the server put next to its status. Only
    the server and the status number are kept."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 2 and isinstance(args[1], httpx.URL):
            status = next((a for a in args[2:] if isinstance(a, int)), "")
            record.msg = "HTTP Request: %s %s %s"
            record.args = (args[0], host_of(args[1]), status)
        return True


_APPRISE_STATUS = re.compile(r"\berror=([1-5][0-9]{2})\b")


class _AppriseWords(logging.Filter):
    """Apprise quotes the address it was given, with its token, and what the service sent
    back, also in its errors. Only that something went wrong and the HTTP status are kept."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno < logging.WARNING:
            return False
        status = _APPRISE_STATUS.search(record.getMessage())
        record.msg = (
            f"A notification service answered HTTP {status[1]}"
            if status
            else "A notification address was not accepted, or its service did not take the message"
        )
        record.args = ()
        record.exc_info = record.exc_text = record.stack_info = None
        return True


def _install(logger_name: str, words: logging.Filter) -> None:
    target = logging.getLogger(logger_name)
    if not any(isinstance(f, type(words)) for f in target.filters):
        target.addFilter(words)


_install("httpx", _HostOnly())
_install("apprise", _AppriseWords())
