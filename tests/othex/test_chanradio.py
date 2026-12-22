"""Put on radio / clear from radio: the one channel-slot write a protected radio allows.

Everything here runs against the fake radio behind the real radio link, never a
real radio.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.channel_constants import PUBLIC_CHANNEL_KEY
from app.config import settings
from app.othex import chanradio, hooks, radio_store, radios, readonly
from app.repository import ChannelRepository

LINK_DIR = Path(__file__).resolve().parents[2] / "othex" / "radio-link"
if str(LINK_DIR) not in sys.path:
    sys.path.insert(0, str(LINK_DIR))
link = importlib.import_module("othex_radio_link")
fake_radio = importlib.import_module("fake_radio")

NEW = "#othex-new"
NEW_KEY = fake_radio.hashtag_key(NEW).hex().upper()
TEST_KEY = fake_radio.hashtag_key("#test").hex().upper()
BOT_KEY = fake_radio.hashtag_key("#bot").hex().upper()
HILLTOP_KEY = fake_radio.hashtag_key("#hilltop").hex().upper()


async def until(cond, timeout: float = 10.0, what: str = "condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = cond()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return value
        await asyncio.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


class MainRuntime:
    """The main radio's runtime: the real slot maps, with radio_operation over a test link."""

    def __init__(self, mc):
        from app.radio import RadioManager

        self._rm = RadioManager()
        self.mc = mc
        self.meshcore = mc
        self.device_info_loaded = True
        self.max_channels = 40
        self.is_connected = True
        self.is_setup_in_progress = False
        self.ops: list[str] = []

    def __getattr__(self, name):
        return getattr(self._rm, name)

    def require_connected(self):
        return self.mc

    @asynccontextmanager
    async def radio_operation(self, name, **_kw):
        self.ops.append(name)
        yield self.mc


def slot_writes(radio) -> list[dict]:
    return [c for c in radio.changed if c["cmd"] in ("SET_CHANNEL", "32")]


@pytest.fixture
def protected(monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    monkeypatch.setattr(settings, "othex_protect_radio", True, raising=False)
    readonly.install_command_guard()
    chanradio.reset_cache()
    yield
    chanradio.reset_cache()


@pytest.fixture
async def main(test_db, protected, monkeypatch):
    """A protected main radio: real MeshCore over a writable link to the fake radio."""
    from meshcore import MeshCore

    monkeypatch.setattr(radio_store, "db", test_db)
    backend = link.FakeBackend(traffic=False, seed=21)
    lk = link.Link(backend, ["127.0.0.1"], 0, ["127.0.0.1/32"], read_only=False)
    task = asyncio.create_task(backend.run())
    await lk.bind()
    port = lk.servers[0].sockets[0].getsockname()[1]
    mc = await asyncio.wait_for(MeshCore.create_tcp("127.0.0.1", port), 10)
    rt = MainRuntime(mc)
    mgr = SimpleNamespace(primary_id=1, links={}, pick_for_channel=lambda rid=None: 1)
    monkeypatch.setattr(chanradio, "_primary_rt", lambda: rt)
    monkeypatch.setattr(chanradio, "_manager", lambda: mgr)
    monkeypatch.setattr(chanradio, "_label_for", AsyncMock(return_value="Main radio (Fake)"))
    # seed the slot map the way the protected post-connect sync does
    await readonly.read_channel_slots(mc, rt)
    try:
        yield SimpleNamespace(mc=mc, rt=rt, radio=backend.radio, db=test_db)
    finally:
        await mc.disconnect()
        for srv in lk.servers:
            srv.close()
        await backend.close()
        task.cancel()


def client() -> httpx.AsyncClient:
    from app.routers import channels

    app = FastAPI()
    app.middleware("http")(hooks.othex_radio_gate)
    app.include_router(chanradio.router, prefix="/api/othex")
    app.include_router(channels.router, prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def add_channel(name: str, key: str, on_radio: bool = False) -> None:
    await ChannelRepository.upsert(key=key, name=name, is_hashtag=True, on_radio=on_radio)


async def plan(c, key, radio_id=None):
    return await c.post(f"/api/othex/channels/{key}/put-on-radio/plan", json={"radio_id": radio_id})


async def device_for(c, radio_id=None) -> str:
    """The identity the operator's confirm carries (as the client reads it)."""
    q = "" if radio_id is None else f"?radio_id={radio_id}"
    r = await c.get(f"/api/othex/channels/radio-slots{q}")
    return (r.json().get("device") if r.status_code == 200 else None) or "00" * 32


async def put(c, key, slot, radio_id=None, name=None):
    if name is None:
        channel = await ChannelRepository.get_by_key(key.upper())
        name = channel.name if channel is not None else "#none"
    return await c.post(
        f"/api/othex/channels/{key}/put-on-radio",
        json={
            "radio_id": radio_id,
            "slot": slot,
            "device": await device_for(c, radio_id),
            "name": name,
        },
    )


async def clear(c, key, slot, radio_id=None):
    return await c.post(
        f"/api/othex/channels/{key}/clear-from-radio",
        json={"radio_id": radio_id, "slot": slot, "device": await device_for(c, radio_id)},
    )


# ----------------------------------------------------------------- put on radio


async def test_put_on_radio_writes_only_the_confirmed_empty_slot(main, caplog):
    await add_channel(NEW, NEW_KEY)
    before = [None if ch is None else (ch.name, ch.key) for ch in main.radio.channels]
    async with client() as c:
        r = await plan(c, NEW_KEY)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["on_radio"] is False and body["slot"] == 4
        assert body["radio_label"] == "Main radio (Fake)" and body["channel_name"] == NEW
        assert slot_writes(main.radio) == []  # planning only reads

        caplog.set_level("INFO", logger="othex.audit")
        r = await put(c, NEW_KEY, 4)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "written" and r.json()["slot"] == 4

    after = [None if ch is None else (ch.name, ch.key) for ch in main.radio.channels]
    assert after[4] == (NEW, bytes.fromhex(NEW_KEY))
    assert after[:4] == before[:4] and after[5:] == before[5:]  # nothing else moved
    assert len(slot_writes(main.radio)) == 1
    assert main.radio.transmitted == []
    assert main.rt.get_cached_channel_slot(NEW_KEY) == 4
    assert (await ChannelRepository.get_by_key(NEW_KEY)).on_radio is True
    assert readonly.open_slot_write_allowances() == 0
    line = next(r.getMessage() for r in caplog.records if r.name == "othex.audit")
    assert NEW in line and "slot=4" in line and "Main radio" in line
    assert NEW_KEY not in line and NEW_KEY.lower() not in line  # never the key


async def test_already_on_radio_writes_nothing(main):
    async with client() as c:
        r = await plan(c, TEST_KEY)
        assert r.json() == {
            "radio_id": 1,
            "radio_label": "Main radio (Fake)",
            "channel_name": "#test",
            "on_radio": True,
            "slot": 1,
            "device": main.mc.self_info["public_key"].lower(),
        }
        r = await put(c, TEST_KEY, 4)
        assert r.status_code == 200 and r.json()["status"] == "already" and r.json()["slot"] == 1
    assert slot_writes(main.radio) == []
    assert main.radio.channels[4] is None


async def test_full_radio_refuses(main):
    for i in range(4, 8):
        main.radio.channels[i] = fake_radio.Channel(f"#full{i}", fake_radio.hashtag_key(f"#f{i}"))
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        r = await plan(c, NEW_KEY)
        assert r.status_code == 409 and r.json()["detail"] == chanradio.FULL_DETAIL
        r = await put(c, NEW_KEY, 4)
        assert r.status_code == 409 and r.json()["detail"] == chanradio.FULL_DETAIL
    assert slot_writes(main.radio) == []


async def test_unclear_slot_refuses(main):
    """A slot that is neither strictly empty nor a real channel blocks any write."""
    main.radio.channels[6] = fake_radio.Channel("odd", bytes(16))  # name, zero key
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        r = await put(c, NEW_KEY, 4)
        assert r.status_code == 409 and r.json()["detail"] == chanradio.UNREAD_DETAIL
    assert slot_writes(main.radio) == []


async def test_a_nameless_channel_is_an_ordinary_one(main):
    """A key without a name blocks no write elsewhere, and its own slot can be cleared."""
    main.radio.channels[6] = fake_radio.Channel("", b"\x07" * 16)
    await add_channel(NEW, NEW_KEY)
    await add_channel("Unnamed 0707", "07" * 16)
    async with client() as c:
        assert (await plan(c, "07" * 16)).json()["slot"] == 6  # on the radio already
        r = await put(c, NEW_KEY, 4)
        assert r.status_code == 200 and r.json()["status"] == "written", r.text
        r = await clear(c, "07" * 16, 6)
        assert r.status_code == 200 and r.json()["status"] == "cleared", r.text
    assert main.radio.channels[6] is None and main.radio.channels[4].name == NEW


async def test_unreadable_slot_refuses(main, monkeypatch):
    real = main.mc.commands.get_channel

    async def flaky(idx, *a, **kw):
        if idx == 5:
            return None  # no answer
        return await real(idx, *a, **kw)

    monkeypatch.setattr(main.mc.commands, "get_channel", flaky)
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        assert (await plan(c, NEW_KEY)).status_code == 409
        r = await put(c, NEW_KEY, 4)
        assert r.status_code == 409 and r.json()["detail"] == chanradio.UNREAD_DETAIL
    assert slot_writes(main.radio) == []


async def test_answer_for_another_slot_is_unknown(main, monkeypatch):
    real = main.mc.commands.get_channel

    async def crossed(idx, *a, **kw):
        return await real(5 if idx == 4 else idx, *a, **kw)  # slot 4 answers as slot 5

    monkeypatch.setattr(main.mc.commands, "get_channel", crossed)
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        assert (await put(c, NEW_KEY, 4)).status_code == 409
    assert slot_writes(main.radio) == []


async def test_slot_taken_since_confirm_is_refused(main):
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        assert (await plan(c, NEW_KEY)).json()["slot"] == 4
        main.radio.channels[4] = fake_radio.Channel("#other", fake_radio.hashtag_key("#other"))
        r = await put(c, NEW_KEY, 4)
        assert r.status_code == 409 and "no longer empty" in r.json()["detail"]
        r = await put(c, NEW_KEY, 2)  # an occupied slot the client made up
        assert r.status_code == 409
        r = await put(c, NEW_KEY, 39)  # past the radio's real slots (absent)
        assert r.status_code == 409
        r = await put(c, NEW_KEY, 40)  # past the slot count
        assert r.status_code == 409
    assert main.radio.channels[4].name == "#other"
    assert slot_writes(main.radio) == []


async def test_readback_mismatch_is_reported_and_slot_left_unknown(main, monkeypatch):
    real = main.radio._dispatch

    def wrong_write(code, f):
        out = real(code, f)
        if code == 32:  # the radio stored something else
            main.radio.channels[f[1]] = fake_radio.Channel("#garbled", bytes(range(16)))
        return out

    monkeypatch.setattr(main.radio, "_dispatch", wrong_write)
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        r = await put(c, NEW_KEY, 4)
        assert r.status_code == 502 and "did not confirm" in r.json()["detail"]
    assert main.rt.get_cached_channel_slot(NEW_KEY) is None
    assert 4 not in main.rt._channel_key_by_slot
    assert (await ChannelRepository.get_by_key(NEW_KEY)).on_radio is False
    assert readonly.open_slot_write_allowances() == 0


async def test_radio_refusing_the_write(main, monkeypatch):
    real = main.radio._dispatch
    monkeypatch.setattr(
        main.radio, "_dispatch", lambda code, f: main.radio._err(1) if code == 32 else real(code, f)
    )
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        r = await put(c, NEW_KEY, 4)
        assert r.status_code == 502
    assert main.radio.channels[4] is None
    assert readonly.open_slot_write_allowances() == 0


async def test_read_only_refuses_everything(main, monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        for r in (
            await plan(c, NEW_KEY),
            await put(c, NEW_KEY, 4),
            await clear(c, HILLTOP_KEY, 3),
        ):
            assert r.status_code == 409 and "read-only" in r.json()["detail"].lower()
    # the handlers refuse on their own too (not only the route gate)
    with pytest.raises(Exception) as err:
        await chanradio.put_on_radio(
            NEW_KEY, chanradio.PutRequest(slot=4, device=main.mc.self_info["public_key"], name=NEW)
        )
    assert getattr(err.value, "status_code", None) == 409
    with pytest.raises(Exception) as err:
        await chanradio.clear_from_radio(
            HILLTOP_KEY, chanradio.SlotRequest(slot=3, device=main.mc.self_info["public_key"])
        )
    assert getattr(err.value, "status_code", None) == 409
    assert slot_writes(main.radio) == []


async def test_only_for_a_protected_radio(main, monkeypatch):
    monkeypatch.setattr(settings, "othex_protect_radio", False, raising=False)
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        assert (await put(c, NEW_KEY, 4)).status_code == 409
    assert slot_writes(main.radio) == []


# ----------------------------------------------------------------- the guard


async def test_guard_still_refuses_every_other_slot_write(main):
    """The allowance lets through one exact frame, from one task, on one radio, once."""
    from meshcore import EventType

    cmds = main.mc.commands
    frame = chanradio.set_channel_frame(4, NEW, bytes.fromhex(NEW_KEY))
    other = chanradio.set_channel_frame(5, NEW, bytes.fromhex(NEW_KEY))

    # no allowance: the core app's own channel load is refused
    res = await cmds.set_channel(4, NEW, bytes.fromhex(NEW_KEY))
    assert res.payload.get("reason") == "protected"

    with readonly.allow_one_slot_write(cmds, frame):
        # another slot, the library's own path, another command: all still refused
        assert (await cmds.send(other, [EventType.OK, EventType.ERROR])).payload.get(
            "reason"
        ) == "protected"
        res = await cmds.set_channel(5, "#x", bytes(16))
        assert res.payload.get("reason") == "protected"
        assert (await cmds.set_time(1)).payload.get("reason") == "protected"

        # the same bytes from another task (another request) are refused
        async def intruder():
            return await cmds.send(frame, [EventType.OK, EventType.ERROR])

        res = await asyncio.create_task(intruder())
        assert res.payload.get("reason") == "protected"

        # another radio's handler with the same bytes is refused
        class OtherHandler:
            pass

        assert not readonly._take_slot_write_allowance(OtherHandler(), frame)

        # the allowed write, once
        res = await cmds.send(frame, [EventType.OK, EventType.ERROR])
        assert res.type == EventType.OK
        # and never twice
        res = await cmds.send(frame, [EventType.OK, EventType.ERROR])
        assert res.payload.get("reason") == "protected"
    assert readonly.open_slot_write_allowances() == 0
    res = await cmds.send(frame, [EventType.OK, EventType.ERROR])  # after the block
    assert res.payload.get("reason") == "protected"
    assert len(slot_writes(main.radio)) == 1


async def test_allowance_never_outlives_its_block(main):
    from meshcore import EventType

    cmds = main.mc.commands
    frame = chanradio.set_channel_frame(4, NEW, bytes.fromhex(NEW_KEY))
    with pytest.raises(RuntimeError):
        with readonly.allow_one_slot_write(cmds, frame):
            raise RuntimeError("request failed before the write")
    assert readonly.open_slot_write_allowances() == 0
    res = await cmds.send(frame, [EventType.OK, EventType.ERROR])
    assert res.payload.get("reason") == "protected"
    with pytest.raises(ValueError):  # only a single well-formed channel-slot write
        with readonly.allow_one_slot_write(cmds, b"\x06" + bytes(49)):
            pass
    with pytest.raises(ValueError):
        with readonly.allow_one_slot_write(cmds, frame[:-1]):
            pass
    assert readonly.open_slot_write_allowances() == 0
    assert slot_writes(main.radio) == []


async def test_allowance_does_not_open_read_only(main, monkeypatch):
    from meshcore import EventType

    cmds = main.mc.commands
    frame = chanradio.set_channel_frame(4, NEW, bytes.fromhex(NEW_KEY))
    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
    with pytest.raises(RuntimeError):
        with readonly.allow_one_slot_write(cmds, frame):
            pass
    assert readonly.open_slot_write_allowances() == 0
    res = await cmds.send(frame, [EventType.OK, EventType.ERROR])
    assert res.payload.get("reason") == "read_only"
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    monkeypatch.setattr(settings, "othex_protect_radio", False, raising=False)
    with pytest.raises(RuntimeError):  # outside protected mode nothing needs allowing
        with readonly.allow_one_slot_write(cmds, frame):
            pass
    assert readonly.open_slot_write_allowances() == 0
    assert slot_writes(main.radio) == []


async def test_a_different_radio_than_confirmed_is_refused(main):
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        body = (await plan(c, NEW_KEY)).json()
        assert body["device"] == main.mc.self_info["public_key"].lower()
        r = await c.post(
            f"/api/othex/channels/{NEW_KEY}/put-on-radio",
            json={"slot": 4, "device": "ab" * 32, "name": NEW},
        )
        assert r.status_code == 409 and r.json()["detail"] == chanradio.CHANGED_DETAIL
        r = await c.post(
            f"/api/othex/channels/{HILLTOP_KEY}/clear-from-radio",
            json={"slot": 3, "device": "ab" * 32},
        )
        assert r.status_code == 409 and r.json()["detail"] == chanradio.CHANGED_DETAIL
        r = await c.post(
            f"/api/othex/channels/{NEW_KEY}/put-on-radio",
            json={"slot": 4, "device": body["device"], "name": NEW},
        )
        assert r.status_code == 200, r.text
    assert len(slot_writes(main.radio)) == 1


async def test_writes_without_a_confirmed_radio_identity_are_refused(main, monkeypatch):
    """No device in the request, or none known for the radio: nothing is written."""
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        for body in ({"slot": 4, "name": NEW}, {"slot": 4, "name": NEW, "device": ""}):
            r = await c.post(f"/api/othex/channels/{NEW_KEY}/put-on-radio", json=body)
            assert r.status_code == 422, r.text
        for body in ({"slot": 3}, {"slot": 3, "device": None}):
            r = await c.post(f"/api/othex/channels/{HILLTOP_KEY}/clear-from-radio", json=body)
            assert r.status_code == 422, r.text
        # the radio reports no identity: even a confirm that names one is refused
        confirmed = main.mc.self_info["public_key"]
        monkeypatch.delitem(main.mc.self_info, "public_key")
        r = await c.post(
            f"/api/othex/channels/{HILLTOP_KEY}/clear-from-radio",
            json={"slot": 3, "device": confirmed},
        )
        assert r.status_code == 409 and r.json()["detail"] == chanradio.CHANGED_DETAIL
        r = await c.post(
            f"/api/othex/channels/{NEW_KEY}/put-on-radio",
            json={"slot": 4, "device": confirmed, "name": NEW},
        )
        assert r.status_code == 409
    assert slot_writes(main.radio) == []


async def test_a_channel_renamed_since_the_confirm_is_not_written(main, monkeypatch):
    """The confirm showed "#othex-new"; another device renamed it: nothing is written."""
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        planned = (await plan(c, NEW_KEY)).json()
        assert planned["channel_name"] == NEW
        await ChannelRepository.upsert(key=NEW_KEY, name="#archive", is_hashtag=True)
        r = await put(c, NEW_KEY, planned["slot"], name=planned["channel_name"])
        assert r.status_code == 409 and r.json()["detail"] == chanradio.RENAMED_DETAIL

        # renamed during the write's own slot reads: the late check catches it too
        await ChannelRepository.upsert(key=NEW_KEY, name=NEW, is_hashtag=True)
        original = chanradio.read_slot

        async def rename_then_read(mc, slot):
            await ChannelRepository.upsert(key=NEW_KEY, name="#archive", is_hashtag=True)
            return await original(mc, slot)

        monkeypatch.setattr(chanradio, "read_slot", rename_then_read)
        r = await put(c, NEW_KEY, planned["slot"], name=NEW)
        assert r.status_code == 409 and "Nothing was written" in r.json()["detail"]
    assert slot_writes(main.radio) == []
    assert main.radio.channels[planned["slot"]] is None


async def test_held_queue_blocks_slot_changes(main):
    """Queued channel messages name their slot: no slot changes while some wait."""
    await add_channel(NEW, NEW_KEY)
    main.rt.othex_queue_halted = "A queued message could not be stored"
    async with client() as c:
        for r in (await plan(c, NEW_KEY), await put(c, NEW_KEY, 4), await clear(c, HILLTOP_KEY, 3)):
            assert r.status_code == 409 and "Messages are waiting" in r.json()["detail"]
        r = await plan(c, TEST_KEY)  # already on the radio: nothing to change, still answered
        assert r.status_code == 200 and r.json()["on_radio"] is True
    assert slot_writes(main.radio) == []


async def test_bad_names_keys_and_inputs_are_refused_before_any_write(main):
    zero = "0" * 32
    await add_channel("#zero", zero)
    await add_channel("bad\x00name", NEW_KEY)
    async with client() as c:
        assert (await put(c, zero, 4)).status_code == 422
        r = await put(c, NEW_KEY, 4)
        assert r.status_code == 422 and "characters" in r.json()["detail"]
        spaced = " ".join(NEW_KEY[i : i + 2] for i in range(0, 32, 2))
        assert (await put(c, spaced, 4)).status_code == 422
        r = await c.post(f"/api/othex/channels/{NEW_KEY}/put-on-radio", json={"slot": True})
        assert r.status_code == 422
        r = await c.post(
            f"/api/othex/channels/{NEW_KEY}/put-on-radio", json={"slot": 4, "radio_id": True}
        )
        assert r.status_code == 422
        r = await c.post(f"/api/othex/channels/{NEW_KEY}/put-on-radio", json={"slot": "4"})
        assert r.status_code == 422
    assert slot_writes(main.radio) == []


async def test_a_gap_inside_the_radios_slots_is_not_empty(main, monkeypatch):
    real = main.mc.commands.get_channel

    async def gap(idx, *a, **kw):
        return await real(40 if idx == 5 else idx, *a, **kw)  # slot 5: "no such slot"

    monkeypatch.setattr(main.mc.commands, "get_channel", gap)
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        r = await put(c, NEW_KEY, 4)
        assert r.status_code == 409 and r.json()["detail"] == chanradio.UNREAD_DETAIL
    assert slot_writes(main.radio) == []


async def test_channel_deleted_during_the_scan_is_not_written(main, monkeypatch):
    real_scan = chanradio.scan

    async def scan_then_delete(mc, count):
        out = await real_scan(mc, count)
        await ChannelRepository.delete(NEW_KEY)
        return out

    monkeypatch.setattr(chanradio, "scan", scan_then_delete)
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        r = await put(c, NEW_KEY, 4)
        assert r.status_code == 409 and "deleted" in r.json()["detail"]
    assert slot_writes(main.radio) == []
    assert main.radio.channels[4] is None


async def test_unclear_answer_is_settled_by_the_readback(main, monkeypatch, caplog):
    real = main.radio._dispatch

    def silent_write(code, f):
        out = real(code, f)
        return [] if code == 32 else out  # wrote it, but the answer was lost

    monkeypatch.setattr(main.radio, "_dispatch", silent_write)
    monkeypatch.setattr(main.mc.commands, "default_timeout", 0.3, raising=False)
    caplog.set_level("INFO", logger="othex.audit")
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        r = await put(c, NEW_KEY, 4)
        assert r.status_code == 200 and r.json()["status"] == "written", r.text
    assert len(slot_writes(main.radio)) == 1  # never sent a second time
    assert main.rt.get_cached_channel_slot(NEW_KEY) == 4
    assert any("confirmed by readback" in r.getMessage() for r in caplog.records)


async def test_cancelled_write_leaves_the_slot_unknown(monkeypatch):
    marked: list[int] = []
    target = SimpleNamespace(label="R", note_unknown=marked.append)

    async def cancelled(mc, frame):
        raise asyncio.CancelledError

    monkeypatch.setattr(chanradio, "_write_slot", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await chanradio._write_and_confirm(
            None, target, 4, b"", lambda *_: True, "put-on-radio", "#x"
        )
    assert marked == [4]


async def test_a_fresh_scan_corrects_the_slot_map(main):
    """#bot moved from slot 2 to slot 5 behind the app's back: the scan puts it right."""
    bot = main.radio.channels[2]
    main.radio.channels[2], main.radio.channels[5] = None, bot
    assert main.rt.get_cached_channel_slot(BOT_KEY) == 2
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        assert (await plan(c, NEW_KEY)).json()["slot"] == 2
    assert main.rt.get_cached_channel_slot(BOT_KEY) == 5
    assert slot_writes(main.radio) == []


def test_frame_matches_the_library_encoding():
    from meshcore.commands.base import CommandHandlerBase  # noqa: F401

    secret = bytes.fromhex(NEW_KEY)
    frame = chanradio.set_channel_frame(4, NEW, secret)
    assert frame == b"\x20\x04" + NEW.encode().ljust(32, b"\0") + secret
    assert chanradio.set_channel_frame(9, "", bytes(16)) == b"\x20\x09" + bytes(48)


# ----------------------------------------------------------------- clear from radio


async def test_clear_from_radio_empties_exactly_that_slot(main, caplog):
    await add_channel("#hilltop", HILLTOP_KEY, on_radio=True)
    before = [None if ch is None else (ch.name, ch.key) for ch in main.radio.channels]
    caplog.set_level("INFO", logger="othex.audit")
    async with client() as c:
        r = await clear(c, HILLTOP_KEY, 3)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "cleared"
    after = [None if ch is None else (ch.name, ch.key) for ch in main.radio.channels]
    assert after[3] is None
    assert after[:3] == before[:3] and after[4:] == before[4:]
    assert len(slot_writes(main.radio)) == 1
    assert main.rt.get_cached_channel_slot(HILLTOP_KEY) is None
    assert main.rt.get_pending_message_channel_key(3) is None
    assert (await ChannelRepository.get_by_key(HILLTOP_KEY)).on_radio is False
    line = next(r.getMessage() for r in caplog.records if r.name == "othex.audit")
    assert "#hilltop" in line and "slot=3" in line and HILLTOP_KEY not in line
    assert readonly.open_slot_write_allowances() == 0


async def test_clear_refuses_slot_zero_public_and_other_keys(main):
    async with client() as c:
        assert (await clear(c, PUBLIC_CHANNEL_KEY, 0)).status_code == 409
        assert (await clear(c, PUBLIC_CHANNEL_KEY, 3)).status_code == 409
        assert (await clear(c, HILLTOP_KEY, 0)).status_code == 409
        r = await clear(c, TEST_KEY, 2)  # slot 2 holds #bot, not #test
        assert r.status_code == 409 and "no longer holds" in r.json()["detail"]
        assert (await clear(c, NEW_KEY, 4)).status_code == 409  # empty slot
        assert (await clear(c, TEST_KEY, 40)).status_code == 409
    assert slot_writes(main.radio) == []
    assert main.radio.channels[1].name == "#test" and main.radio.channels[2].name == "#bot"


async def test_delete_marks_when_a_radio_is_offline_and_fails_closed(main, monkeypatch):
    apponly = fake_radio.hashtag_key("#apponly").hex().upper()
    await add_channel("#apponly", apponly)
    main.rt.is_connected = False  # the main radio's slots are not known right now
    async with client() as c:
        assert (await c.delete(f"/api/channels/{apponly}")).status_code == 200
    assert await chanradio.is_dismissed(apponly)
    main.rt.is_connected = True

    async def broken(*_a, **_kw):
        raise RuntimeError("disk full")

    monkeypatch.setattr(chanradio, "dismiss", broken)
    await add_channel("#hilltop", HILLTOP_KEY, on_radio=True)
    async with client() as c:
        r = await c.delete(f"/api/channels/{HILLTOP_KEY}")
        assert r.status_code == 503
    assert await ChannelRepository.get_by_key(HILLTOP_KEY) is not None  # nothing deleted


async def test_clear_readback_mismatch(main, monkeypatch):
    real = main.radio._dispatch

    def ignore_clear(code, f):
        if code == 32:
            return main.radio._ok()  # says OK, keeps the channel
        return real(code, f)

    monkeypatch.setattr(main.radio, "_dispatch", ignore_clear)
    async with client() as c:
        r = await clear(c, HILLTOP_KEY, 3)
        assert r.status_code == 502
        assert main.rt.get_cached_channel_slot(HILLTOP_KEY) is None  # left unknown, not "empty"
        layout = (await c.get("/api/othex/channels/radio-slots")).json()
        assert 3 in layout["unknown"] and 3 not in layout["empty"]
        assert layout["complete"] is False
        # a fresh read of every slot settles it
        monkeypatch.setattr(main.radio, "_dispatch", real)
        assert (await plan(c, NEW_KEY)).status_code in (200, 404)
    assert readonly.open_slot_write_allowances() == 0


async def test_a_second_slot_with_the_same_key_is_not_reported_empty(main):
    """The send cache keeps one slot per key; the slot map still shows the other one used."""
    main.radio.channels[6] = fake_radio.Channel("#hilltop", bytes.fromhex(HILLTOP_KEY))
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        assert (await plan(c, NEW_KEY)).status_code == 200
        layout = (await c.get("/api/othex/channels/radio-slots")).json()
    assert layout["slots"][HILLTOP_KEY] == 3
    assert layout["others"] == {"6": HILLTOP_KEY}
    assert 6 not in layout["empty"] and 6 not in layout["unknown"]
    assert slot_writes(main.radio) == []


# ----------------------------------------------------------------- dismissed radio channels


async def test_remove_from_app_only_sticks_until_added_again(main):
    from app.radio_sync import upsert_channel_from_radio_slot

    await add_channel("#hilltop", HILLTOP_KEY, on_radio=True)
    await add_channel("#apponly", fake_radio.hashtag_key("#apponly").hex().upper())
    async with client() as c:
        assert (await c.delete(f"/api/channels/{HILLTOP_KEY}")).status_code == 200
        apponly = fake_radio.hashtag_key("#apponly").hex().upper()
        assert (await c.delete(f"/api/channels/{apponly}")).status_code == 200
        assert await chanradio.is_dismissed(HILLTOP_KEY)
        assert not await chanradio.is_dismissed(apponly)  # never on a radio: no marker

        # the slot sync and the queued-message lookup keep it out, slot still mapped
        await readonly.read_channel_slots(main.mc, main.rt)
        assert await ChannelRepository.get_by_key(HILLTOP_KEY) is None
        assert main.rt.get_cached_channel_slot(HILLTOP_KEY) == 3
        payload = {"channel_name": "#hilltop", "channel_secret": bytes.fromhex(HILLTOP_KEY)}
        assert await upsert_channel_from_radio_slot(payload, on_radio=False) == HILLTOP_KEY
        assert await ChannelRepository.get_by_key(HILLTOP_KEY) is None

        listed = (await c.get("/api/othex/channels/dismissed")).json()
        assert [d["key"] for d in listed] == [HILLTOP_KEY]
        assert listed[0]["name"] == "#hilltop"
        assert listed[0]["on_radio"] == [
            {"radio_id": 1, "radio_label": "Main radio (Fake)", "slot": 3}
        ]

        # adding it again in the app clears the marker
        r = await c.post("/api/channels", json={"name": "#hilltop"})
        assert r.status_code == 200, r.text
        assert not await chanradio.is_dismissed(HILLTOP_KEY)
        assert (await c.get("/api/othex/channels/dismissed")).json() == []
    assert slot_writes(main.radio) == []


async def test_restore_brings_a_dismissed_channel_back(main):
    await add_channel("#hilltop", HILLTOP_KEY, on_radio=True)
    async with client() as c:
        await c.delete(f"/api/channels/{HILLTOP_KEY}")
        r = await c.post(f"/api/othex/channels/dismissed/{HILLTOP_KEY}/restore")
        assert r.status_code == 200 and r.json()["name"] == "#hilltop"
        channel = await ChannelRepository.get_by_key(HILLTOP_KEY)
        assert channel is not None and channel.on_radio is True
        assert not await chanradio.is_dismissed(HILLTOP_KEY)
        r = await c.post(f"/api/othex/channels/dismissed/{HILLTOP_KEY}/restore")
        assert r.status_code == 404
        # restoring is database only, so it works while read-only
        await c.delete(f"/api/channels/{HILLTOP_KEY}")
    chanradio.reset_cache()
    assert await chanradio.is_dismissed(HILLTOP_KEY)  # stored, not only cached
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(settings, "radio_read_only", True, raising=False)
        async with client() as c:
            r = await c.post(f"/api/othex/channels/dismissed/{HILLTOP_KEY}/restore")
            assert r.status_code == 200
    assert slot_writes(main.radio) == []


async def test_put_on_radio_clears_a_stale_marker(main):
    await chanradio.dismiss(NEW_KEY, NEW)
    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        assert (await put(c, NEW_KEY, 4)).json()["status"] == "written"
    assert not await chanradio.is_dismissed(NEW_KEY)


async def test_radio_slots_map_needs_no_radio_reads(main, monkeypatch):
    calls = []
    real = main.mc.commands.get_channel

    async def counted(idx, *a, **kw):
        calls.append(idx)
        return await real(idx, *a, **kw)

    monkeypatch.setattr(main.mc.commands, "get_channel", counted)
    async with client() as c:
        body = (await c.get("/api/othex/channels/radio-slots")).json()
    assert body["known"] is True and body["protect_radio"] is True
    assert body["slots"][TEST_KEY] == 1 and body["slots"][HILLTOP_KEY] == 3
    assert calls == []


# ----------------------------------------------------------------- a second radio


class FakeLink:
    def __init__(self, seed: int):
        self.lk = link.Link(
            link.FakeBackend(traffic=False, seed=seed),
            ["127.0.0.1"],
            0,
            allow=["127.0.0.1/32"],
            read_only=False,
        )
        self.task: asyncio.Task | None = None
        self.port = 0

    @property
    def radio(self):
        return self.lk.backend.radio

    async def start(self):
        self.task = asyncio.create_task(self.lk.backend.run())
        await self.lk.bind()
        await until(lambda: self.lk.backend.connected, 3, "fake radio up")
        self.port = self.lk.servers[0].sockets[0].getsockname()[1]
        return self

    async def stop(self):
        for srv in self.lk.servers:
            srv.close()
        await self.lk.backend.close()
        if self.task:
            self.task.cancel()


@pytest.fixture
async def second(test_db, protected, monkeypatch):
    monkeypatch.setattr(radio_store, "db", test_db)
    monkeypatch.setattr(radios, "BACKOFF_BASE", 0.05)
    monkeypatch.setattr(radios, "BACKOFF_MAX", 0.5)
    monkeypatch.setattr(radios, "LIVENESS_POLL", 0.1)
    mgr = radios.ProfileRadios()
    monkeypatch.setattr(radios, "manager", mgr)
    await mgr.start()
    fl = await FakeLink(31).start()
    try:
        yield SimpleNamespace(mgr=mgr, fl=fl)
    finally:
        await mgr.stop()
        await fl.stop()


async def test_second_radio_put_clear_and_dismissed_sync(second):
    mgr, fl = second.mgr, second.fl
    await chanradio.dismiss(BOT_KEY, "#bot")  # removed from the app only, earlier
    row = await mgr.add("Truck", "tcp", "127.0.0.1", fl.port)
    rid = row["id"]
    await until(lambda: rid in mgr.links and mgr.links[rid].ready, 15, "Truck ready")
    lk = mgr.links[rid]
    assert lk.slot_by_key.get(BOT_KEY) == 2  # mapped
    assert await ChannelRepository.get_by_key(BOT_KEY) is None  # but not re-added
    assert await ChannelRepository.get_by_key(TEST_KEY) is not None

    await add_channel(NEW, NEW_KEY)
    async with client() as c:
        r = await plan(c, NEW_KEY, rid)
        assert r.status_code == 200, r.text
        assert r.json()["slot"] == 4 and r.json()["radio_label"].startswith("Truck")
        r = await put(c, NEW_KEY, 4, rid)
        assert r.status_code == 200 and r.json()["status"] == "written", r.text
        assert fl.radio.channels[4].name == NEW
        assert lk.slot_by_key[NEW_KEY] == 4 and 4 not in lk.slot_empty

        r = await clear(c, NEW_KEY, 4, rid)
        assert r.status_code == 200, r.text
        assert fl.radio.channels[4] is None
        assert NEW_KEY not in lk.slot_by_key and 4 in lk.slot_empty

        r = await clear(c, TEST_KEY, 2, rid)  # wrong slot for this key
        assert r.status_code == 409
        assert (await put(c, NEW_KEY, 4, 999)).status_code == 404
    assert len(slot_writes(fl.radio)) == 2
    assert fl.radio.transmitted == []
    assert readonly.open_slot_write_allowances() == 0


@pytest.mark.parametrize("what", ["put-on-radio/plan", "put-on-radio", "clear-from-radio"])
async def test_an_id_no_radio_can_have_is_refused(main, what):
    body = {"slot": 4, "device": "ab" * 32, "name": "#test"}
    async with client() as c:
        for bad in (0, -1, 2**63, 10**30):
            r = await c.post(
                f"/api/othex/channels/{TEST_KEY}/{what}", json={**body, "radio_id": bad}
            )
            assert r.status_code == 422, (bad, r.text)
        r = await c.get(f"/api/othex/channels/radio-slots?radio_id={2**63}")
        assert r.status_code == 422
    assert slot_writes(main.radio) == []
