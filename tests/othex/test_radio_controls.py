"""Radio controls: read-only facts, slot map layout, backup, key reveal, timed pause,
and auto pick by channel placement.

Every radio here is the in-process fake radio behind the real radio link on
127.0.0.1. Nothing reaches a real radio and nothing is sent on air.
"""

from __future__ import annotations

import asyncio
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from app.config import settings
from app.othex import chanradio, hooks, radioinfo, radios_api, readonly
from app.othex import router as othex_router
from app.repository import ChannelRepository, ContactRepository
from tests.othex.test_chanradio import NEW, NEW_KEY, TEST_KEY, main, protected  # noqa: F401, F811
from tests.othex.test_radios import FakeLink, add_ready, fake, profile  # noqa: F401


def client() -> httpx.AsyncClient:
    app = FastAPI()
    app.middleware("http")(hooks.othex_radio_gate)
    app.include_router(othex_router.router, prefix="/api")
    app.include_router(radios_api.router, prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


@pytest.fixture
def main_rt(main, monkeypatch):  # noqa: F811
    """The fake main radio as the runtime radioinfo reads."""
    monkeypatch.setattr(radioinfo, "radio_runtime", main.rt)
    radioinfo._reads.update(at=0.0, data=None, device=None)
    yield main
    radioinfo._reads.update(at=0.0, data=None, device=None)


def dev(main) -> str:  # noqa: F811
    return main.mc.self_info["public_key"]


def radio_writes(radio) -> list[str]:
    return [str(c["cmd"]) for c in radio.changed]


# ----------------------------------------------------------------- scheduler


def test_scheduler_caps_follow_the_mode(monkeypatch):
    monkeypatch.setattr(settings, "skip_post_connect_sync", False, raising=False)
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    monkeypatch.setattr(settings, "othex_protect_radio", True, raising=False)
    caps = radioinfo.scheduler_caps()
    assert caps["mode"] == "listen"
    assert caps["message_polling"] is True
    assert not caps["periodic_advert"] and not caps["periodic_sync"]
    assert not caps["telemetry_collect"]
    assert set(caps["running"]) == {
        "periodic_advert",
        "periodic_sync",
        "telemetry_collect",
        "message_polling",
    }

    monkeypatch.setattr(settings, "othex_protect_radio", False, raising=False)
    caps = radioinfo.scheduler_caps()
    assert caps["mode"] == "full" and caps["periodic_advert"] and caps["telemetry_collect"]

    monkeypatch.setattr(settings, "skip_post_connect_sync", True, raising=False)
    caps = radioinfo.scheduler_caps()
    assert caps["mode"] == "off" and not caps["message_polling"] and not caps["periodic_advert"]


async def test_status_carries_the_scheduler(protected):  # noqa: F811
    async with client() as c:
        body = (await c.get("/api/othex/status")).json()
    assert body["protect_radio"] is True
    assert body["scheduler"]["mode"] == "listen"
    assert body["scheduler"]["periodic_advert"] is False


# ----------------------------------------------------------------- summary


async def test_summary_reads_battery_and_clock_without_setting_it(main_rt, test_db):
    main_rt.radio.clock_offset = -3 * 3600  # the radio runs three hours slow
    await ContactRepository.upsert(
        {"public_key": "ab" * 32, "name": "Gull Point", "type": 1, "on_radio": True}
    )
    async with client() as c:
        r = await c.get("/api/othex/radio/summary")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["connected"] is True
    assert body["battery_mv"] == 4012
    drift = body["clock"]["drift_secs"]
    assert -3 * 3600 - 5 <= drift <= -3 * 3600 + 5
    assert body["slots"] == {"used": 4, "total": 40}
    assert body["contacts"]["used"] == 1
    assert body["scheduler"]["mode"] == "listen"
    assert body["connection"]["paused"] is False
    # read only: the clock is compared, never set; nothing sent on air
    assert "6" not in radio_writes(main_rt.radio)
    assert main_rt.radio.transmitted == []
    assert main_rt.radio.clock_offset == -3 * 3600
    assert "telemetry" not in body  # same command code as an over-the-air request: never asked


async def test_summary_reads_are_cached(main_rt):
    calls = 0
    original = radioinfo._read_radio

    async def counting():
        nonlocal calls
        calls += 1
        return await original()

    radioinfo._read_radio = counting  # type: ignore[assignment]
    try:
        async with client() as c:
            await c.get("/api/othex/radio/summary")
            await c.get("/api/othex/radio/summary")
            assert calls == 1
            await c.get("/api/othex/radio/summary?refresh=true")
            assert calls == 2
    finally:
        radioinfo._read_radio = original  # type: ignore[assignment]


async def test_summary_cache_is_dropped_when_another_radio_connects(main_rt, monkeypatch):
    async with client() as c:
        first = (await c.get("/api/othex/radio/summary")).json()
        assert first["battery_mv"] == 4012
        # radio B now on the same connection, inside A's cache minute, not answering yet
        monkeypatch.setitem(main_rt.mc.self_info, "public_key", "ef" * 32)
        monkeypatch.setattr(radioinfo, "_read_radio", AsyncMock(side_effect=TimeoutError()))
        body = (await c.get("/api/othex/radio/summary")).json()
    assert body.get("battery_mv") is None  # A's battery is never shown for B
    assert radioinfo._reads["data"] is None and radioinfo._reads["device"] == "ef" * 32


# ----------------------------------------------------------------- slot map


async def test_radio_slots_lists_count_empty_and_unknown(main):  # noqa: F811
    async with client() as c:
        body = (await c.get("/api/othex/channels/radio-slots")).json()
    assert body["slot_count"] == 40 and body["complete"] is True
    assert body["slots"][TEST_KEY] == 1
    assert 4 in body["empty"] and 1 not in body["empty"]
    assert body["unknown"] == []

    main.rt.othex_queue_halted = "Channel slot(s) 7 could not be read"
    try:
        async with client() as c:
            body = (await c.get("/api/othex/channels/radio-slots")).json()
        assert body["complete"] is False and body["empty"] == []
        assert 4 in body["unknown"] and 1 not in body["unknown"]
    finally:
        main.rt.othex_queue_halted = None


# ----------------------------------------------------------------- backup + key


async def test_backup_has_contacts_slots_and_device_but_never_the_key(main_rt, caplog):
    """The plain backup carries no channel keys; the confirmed export does, unlogged."""
    from app import keystore

    caplog.set_level(logging.DEBUG)
    prv = main_rt.radio.prv
    keystore.set_private_key(prv)
    await ContactRepository.upsert({"public_key": "cd" * 32, "name": "Harbor Relay", "type": 2})
    try:
        async with client() as c:
            r = await c.get("/api/othex/radio/backup")
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "no-store"
        body = r.json()
        assert body["format"] == "othex-radio-backup"
        assert body["device"]["public_key"] == main_rt.mc.self_info["public_key"]
        slot1 = next(s for s in body["channel_slots"] if s["slot"] == 1)
        assert slot1 == {"slot": 1, "name": "#test"}
        assert body["channel_keys"] is False
        assert TEST_KEY not in r.text and TEST_KEY.lower() not in r.text
        relay = next(c for c in body["contacts"] if c["name"] == "Harbor Relay")
        assert (
            relay["share"]
            == f"meshcore://contact/add?name=Harbor%20Relay&public_key={'cd' * 32}&type=2"
        )
        assert body["share"].startswith("meshcore://contact/add?")
        for form in (prv.hex(), prv.hex().upper(), prv[:32].hex()):
            assert form not in r.text
            assert form not in caplog.text

        async with client() as c:
            assert (await c.get("/api/othex/radio/backup/export")).status_code == 405
            r = await c.post("/api/othex/radio/backup/export", json={})
            assert r.status_code == 400 and TEST_KEY not in r.text
            other = {"confirm": True, "device": "ef" * 32}
            r = await c.post("/api/othex/radio/backup/export", json=other)
            assert r.status_code == 409 and TEST_KEY not in r.text
            r = await c.post("/api/othex/radio/backup/export", json={"confirm": True})
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        full = r.json()
        assert full["channel_keys"] is True
        slot1 = next(s for s in full["channel_slots"] if s["slot"] == 1)
        assert slot1["key"] == TEST_KEY
        assert slot1["share"].startswith("meshcore://channel/add?name=%23test&secret=")
        app_logs = "\n".join(
            rec.getMessage() for rec in caplog.records if rec.name.startswith(("app", "uvicorn"))
        )
        assert TEST_KEY not in app_logs and TEST_KEY.lower() not in app_logs
        for form in (prv.hex(), prv.hex().upper(), prv[:32].hex()):
            assert form not in r.text
    finally:
        keystore.clear_keys()
    assert radio_writes(main_rt.radio) == []


async def test_private_key_reveal_needs_the_switch_and_a_confirm(main_rt, monkeypatch, caplog):
    from app import keystore

    caplog.set_level(logging.DEBUG)
    prv = main_rt.radio.prv
    keystore.set_private_key(prv)
    try:
        async with client() as c:
            monkeypatch.setattr(settings, "enable_local_private_key_export", False)
            ok_body = {"confirm": True, "device": dev(main_rt)}
            r = await c.post("/api/othex/radio/private-key/reveal", json=ok_body)
            assert r.status_code == 403
            monkeypatch.setattr(settings, "enable_local_private_key_export", True)
            r = await c.post("/api/othex/radio/private-key/reveal", json={})
            assert r.status_code == 400
            r = await c.post("/api/othex/radio/private-key/reveal", json={"confirm": True})
            assert r.status_code == 400  # which radio, too
            assert (await c.get("/api/othex/radio/private-key/reveal")).status_code == 405
            r = await c.post("/api/othex/radio/private-key/reveal", json=ok_body)
            assert r.status_code == 200
            assert r.headers["cache-control"] == "no-store"
            assert r.json() == {"private_key": prv.hex(), "reveal_secs": 30}
        assert any("revealed" in rec.getMessage() for rec in caplog.records)
        for form in (prv.hex(), prv.hex().upper(), prv[:32].hex()):
            assert form not in caplog.text
    finally:
        keystore.clear_keys()


async def test_private_key_reveal_is_bound_to_the_confirmed_radio(main_rt, monkeypatch, caplog):
    from app import keystore

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(settings, "enable_local_private_key_export", True)
    prv = main_rt.radio.prv
    keystore.set_private_key(prv)
    a = dev(main_rt)
    try:
        async with client() as c:
            # confirmed for radio A, radio B is connected now
            monkeypatch.setitem(main_rt.mc.self_info, "public_key", "ef" * 32)
            r = await c.post(
                "/api/othex/radio/private-key/reveal", json={"confirm": True, "device": a}
            )
            assert r.status_code == 409 and "different radio" in r.json()["detail"]
            # B confirmed, but the key in memory is still A's (read before the swap)
            r = await c.post(
                "/api/othex/radio/private-key/reveal",
                json={"confirm": True, "device": "ef" * 32},
            )
            assert r.status_code == 409
            # back on A but the link is down: no identity to bind to
            monkeypatch.setitem(main_rt.mc.self_info, "public_key", a)
            monkeypatch.setattr(main_rt.rt, "is_connected", False)
            r = await c.post(
                "/api/othex/radio/private-key/reveal", json={"confirm": True, "device": a}
            )
            assert r.status_code == 409
        for form in (prv.hex(), prv.hex().upper(), prv[:32].hex()):
            assert form not in caplog.text
        assert not any("revealed" in rec.getMessage() for rec in caplog.records)
    finally:
        keystore.clear_keys()


NEW_PRV = "11" * 32 + "22" * 32


async def test_key_replacement_refuses_another_radio_and_imports_nothing(
    main_rt, caplog, monkeypatch
):
    caplog.set_level(logging.DEBUG)
    a = dev(main_rt)
    async with client() as c:
        monkeypatch.setitem(main_rt.mc.self_info, "public_key", "ef" * 32)
        r = await c.post(
            "/api/othex/radio/private-key/replace",
            json={"confirm": True, "device": a, "private_key": NEW_PRV},
        )
        assert r.status_code == 409 and NEW_PRV not in r.text
        monkeypatch.setitem(main_rt.mc.self_info, "public_key", a)
        r = await c.post(
            "/api/othex/radio/private-key/replace",
            json={"device": a, "private_key": NEW_PRV},
        )
        assert r.status_code == 400  # no confirm
        r = await c.post(
            "/api/othex/radio/private-key/replace",
            json={"confirm": True, "device": a, "private_key": NEW_PRV[:-2] + "zz"},
        )
        assert r.status_code == 400 and NEW_PRV[:-2] not in r.text  # never echoed
        r = await c.post(
            "/api/othex/radio/private-key/replace",
            json={"confirm": True, "device": a, "private_key": NEW_PRV[:20]},
        )
        assert r.status_code == 400 and NEW_PRV[:20] not in r.text
    assert radio_writes(main_rt.radio) == []
    assert "othex_import_private_key" not in main_rt.rt.ops
    assert NEW_PRV not in caplog.text


async def test_key_replacement_changes_the_confirmed_radio_then_reboots(
    main_rt, caplog, monkeypatch
):
    from app import keystore

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(keystore, "export_and_store_private_key", AsyncMock(return_value=True))
    try:
        async with client() as c:
            r = await c.post(
                "/api/othex/radio/private-key/replace",
                json={"confirm": True, "device": dev(main_rt), "private_key": NEW_PRV},
            )
        assert r.status_code == 200, r.text
        assert NEW_PRV not in r.text and NEW_PRV not in caplog.text
        assert radio_writes(main_rt.radio) == ["IMPORT_PRIVATE_KEY", "REBOOT"]
        assert main_rt.radio.transmitted == []
    finally:
        keystore.clear_keys()


@pytest.mark.parametrize("ready", [0, 1])
@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("private-key/replace", {"private_key": NEW_PRV}),
        ("advertise", {"location": "off"}),
    ],
)
async def test_nothing_reaches_a_main_radio_that_is_still_starting(
    main_rt, monkeypatch, path, body, ready
):
    """Neither before its start-up is through, nor when it connected anew during the wait."""
    answers = [True] * ready

    def require_connected():
        if not answers:
            raise HTTPException(status_code=423, detail="Radio is initializing")
        answers.pop()

    monkeypatch.setattr(main_rt.rt, "require_connected", require_connected)
    async with client() as c:
        r = await c.post(
            f"/api/othex/radio/{path}", json={"confirm": True, "device": dev(main_rt), **body}
        )
    assert r.status_code == 423, r.text
    assert radio_writes(main_rt.radio) == [] and main_rt.radio.transmitted == []


@pytest.mark.parametrize("key", ["00" * 64, "zz" * 64, "ab" * 63])
async def test_an_unusable_key_is_refused_before_anything_changes(main_rt, key):
    from app import keystore

    keystore.set_private_key(bytes.fromhex(NEW_PRV))
    held = keystore.get_public_key()
    try:
        async with client() as c:
            r = await c.post(
                "/api/othex/radio/private-key/replace",
                json={"confirm": True, "device": dev(main_rt), "private_key": key},
            )
        assert r.status_code == 400, r.text
        assert radio_writes(main_rt.radio) == [] and keystore.get_public_key() == held
        assert dev(main_rt)  # who it is was not forgotten either
    finally:
        keystore.clear_keys()


async def test_key_replacement_and_advert_refused_in_listen_only(main_rt, monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
    a = dev(main_rt)
    async with client() as c:
        r = await c.post(
            "/api/othex/radio/private-key/replace",
            json={"confirm": True, "device": a, "private_key": NEW_PRV},
        )
        assert r.status_code == 409
        r = await c.post(
            "/api/othex/radio/advertise",
            json={"confirm": True, "device": a, "location": "off"},
        )
        assert r.status_code == 409
    with pytest.raises(HTTPException) as err:
        await radioinfo.advertise(radioinfo.AdvertRequest(confirm=True, device=a, location="off"))
    assert err.value.status_code == 409
    assert radio_writes(main_rt.radio) == [] and main_rt.radio.transmitted == []


async def test_pause_resume_reveal_and_export_stay_open_in_listen_only(monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
    for path in (
        "/api/othex/radio/pause",
        "/api/othex/radio/resume",
        "/api/othex/radio/private-key/reveal",
        "/api/othex/radio/backup/export",
    ):
        assert not hooks.is_transmit_route("POST", path), path
    for path in ("/api/othex/radio/advertise", "/api/othex/radio/private-key/replace"):
        assert hooks.is_transmit_route("POST", path), path
    async with client() as c:
        r = await c.post("/api/othex/radio/private-key/reveal", json={})
        assert r.status_code == 400  # reached the handler, not the listen-only gate


# ----------------------------------------------------------------- advert


async def test_advert_with_a_changed_location_setting_sends_nothing(main_rt, monkeypatch):
    a = dev(main_rt)
    radio = main_rt.radio
    async with client() as c:
        # confirmed "no location"; it is on by now, and the app's own copy missed that
        radio.other["adv_loc"] = 1
        assert main_rt.mc.self_info["adv_loc_policy"] == 0
        r = await c.post(
            "/api/othex/radio/advertise",
            json={"confirm": True, "device": a, "location": "off", "mode": "flood"},
        )
        assert r.status_code == 409 and "Nothing was sent" in r.json()["detail"]
        # confirmed location 27.9, -82.5; the radio now holds another place
        radio.self_node.lat, radio.self_node.lon = 28.0, -82.5
        r = await c.post(
            "/api/othex/radio/advertise",
            json={
                "confirm": True,
                "device": a,
                "location": "current",
                "lat": 27.9,
                "lon": -82.5,
            },
        )
        assert r.status_code == 409
        # confirmed for radio A, B connected
        monkeypatch.setitem(main_rt.mc.self_info, "public_key", "ef" * 32)
        r = await c.post(
            "/api/othex/radio/advertise",
            json={"confirm": True, "device": a, "location": "current", "lat": 28.0, "lon": -82.5},
        )
        assert r.status_code == 409
        r = await c.post(
            "/api/othex/radio/advertise", json={"device": "ef" * 32, "location": "off"}
        )
        assert r.status_code == 400  # no confirm
    assert main_rt.radio.transmitted == []


async def test_advert_needs_the_radios_own_answer(main_rt):
    from tests.othex.test_radios import _fake_dispatch_failing

    _fake_dispatch_failing(main_rt.radio, 1)  # the radio does not tell its settings
    async with client() as c:
        r = await c.post(
            "/api/othex/radio/advertise",
            json={"confirm": True, "device": dev(main_rt), "location": "off", "mode": "flood"},
        )
    assert r.status_code == 502 and "nothing was sent" in r.json()["detail"]
    assert main_rt.radio.transmitted == []


async def test_advert_matching_the_confirm_is_sent(main_rt, monkeypatch):
    from app import radio_sync

    sent = AsyncMock(return_value=True)
    monkeypatch.setattr(radio_sync, "send_advertisement", sent)
    radio = main_rt.radio
    radio.other["adv_loc"] = 1
    radio.self_node.lat, radio.self_node.lon = 27.9, -82.5
    async with client() as c:
        r = await c.post(
            "/api/othex/radio/advertise",
            json={
                "confirm": True,
                "device": dev(main_rt).upper(),
                "location": "current",
                "lat": 27.9,
                "lon": -82.5,
                "mode": "zero_hop",
            },
        )
    assert r.status_code == 200, r.text
    sent.assert_awaited_once()
    assert sent.await_args.kwargs == {"force": True, "mode": "zero_hop"}
    assert "othex_manual_advertisement" in main_rt.rt.ops


# ----------------------------------------------------------------- connection


async def test_timed_pause_resumes_on_its_own(monkeypatch):
    from app.routers import radio as radio_router

    state = SimpleNamespace(desired=True)

    async def disconnect():
        state.desired = False
        return {"status": "ok"}

    async def reconnect():
        state.desired = True
        return {"status": "ok"}

    class Rt:
        is_connected = False

        @property
        def connection_desired(self) -> bool:
            return state.desired

    monkeypatch.setattr(radioinfo, "radio_runtime", Rt())
    monkeypatch.setattr(radio_router, "disconnect_radio", AsyncMock(side_effect=disconnect))
    monkeypatch.setattr(radio_router, "reconnect_radio", AsyncMock(side_effect=reconnect))

    async with client() as c:
        r = await c.post("/api/othex/radio/pause", json={"minutes": 30})
        assert r.status_code == 200
        body = r.json()
        assert body["paused"] is True
        assert abs(body["pause_until"] - (time.time() + 1800)) < 5
        assert radioinfo._pause_task is not None
        assert (await c.post("/api/othex/radio/pause", json={"minutes": 0})).status_code == 400
        # resume by hand cancels the timer
        body = (await c.post("/api/othex/radio/resume")).json()
        assert body["paused"] is False and body["pause_until"] is None
        assert radioinfo._pause_task is None

    # the timer itself: reconnects only if still paused
    state.desired = False
    await radioinfo._resume_later(0, radioinfo._conn["gen"])
    assert state.desired is True
    assert radio_router.reconnect_radio.await_count == 2


async def test_an_obsolete_timed_pause_never_reconnects(monkeypatch):
    """Pause 30 min, resume in Settings, disconnect in Settings: the old timer stays quiet."""
    from app.routers import radio as radio_router

    class Mgr:
        connection_desired = True

        async def reconnect(self, **_kw):
            return True

        async def pause_connection(self):
            self.connection_desired = False

        def resume_connection(self):
            self.connection_desired = True

    mgr = Mgr()

    class Rt:
        manager = mgr
        is_connected = False

        @property
        def connection_desired(self) -> bool:
            return mgr.connection_desired

    monkeypatch.setattr(radioinfo, "radio_runtime", Rt())
    monkeypatch.setattr(radioinfo, "_conn", {**dict.fromkeys(radioinfo._conn), "gen": 0})
    monkeypatch.setattr(radioinfo, "_pause_task", None)
    radioinfo.install_connection_tracker()

    async def disconnect():
        await mgr.pause_connection()
        return {"status": "ok"}

    reconnect = AsyncMock(side_effect=lambda: mgr.resume_connection())
    monkeypatch.setattr(radio_router, "disconnect_radio", AsyncMock(side_effect=disconnect))
    monkeypatch.setattr(radio_router, "reconnect_radio", reconnect)

    await radioinfo.pause_radio(radioinfo.PauseRequest(minutes=30))
    timer_gen = radioinfo._conn["gen"]
    task = radioinfo._pause_task
    assert task is not None
    task.cancel()  # stand in for the 30 minutes with a direct call below
    mgr.resume_connection()  # Settings: reconnect
    await mgr.pause_connection()  # Settings: disconnect, meant to stay down
    assert radioinfo._conn["gen"] > timer_gen
    await radioinfo._resume_later(0, timer_gen)
    reconnect.assert_not_awaited()
    assert mgr.connection_desired is False


async def test_connection_tracker_says_what_failed_in_plain_words(monkeypatch):
    class Mgr:
        connection_desired = True

        def __init__(self):
            self.sent: list[str] = []

        async def reconnect(self, **_kw):
            self._broadcast_reconnect_error_if_needed("[Errno 111] Connection refused")
            return False

        def _broadcast_reconnect_error_if_needed(self, details):
            self.sent.append(details)

    mgr = Mgr()
    rt = SimpleNamespace(manager=mgr, is_connected=False, connection_desired=True)
    monkeypatch.setattr(radioinfo, "radio_runtime", rt)
    monkeypatch.setattr(radioinfo, "_conn", {**dict.fromkeys(radioinfo._conn), "gen": 0})
    radioinfo.install_connection_tracker()
    assert await mgr.reconnect() is False
    assert mgr.sent == ["[Errno 111] Connection refused"]  # the toast still goes out
    state = radioinfo.connection_state()
    assert state["last_error"] == "The radio bridge refused the connection. Is it running?"
    assert state["last_attempt_at"] is not None
    assert state["next_attempt_at"] >= state["last_attempt_at"]


# ----------------------------------------------------------------- auto pick


async def test_auto_pick_prefers_the_radio_holding_the_channel(profile, test_db):  # noqa: F811
    side = fake.hashtag_key("#side")
    side_key = side.hex().upper()
    a_link = await profile.new_link(7, read_only=False)
    b_link = await profile.new_link(8, read_only=False)
    b_link.radio.channels[5] = fake.Channel("#side", side)
    a_link.radio.channels[6] = fake.Channel("#othex-new", bytes.fromhex(NEW_KEY))
    a = await add_ready(profile, "Truck", a_link)
    b = await add_ready(profile, "Base", b_link)

    assert profile.pick_for_channel(channel_key=side_key) == b
    assert profile.pick_for_channel(channel_key=NEW_KEY) == a
    assert profile.pick_for_channel(b, NEW_KEY) == b  # a manual choice still wins

    async with client() as c:
        body = (await c.get(f"/api/othex/radios/pick?channel={side_key}")).json()
        assert body == {
            "radio_id": b,
            "label": "Base",
            "in_slot": True,
            "slot": 5,
            "holders": [{"radio_id": b, "label": "Base", "slot": 5}],
        }
        both = (await c.get(f"/api/othex/radios/pick?channel={TEST_KEY}")).json()
        assert both["in_slot"] is True and both["slot"] == 1
        assert {h["radio_id"] for h in both["holders"]} == {a, b}
        none = (await c.get("/api/othex/radios/pick?channel=" + "00" * 16)).json()
        assert none["in_slot"] is False and none["slot"] is None and none["holders"] == []
        assert none["radio_id"] in (a, b) and "detail" in none

    # the send itself follows the pick
    await ChannelRepository.upsert(key=side_key, name="#side", is_hashtag=True, on_radio=False)
    msg = await radios_api.send_channel(
        radios_api.RadioSendChannel(channel_key=side_key, text="via the base")
    )
    assert msg.outgoing
    assert b_link.radio.transmitted and a_link.radio.transmitted == []


async def test_radio_cards_show_start_up_and_device_facts(profile):  # noqa: F811
    a_link = await profile.new_link(9, read_only=False)
    a = await add_ready(profile, "Truck", a_link)
    rows = {r["id"]: r for r in await profile.list_status()}
    card = rows[a]
    assert card["ready"] is True and card["sync"] is None
    assert card["battery_mv"] == 4012
    assert card["firmware"] == "v1.19.0-fake" and card["model"] == "Fake Heltec V4"
    assert card["slots_used"] == 4 and card["slots_total"] == 40
    assert card["contacts_used"] is not None and card["contacts_max"] == 350

    link_obj = profile.links[a]
    link_obj.ready = False
    link_obj.sync_stage, link_obj.sync_done, link_obj.sync_total = "slots", 12, 40
    card = await profile.status_of(a)
    assert card["sync"] == {"stage": "slots", "done": 12, "total": 40}
    assert card["slots_used"] is None
    link_obj.ready = True
    link_obj.sync_stage = None


async def test_radio_card_last_packet_is_a_packet_and_facts_reset_on_reconnect(profile):  # noqa: F811
    a_link = await profile.new_link(9, read_only=False)
    a = await add_ready(profile, "Truck", a_link)
    link_obj = profile.links[a]
    # the fake radio's queued messages count as heard; start from nothing heard
    link_obj.last_packet = None
    card = await profile.status_of(a)
    # connected, but nothing heard: no "last packet" from the connect time
    assert card["online"] is True and card["last_packet"] is None
    assert card["last_seen"] is not None  # still known as last heard for the offline line
    await profile.note_seen(a)
    card = await profile.status_of(a)
    assert isinstance(card["last_packet"], int) and card["last_packet"] > 0

    # a reconnect (maybe another radio) keeps none of the old radio's facts
    link_obj._reset_device()
    assert link_obj.device == {} and link_obj.battery_mv is None
    assert link_obj.contacts_used is None and link_obj.last_packet is None
    card = await profile.status_of(a)
    assert card["model"] is None and card["firmware"] is None and card["battery_mv"] is None
    assert card["contacts_max"] is None and card["last_packet"] is None


def test_plain_error_keeps_unknown_text():
    assert radioinfo.plain_error(None) is None
    assert radioinfo.plain_error("timed out after 10 s") == "The radio did not answer in time."
    assert radioinfo.plain_error("odd failure") == "odd failure"


@pytest.mark.parametrize(
    "exc,shown",
    [
        (
            RuntimeError(
                "No MeshCore radio found. Please specify MESHCORE_SERIAL_PORT."
                " Not tried, in My radios: /dev/ttyX1, /dev/busy."
            ),
            "No radio was found on the serial port. Is it plugged in?"
            " Not tried, in My radios: /dev/ttyX1, /dev/busy.",
        ),
        (
            RuntimeError(
                "The serial ports in My radios could not be read, so none is tried for the main radio"
            ),
            "The serial ports in My radios could not be read, so none is tried for the main radio.",
        ),
        (
            RuntimeError("No MeshCore radio found. Please specify MESHCORE_SERIAL_PORT."),
            "No radio was found on the serial port. Is it plugged in?",
        ),
        ("silent", "The radio did not answer."),
    ],
)
async def test_the_connection_section_says_which_ports_were_not_tried(exc, shown, monkeypatch):
    """From the failed search to what Settings shows."""
    from app import radio

    manager = radio.RadioManager()
    fails = AsyncMock(side_effect=radio.RadioSilentError() if exc == "silent" else exc)
    monkeypatch.setattr(manager, "connect", fails)
    monkeypatch.setattr(radioinfo, "radio_runtime", SimpleNamespace(manager=manager))
    monkeypatch.setattr(radioinfo, "_conn", dict(radioinfo._conn, last_error=None))
    radioinfo.install_connection_tracker()
    assert not await manager.reconnect()
    assert radioinfo._conn["last_error"] == shown


async def test_reveal_failure_when_key_not_read(main_rt, monkeypatch):
    from app import keystore

    keystore.clear_keys()
    monkeypatch.setattr(settings, "enable_local_private_key_export", True)
    with pytest.raises(HTTPException) as exc:
        await radioinfo.reveal_private_key(
            radioinfo.RevealRequest(confirm=True, device=dev(main_rt)), _Resp()
        )
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:  # another radio: said first
        await radioinfo.reveal_private_key(
            radioinfo.RevealRequest(confirm=True, device="ab" * 32), _Resp()
        )
    assert exc.value.status_code == 409


class _Resp:
    def __init__(self):
        self.headers: dict[str, str] = {}


_ = (asyncio, chanradio, readonly, FakeLink, NEW)
