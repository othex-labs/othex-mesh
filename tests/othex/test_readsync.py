"""Othex: marking read is broadcast so every open device clears the badge."""

from __future__ import annotations

import time

import pytest
from fastapi import HTTPException

from app.othex import readsync
from app.repository import ChannelRepository, ContactRepository
from app.routers.channels import mark_channel_read
from app.routers.contacts import mark_contact_read
from app.routers.read_state import mark_all_read

CHAN = "AB" * 16
PEER = "cd" * 32


@pytest.fixture
def events(test_db, monkeypatch):
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(readsync, "_broadcast", lambda e, d: sent.append((e, d)))
    return sent


async def test_channel_read_is_broadcast(events):
    await ChannelRepository.upsert(key=CHAN, name="#ridge")
    await mark_channel_read(CHAN)
    assert len(events) == 1
    name, data = events[0]
    assert name == readsync.READ_EVENT == "othex_read_state"
    assert data["type"] == "channel" and data["key"] == CHAN
    assert isinstance(data["last_read_at"], int) and data["last_read_at"] > 0


async def test_contact_read_is_broadcast(events):
    await ContactRepository.upsert({"public_key": PEER, "name": "Rowan Vale", "type": 1})
    await mark_contact_read(PEER)
    assert events[0][1]["type"] == "contact" and events[0][1]["key"] == PEER


@pytest.fixture
def ticking_clock(monkeypatch):
    # every read of the clock is a second later, as after a slow database wait
    tick = iter(range(1_800_000_000, 1_800_001_000))
    monkeypatch.setattr(time, "time", lambda: float(next(tick)))


async def test_channel_read_broadcasts_the_stored_time(events, ticking_clock):
    await ChannelRepository.upsert(key=CHAN, name="#ridge")
    await mark_channel_read(CHAN)
    stored = await ChannelRepository.get_by_key(CHAN)
    assert stored is not None and stored.last_read_at is not None
    assert events[0][1]["last_read_at"] == stored.last_read_at


async def test_contact_read_broadcasts_the_stored_time(events, ticking_clock):
    await ContactRepository.upsert({"public_key": PEER, "name": "Rowan Vale", "type": 1})
    await mark_contact_read(PEER)
    stored = await ContactRepository.get_by_key(PEER)
    assert stored is not None and stored.last_read_at is not None
    assert events[0][1]["last_read_at"] == stored.last_read_at


async def test_mark_all_read_broadcasts_its_timestamp(events):
    result = await mark_all_read()
    assert events == [
        (readsync.READ_EVENT, {"type": "all", "key": None, "last_read_at": result["timestamp"]})
    ]


async def test_failed_mark_read_broadcasts_nothing(events):
    with pytest.raises(HTTPException):
        await mark_channel_read("00" * 16)
    assert events == []


def test_broadcast_problem_never_fails_the_request(monkeypatch):
    def boom(_e, _d):
        raise RuntimeError("no running event loop")

    monkeypatch.setattr(readsync, "_broadcast", boom)
    readsync.read_state_changed("all", None, 1)  # no exception
