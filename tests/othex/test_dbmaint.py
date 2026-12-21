"""Othex: Settings > Database preview and one cleanup at a time (nothing on air)."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest
from fastapi import FastAPI

from app.othex import dbmaint
from app.repository import MessageRepository, RawPacketRepository
from app.routers import packets


@pytest.fixture
async def mdb(test_db, monkeypatch):
    monkeypatch.setattr(dbmaint, "db", test_db)
    yield test_db


def client() -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(dbmaint.router, prefix="/api/othex")
    app.include_router(packets.router, prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def _insert(count: int, *, decrypted: bool, age_days: int) -> list[int]:
    base = int(time.time()) - age_days * 86400
    ids = []
    for i in range(count):
        pid, _ = await RawPacketRepository.create(f"p{i}-{age_days}-{decrypted}".encode(), base + i)
        if decrypted:
            mid = await MessageRepository.create(
                msg_type="CHAN",
                text=f"m{i}",
                conversation_key="DEADBEEF" * 4,
                sender_timestamp=base + i,
                received_at=base + i,
            )
            if mid is not None:
                await RawPacketRepository.mark_decrypted(pid, mid)
        ids.append(pid)
    return ids


async def test_preview_counts_and_dates(mdb):
    await _insert(3, decrypted=False, age_days=30)
    await _insert(2, decrypted=False, age_days=0)
    await _insert(4, decrypted=True, age_days=5)
    async with client() as c:
        r = await c.get("/api/othex/maintenance/preview", params={"days": 7})
    assert r.status_code == 200
    body = r.json()
    assert body["days"] == 7
    assert body["undecrypted"]["count"] == 3
    assert body["undecrypted"]["oldest"] <= body["undecrypted"]["newest"] < body["cutoff"]
    assert body["linked"]["count"] == 4
    # the preview deletes nothing
    assert await RawPacketRepository.get_undecrypted_count() == 5


async def test_preview_empty_has_no_dates(mdb):
    async with client() as c:
        body = (await c.get("/api/othex/maintenance/preview")).json()
    assert body["days"] == 14
    assert body["undecrypted"] == {"count": 0, "oldest": None, "newest": None}
    assert body["linked"] == {"count": 0, "oldest": None, "newest": None}


async def test_preview_rejects_bad_days(mdb):
    async with client() as c:
        assert (
            await c.get("/api/othex/maintenance/preview", params={"days": 0})
        ).status_code == 422
        assert (
            await c.get("/api/othex/maintenance/preview", params={"days": "x"})
        ).status_code == 422


async def test_second_cleanup_waits_its_turn(mdb):
    await packets._maintenance_lock.acquire()
    try:
        async with client() as c:
            r = await c.post("/api/packets/maintenance", json={"purge_linked_raw_packets": True})
        assert r.status_code == 409
        assert "already running" in r.json()["detail"]
    finally:
        packets._maintenance_lock.release()
    assert not packets._maintenance_lock.locked()


async def test_cleanup_still_runs_and_releases_the_lock(mdb):
    await _insert(2, decrypted=True, age_days=0)
    async with client() as c:
        r = await c.post("/api/packets/maintenance", json={"purge_linked_raw_packets": True})
    assert r.status_code == 200 and r.json()["packets_deleted"] == 2
    assert not packets._maintenance_lock.locked()
    await asyncio.sleep(0)
