"""Othex node favorites and private notes (app database only, nothing on air)."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from app.othex import hooks, nodemeta

KEY = "ab" * 32
OTHER = "cd" * 32


@pytest.fixture
async def meta_db(test_db, monkeypatch):
    monkeypatch.setattr(nodemeta, "db", test_db)
    nodemeta.reset_cache()
    yield test_db
    nodemeta.reset_cache()


def client() -> httpx.AsyncClient:
    app = FastAPI()
    app.middleware("http")(hooks.othex_radio_gate)
    app.include_router(nodemeta.router, prefix="/api/othex")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_empty_list_creates_table(meta_db):
    async with client() as c:
        r = await c.get("/api/othex/node-meta")
    assert r.status_code == 200 and r.json() == []


async def test_favorite_and_note_round_trip(meta_db):
    async with client() as c:
        r = await c.put(f"/api/othex/node-meta/{KEY.upper()}", json={"favorite": True})
        assert r.status_code == 200
        assert r.json()["favorite"] is True and r.json()["public_key"] == KEY
        r = await c.put(
            f"/api/othex/node-meta/{KEY}", json={"note": "  Roof of the bait shop \x07 "}
        )
        assert r.json() == {
            "public_key": KEY,
            "favorite": True,
            "note": "Roof of the bait shop",
            "updated_at": r.json()["updated_at"],
            "quiet_after": None,
            "quiet_since": None,
        }
        await c.put(f"/api/othex/node-meta/{OTHER}", json={"note": "Line one\r\nLine two"})
        listing = (await c.get("/api/othex/node-meta")).json()
        by_key = {m["public_key"]: m for m in listing}
        assert by_key[KEY]["favorite"] is True
        assert by_key[OTHER]["note"] == "Line one\nLine two"
        assert by_key[OTHER]["favorite"] is False
        one = (await c.get(f"/api/othex/node-meta/{KEY}")).json()
        assert one["note"] == "Roof of the bait shop"


async def test_clearing_both_removes_row(meta_db):
    async with client() as c:
        await c.put(f"/api/othex/node-meta/{KEY}", json={"favorite": True, "note": "x"})
        await c.put(f"/api/othex/node-meta/{KEY}", json={"favorite": False, "note": ""})
        assert (await c.get("/api/othex/node-meta")).json() == []
        unknown = (await c.get(f"/api/othex/node-meta/{OTHER}")).json()
        assert unknown == {
            "public_key": OTHER,
            "favorite": False,
            "note": "",
            "updated_at": None,
            "quiet_after": None,
            "quiet_since": None,
        }


@pytest.mark.parametrize(
    "path,body",
    [
        ("node-meta/nothex", {"favorite": True}),
        ("node-meta/" + "ab" * 31, {"favorite": True}),
        (f"node-meta/{KEY}", {"favorite": "yes"}),
        (f"node-meta/{KEY}", {"favorite": 1}),
        (f"node-meta/{KEY}", {"note": 5}),
        (f"node-meta/{KEY}", {"note": "x" * (nodemeta.NOTE_MAX + 1)}),
        (f"node-meta/{KEY}", {"colour": "teal"}),
        (f"node-meta/{KEY}", {"quiet_after": 60}),
        (f"node-meta/{KEY}", {"quiet_after": 31 * 86400}),
        (f"node-meta/{KEY}", {"quiet_after": "3600"}),
        (f"node-meta/{KEY}", {"quiet_after": True}),
    ],
)
async def test_rejects_bad_input(meta_db, path, body):
    async with client() as c:
        r = await c.put(f"/api/othex/{path}", json=body)
        assert r.status_code == 422
        assert (await c.get("/api/othex/node-meta")).json() == []


async def test_survives_dropped_table(meta_db):
    async with client() as c:
        await c.put(f"/api/othex/node-meta/{KEY}", json={"favorite": True})
        async with meta_db.tx() as conn:
            await conn.execute("DROP TABLE othex_node_meta")
        r = await c.put(f"/api/othex/node-meta/{KEY}", json={"note": "back"})
        assert r.status_code == 200 and r.json()["favorite"] is False


async def test_allowed_in_read_only_mode(meta_db, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
    async with client() as c:
        r = await c.put(f"/api/othex/node-meta/{KEY}", json={"favorite": True})
    assert r.status_code == 200


async def test_quiet_after_keeps_the_row_and_zero_is_automatic(meta_db):
    async with client() as c:
        r = await c.put(f"/api/othex/node-meta/{KEY}", json={"quiet_after": 7200})
        assert r.status_code == 200 and r.json()["quiet_after"] == 7200
        assert r.json()["favorite"] is False
        r = await c.put(f"/api/othex/node-meta/{KEY}", json={"favorite": True})
        assert r.json()["quiet_after"] == 7200
        assert await nodemeta.set_quiet_since(KEY, 1000) is True
        assert await nodemeta.set_quiet_since(KEY, 1000) is False  # no change
        assert (await nodemeta.get_meta(KEY))["quiet_since"] == 1000
        r = await c.put(f"/api/othex/node-meta/{KEY}", json={"favorite": False})
        assert r.json()["quiet_since"] is None  # not watched, not quiet
        assert await nodemeta.set_quiet_since(KEY, 2000) is False
        await c.put(f"/api/othex/node-meta/{KEY}", json={"quiet_after": 0})
        assert (await c.get("/api/othex/node-meta")).json() == []


async def test_old_table_gains_the_quiet_columns(test_db, monkeypatch):
    monkeypatch.setattr(nodemeta, "db", test_db)
    nodemeta.reset_cache()
    async with test_db.tx() as conn:
        await conn.execute(
            "CREATE TABLE othex_node_meta (public_key TEXT PRIMARY KEY, favorite INTEGER NOT NULL"
            " DEFAULT 0, note TEXT NOT NULL DEFAULT '', updated_at INTEGER NOT NULL)"
        )
        await conn.execute("INSERT INTO othex_node_meta VALUES (?, 1, 'kept', 5)", (KEY,))
    meta = await nodemeta.get_meta(KEY)
    assert meta["note"] == "kept" and meta["quiet_after"] is None
    nodemeta.reset_cache()
