"""Pytest configuration and shared fixtures."""

import os
import shutil
import tempfile
from pathlib import Path

import httpx
import pytest

from app.database import Database

# Use an isolated file-backed SQLite DB for tests that import app.main/TestClient.
# This must be set before app.config/app.database are imported, otherwise the global
# Database instance will bind to the default runtime DB (data/meshcore.db).
_TEST_DB_DIR = Path(tempfile.mkdtemp(prefix="meshcore-pytest-"))
_TEST_DB_PATH = _TEST_DB_DIR / "meshcore.db"
os.environ.setdefault("MESHCORE_DATABASE_PATH", str(_TEST_DB_PATH))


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

    try:
        yield db
    finally:
        for mod, original in originals:
            mod.db = original
        packets_module.db = original_packets_db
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
