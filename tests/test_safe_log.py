"""Othex 1.2.1: what an integration says about a failure holds nothing secret.

The debug snapshot quotes the log and the integrations' errors, and people paste it into
public issues. Every value below is made up.
"""

from __future__ import annotations

import ast
import asyncio
import errno
import logging
import os
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import aiomqtt
import httpx
import pytest

from app import config
from app.fanout.apprise_mod import _send_sync
from app.fanout.manager import FanoutManager
from app.fanout.map_upload import MapUploadModule
from app.fanout.webhook import WebhookModule
from app.repository import RawPacketRepository
from app.safe_log import describe, host_of, where

SECRET = "hunter2-synthetic"
MESSAGE = {"type": "PRIV", "text": "hi", "conversation_key": "ab" * 32, "id": 1}


@pytest.fixture
def log(caplog):
    caplog.set_level(logging.DEBUG)
    return caplog


def clean(log, *texts) -> None:
    for text in (log.text, *(str(t) for t in texts)):
        assert SECRET not in text


@pytest.mark.parametrize(
    ("exc", "text"),
    [
        (httpx.ConnectTimeout(SECRET), "Timed out"),
        (TimeoutError(SECRET), "Timed out"),
        (httpx.InvalidURL(SECRET), "The request settings are not valid (URL or headers)"),
        (httpx.LocalProtocolError(SECRET), "The request settings are not valid (URL or headers)"),
        (socket.gaierror(-2, SECRET), "Host name not found"),
        (ConnectionRefusedError(111, SECRET), "Connection refused"),
        (OSError(errno.EHOSTUNREACH, SECRET), os.strerror(errno.EHOSTUNREACH)),
        (ssl.SSLCertVerificationError(SECRET), "The server's certificate was not accepted"),
        (aiomqtt.MqttError(SECRET), "MqttError"),
        (RuntimeError(SECRET), "RuntimeError"),
    ],
)
def test_only_fixed_texts(exc, text):
    assert describe(exc) == text


# Names a message, a question or an answer goes by in the app
WRITTEN = {"text", "message_text", "body_text", "full_text", "content", "excerpt"}
WRITTEN |= {"question", "answer", "reply", "prompt", "query", "q", "search", "words"}


def test_the_reason_behind_it_is_found():
    try:
        try:
            raise ConnectionRefusedError(111, SECRET)
        except OSError as inner:
            raise httpx.ConnectError(SECRET) from inner
    except httpx.ConnectError as exc:
        assert describe(exc) == "Connection refused"
        assert where(exc).startswith("test_safe_log.py:")


def test_an_odd_cloud_error_code_is_not_repeated():
    denied = RuntimeError(SECRET)
    denied.response = {"Error": {"Code": "AccessDenied", "Message": SECRET}}
    assert describe(denied) == "AccessDenied"
    denied.response = {"Error": {"Code": SECRET}}
    assert describe(denied) == "RuntimeError"


def test_host_of():
    assert host_of(f"https://user:{SECRET}@hooks.example/{SECRET}?t={SECRET}") == (
        "https://hooks.example"
    )
    assert host_of("http://hooks.example:8080/x") == "http://hooks.example:8080"
    assert SECRET not in host_of(f"http://hooks.example:{SECRET}/")


@pytest.mark.parametrize(
    "settings",
    [
        # httpx quotes a header it does not take
        {"url": "http://127.0.0.1:9/x", "headers": {"Authorization": f"Bearer {SECRET}\n"}},
        {"url": f"http://user:{SECRET}@127.0.0.1:9/{SECRET}"},
        {"url": f"http://127.0.0.1:{SECRET}/"},
        {"url": f"{SECRET}://127.0.0.1/"},
    ],
)
async def test_webhook(log, settings):
    module = WebhookModule("w1", settings)
    await module.start()
    await module.on_message(MESSAGE)
    await module.stop()
    assert module.last_error
    clean(log, module.last_error)


async def test_a_request_line_names_only_the_host(log):
    words = {"reason_phrase": SECRET.encode()}
    transport = httpx.MockTransport(lambda _req: httpx.Response(500, text=SECRET, extensions=words))
    async with httpx.AsyncClient(transport=transport) as client:
        await client.post(f"https://user:{SECRET}@hooks.example/{SECRET}?t={SECRET}")
    assert "HTTP Request: POST https://hooks.example 500" in log.text
    clean(log)


@pytest.mark.parametrize("answer", ["refused", "error page"])
async def test_map_upload(log, answer):
    def handle(request):
        if answer == "refused":
            raise httpx.ConnectError(SECRET, request=request)
        return httpx.Response(403, text=f"wrong token {SECRET}")

    url = f"https://user:{SECRET}@map.example/{SECRET}"
    module = MapUploadModule("m1", {"api_url": url, "dry_run": False}, name="Map")
    module._client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    with (
        patch("app.fanout.map_upload.get_private_key", return_value=b"\x01" * 64),
        patch("app.fanout.map_upload.get_public_key", return_value=b"\x02" * 32),
    ):
        await module._upload("ab" * 32, 1, 2, "00", 1.0, 1.0)
    await module._client.aclose()
    assert module.last_error
    clean(log, module.last_error)


async def test_the_manager_keeps_the_text_of_an_unexpected_error_out(log):
    class Broken(WebhookModule):
        async def on_message(self, data):
            raise ValueError(f"bad header {SECRET}")

    manager = FanoutManager()
    module = Broken("x1", {})
    manager._modules["x1"] = (module, {"messages": "all", "raw_packets": "none"})
    with patch.object(manager, "_get_config", create=True):
        await manager.broadcast_message(MESSAGE)
    assert manager.get_statuses()["x1"]["last_error"] == "ValueError"
    assert "test_safe_log.py" in log.text  # where it was is still there
    clean(log)


async def test_the_debug_snapshot(test_db, client):
    """End to end: from a webhook with a token to what people paste into an issue."""
    module = WebhookModule("w2", {"url": f"http://user:{SECRET}@127.0.0.1:9/{SECRET}"})
    await module.start()
    await module.on_message(MESSAGE)
    await module.stop()
    from app.fanout.manager import fanout_manager

    with patch.dict(fanout_manager._modules, {"w2": (module, {})}):
        res = await client.get("/api/debug")
    assert res.status_code == 200 and "Webhook w2" in res.text
    assert SECRET not in res.text


@pytest.fixture
def log_settings():
    """Set the app's log level as the setting does; every logger is put back afterwards."""
    loggers = [logging.getLogger(n) for n in ("", "app", "othex", *logging.root.manager.loggerDict)]
    before = [(logger, logger.level) for logger in loggers]
    config._recent_log_handler._buffer.clear()

    def use(level: str) -> None:
        with patch.object(config, "settings", SimpleNamespace(log_level=level)):
            config.setup_logging()

    yield use
    config.setup_logging()
    for logger, level in before:
        logger.setLevel(level)


def test_at_debug_only_the_app_itself_says_more(log_settings):
    """Libraries log addresses, headers, keys and database values at DEBUG."""
    log_settings("DEBUG")
    assert logging.getLogger("app.fanout.webhook").isEnabledFor(logging.DEBUG)
    for name in (
        "aiosqlite",
        "apprise",
        "boto3",
        "botocore.auth",
        "httpcore.http11",
        "httpx",
        "paho",
        "requests",
        "urllib3.connectionpool",
        "uvicorn.error",
        "websockets.server",
    ):
        assert not logging.getLogger(name).isEnabledFor(logging.DEBUG), name
    log_settings("WARNING")
    for name in ("app.fanout.webhook", "apprise", "httpx", "uvicorn.error", "uvicorn.access"):
        assert not logging.getLogger(name).isEnabledFor(logging.INFO), name


async def test_a_browser_that_connects_leaves_no_sign_in_in_the_log(log_settings):
    """The websocket library logs every header of a handshake at DEBUG."""
    import uvicorn
    from websockets.asyncio.client import connect

    async def app(_scope, receive, send):
        await receive()
        await send({"type": "websocket.accept"})
        await receive()

    log_settings("DEBUG")
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None, lifespan="off")
    )
    serving = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:
                await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        headers = {"Cookie": f"session={SECRET}", "Authorization": f"Bearer {SECRET}"}
        async with connect(f"ws://127.0.0.1:{port}/api/ws", additional_headers=headers):
            pass
    finally:
        server.should_exit = True
        await asyncio.wait_for(serving, 10)
    lines = "\n".join(config.get_recent_log_lines())
    assert "/api/ws" in lines  # that somebody connected is still there
    assert SECRET not in lines


def test_apprise_does_not_repeat_an_address_it_cannot_use(log):
    urls = f"nosuchservice://{SECRET}/\njson://user:{SECRET}@127.0.0.1:9/{SECRET}"
    assert not _send_sync(urls, "hi", preserve_identity=False)
    assert "Apprise address 1 of 2 is not valid" in log.text
    assert "A notification address was not accepted" in log.text
    clean(log)


def test_apprise_names_only_the_status_of_a_refusal(log_settings):
    log_settings("DEBUG")

    class Refuses(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(403, SECRET)
            self.end_headers()
            self.wfile.write(SECRET.encode())

        def log_message(self, *_args):
            pass

    with HTTPServer(("127.0.0.1", 0), Refuses) as server:
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        url = f"json://user:{SECRET}@127.0.0.1:{server.server_port}/{SECRET}"
        assert not _send_sync(url, "hi", preserve_identity=False)
        thread.join(10)
    lines = "\n".join(config.get_recent_log_lines())
    assert "A notification service answered HTTP 403" in lines
    assert SECRET not in lines


def test_no_log_line_quotes_a_message():
    """What a person wrote is nobody else's: no log call gets a message's text."""
    app_dir = Path(config.__file__).parent
    quoted = []
    for file in app_dir.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and getattr(node.func.value, "id", "") in ("logger", "log", "audit")
            ):
                continue
            for arg in [*node.args, *(k.value for k in node.keywords)]:
                names = {n.id for n in ast.walk(arg) if isinstance(n, ast.Name)}
                attrs = {n.attr for n in ast.walk(arg) if isinstance(n, ast.Attribute)}
                # payload["text"], msg.get("text"): not the wording of the line itself
                keys = {str(n.value) for n in ast.walk(arg) if isinstance(n, ast.Constant)}
                if names & WRITTEN or (attrs | keys) & (WRITTEN | {"message"}):
                    quoted.append(f"{file.relative_to(app_dir)}:{node.lineno}")
    assert quoted == []


async def test_a_stored_message_is_logged_without_its_text(test_db, log):
    from app.services.messages import create_message_from_decrypted

    packet_id, _ = await RawPacketRepository.create(b"\x01\x02\x03", 1700000000)
    message_id = await create_message_from_decrypted(
        packet_id=packet_id,
        channel_key="AB" * 16,
        channel_name="#example",
        sender="Rowan",
        message_text="meet me at the dock",
        timestamp=1700000000,
        broadcast_fn=lambda *_a, **_k: None,
    )
    assert message_id is not None
    ours = " ".join(r.getMessage() for r in log.records if r.name.startswith("app"))
    assert "Stored channel message for '#example'" in ours
    assert "dock" not in ours and "AB" * 16 not in ours
