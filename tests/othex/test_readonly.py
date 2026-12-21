"""Read-only radio mode: command guard before the transport + 409 route gate."""

from __future__ import annotations

import asyncio
import importlib
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.othex import hooks, readonly

LINK_DIR = Path(__file__).resolve().parents[2] / "othex" / "radio-link"
if str(LINK_DIR) not in sys.path:
    sys.path.insert(0, str(LINK_DIR))
link = importlib.import_module("othex_radio_link")


@pytest.fixture
def read_only(monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
    readonly.install_command_guard()
    yield


def test_whitelist_is_reads_only():
    for code in (2, 3, 6, 7, 8, 9, 13, 14, 15, 32, 36, 37, 38, 39, 41, 50, 66):
        assert not readonly.command_allowed(bytes([code]))
    for code in (1, 4, 10, 22, 31, 56):
        assert readonly.command_allowed(bytes([code]))


async def test_guard_refuses_transmits_before_transport(read_only):
    """The link itself is opened read-write here, so only the server guard protects."""
    from meshcore import MeshCore

    backend = link.FakeBackend(traffic=False, seed=11)
    lk = link.Link(backend, ["127.0.0.1"], 0, ["127.0.0.1/32"], read_only=False)
    task = asyncio.create_task(backend.run())
    await lk.bind()
    port = lk.servers[0].sockets[0].getsockname()[1]
    mc = None
    try:
        mc = await asyncio.wait_for(MeshCore.create_tcp("127.0.0.1", port), 10)
        res = await mc.commands.send_advert(flood=True)
        assert res.type.name == "ERROR" and res.payload.get("reason") == "read_only"
        res = await mc.commands.set_time(1)
        assert res.payload.get("reason") == "read_only"
        res = await mc.commands.get_contacts(timeout=10)
        assert res.type.name != "ERROR"
        assert backend.radio.transmitted == []
        assert backend.radio.changed == []
        assert lk.stats.blocked == 0  # never reached the link
        assert any(b["code"] == 7 for b in readonly.blocked_log())
    finally:
        if mc is not None:
            await mc.disconnect()
        for srv in lk.servers:
            srv.close()
        await backend.close()
        task.cancel()


async def test_guard_passes_everything_when_off(monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    readonly.install_command_guard()
    assert not readonly.enabled()


@pytest.mark.parametrize(
    "method,path,blocked",
    [
        ("POST", "/api/messages/channel", True),
        ("POST", "/api/messages/direct", True),
        ("POST", "/api/radio/advertise", True),
        ("POST", "/api/radio/reboot", True),
        ("PATCH", "/api/radio/config", True),
        ("PUT", "/api/radio/private-key", True),
        ("POST", "/api/contacts/abcd/trace", True),
        ("POST", "/api/contacts/abcd/repeater/login", True),
        ("POST", "/api/contacts/abcd/room/status", True),
        ("POST", "/api/contacts/abcd/command", True),
        ("DELETE", "/api/contacts/abcd", True),
        ("POST", "/api/contacts/bulk-delete", True),
        ("POST", "/api/contacts/abcd/routing-override", True),
        ("POST", "/api/channels/abcd/flood-scope-override", True),
        ("POST", "/api/channels/abcd/path-hash-mode-override", True),
        ("POST", "/api/contacts", False),
        ("DELETE", "/api/channels/abcd", False),
        ("PATCH", "/api/settings", False),  # field-level, see below
        ("GET", "/api/messages", False),
        ("GET", "/api/radio/config", False),
        ("POST", "/api/channels/abcd/mark-read", False),
        ("POST", "/api/read-state/mark-all-read", False),
    ],
)
def test_transmit_route_table(method, path, blocked):
    assert hooks.is_transmit_route(method, path) is blocked


def test_gate_answers_409_only_when_read_only(monkeypatch):
    app = FastAPI()

    @app.post("/api/radio/advertise")
    async def advertise():
        return {"sent": True}

    hooks.install(app)
    client = TestClient(app)
    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
    r = client.post("/api/radio/advertise")
    assert r.status_code == 409 and "read-only" in r.json()["detail"]
    assert client.get("/api/othex/status").json()["read_only"] is True
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    assert client.post("/api/radio/advertise").json() == {"sent": True}


def test_gate_blocks_radio_changes_before_the_database(monkeypatch):
    """Delete/routing/scope handlers write the DB first; they must never run."""
    app = FastAPI()
    calls: list[str] = []

    @app.delete("/api/contacts/{key}")
    async def delete_contact(key: str):
        calls.append("delete")
        return {"status": "ok"}

    @app.post("/api/contacts/bulk-delete")
    async def bulk_delete():
        calls.append("bulk")
        return {"deleted": 1}

    @app.post("/api/contacts/{key}/routing-override")
    async def routing(key: str):
        calls.append("routing")
        return {"status": "ok"}

    @app.post("/api/channels/{key}/flood-scope-override")
    async def scope(key: str):
        calls.append("scope")
        return {}

    hooks.install(app)
    client = TestClient(app)
    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
    for resp in (
        client.delete("/api/contacts/abcd"),
        client.post("/api/contacts/bulk-delete", json={"public_keys": ["abcd"]}),
        client.post("/api/contacts/abcd/routing-override", json={"route": "-1"}),
        client.post("/api/channels/abcd/flood-scope-override", json={}),
    ):
        assert resp.status_code == 409 and "read-only" in resp.json()["detail"]
    assert calls == []
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    assert client.delete("/api/contacts/abcd").status_code == 200
    assert calls == ["delete"]


@pytest.mark.parametrize(
    "body,blocked",
    [
        ({"flood_scope": "#Denver"}, True),
        ({"flood_scope": ""}, True),
        ({"advert_interval": 0}, True),
        ({"max_radio_contacts": 100}, True),
        ({"blocked_keys": ["aa"], "flood_scope": "#X"}, True),
        ({"blocked_keys": ["aa"]}, False),
        ({"known_regions": ["Denver"], "flood_scope": None}, False),
        ({}, False),
    ],
)
def test_settings_gate_blocks_radio_fields_only(monkeypatch, body, blocked):
    app = FastAPI()
    seen: list[dict] = []

    @app.patch("/api/settings")
    async def update_settings(payload: dict):
        seen.append(payload)
        return payload

    hooks.install(app)
    client = TestClient(app)
    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
    resp = client.patch("/api/settings", json=body)
    if blocked:
        assert resp.status_code == 409 and seen == []
    else:
        # The gate read the body; the handler still gets it intact.
        assert resp.status_code == 200 and seen == [body]
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    assert client.patch("/api/settings", json=body).status_code == 200
