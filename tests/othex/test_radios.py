"""Multi-radio profiles: extra radios feed one shared archive.

Every radio here is the in-process fake radio served by the real radio link
over TCP on 127.0.0.1 (ephemeral ports), so the server's meshcore client talks
to it exactly as it would to a real link. Nothing reaches a real radio.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException

LINK_DIR = Path(__file__).resolve().parents[2] / "othex" / "radio-link"
if str(LINK_DIR) not in sys.path:
    sys.path.insert(0, str(LINK_DIR))

link = importlib.import_module("othex_radio_link")
fake = importlib.import_module("fake_radio")

from app.othex import hooks, radio_store, radios, radios_api, readonly  # noqa: E402
from app.repository import ContactRepository, MessageRepository  # noqa: E402

# ----------------------------------------------------------------- helpers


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


class FakeLink:
    """A fake radio behind the real radio link, on an ephemeral port."""

    def __init__(self, seed: int, read_only: bool = True):
        self.lk = link.Link(
            link.FakeBackend(traffic=False, seed=seed),
            ["127.0.0.1"],
            0,
            allow=["127.0.0.1/32"],
            read_only=read_only,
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
async def profile(test_db, monkeypatch):
    monkeypatch.setattr(radio_store, "db", test_db)
    monkeypatch.setattr(radios, "BACKOFF_BASE", 0.05)
    monkeypatch.setattr(radios, "BACKOFF_MAX", 0.5)
    monkeypatch.setattr(radios, "LIVENESS_POLL", 0.1)
    mgr = radios.ProfileRadios()
    monkeypatch.setattr(radios, "manager", mgr)
    monkeypatch.setattr(radios_api, "manager", mgr)
    # no background DM retries outliving the test
    from app.services import message_send

    monkeypatch.setattr(message_send, "DM_SEND_MAX_ATTEMPTS", 1)
    await mgr.start()
    links: list[FakeLink] = []

    async def new_link(seed: int, read_only: bool = True) -> FakeLink:
        fl = await FakeLink(seed, read_only).start()
        links.append(fl)
        return fl

    mgr.new_link = new_link  # type: ignore[attr-defined]
    try:
        yield mgr
    finally:
        await mgr.stop()
        for fl in links:
            await fl.stop()


async def add_ready(mgr, label: str, fl: FakeLink) -> int:
    row = await mgr.add(label, "tcp", "127.0.0.1", fl.port)
    rid = row["id"]
    await until(lambda: rid in mgr.links and mgr.links[rid].ready, 15, f"{label} ready")
    return rid


async def message_ids(db, text_like: str) -> list[int]:
    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT id FROM messages WHERE text LIKE ? ORDER BY id", (f"%{text_like}",)
        ) as cur:
            return [r["id"] for r in await cur.fetchall()]


def api_client() -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(radios_api.router, prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


# ----------------------------------------------------------------- tests


async def test_same_channel_packet_on_two_radios_is_one_message_with_two_heard_rows(
    profile, test_db
):
    a_link, b_link = await profile.new_link(7), await profile.new_link(8)
    a = await add_ready(profile, "Truck", a_link)
    b = await add_ready(profile, "Base", b_link)

    ra = a_link.radio
    raw = ra.emit_channel_message(
        1, ra.chatters[1], "net check from the north side", path=[ra.repeaters[0]]
    )
    b_link.radio._rx_log(raw, 4.5, -90)  # the same packet reaches the second radio

    async def two_heard():
        ids = await message_ids(test_db, "net check from the north side")
        if len(ids) != 1:
            return False
        rows = (await radio_store.heard_for_messages(ids))[ids[0]]
        return rows if {r["radio_id"] for r in rows} == {a, b} else False

    rows = await until(two_heard, 10, "two heard rows")
    assert len(await message_ids(test_db, "net check from the north side")) == 1
    by_radio = {r["radio_id"]: r for r in rows}
    assert by_radio[a]["path"] == ra.repeaters[0].hash(ra.path_hash_mode + 1).hex()
    assert by_radio[a]["path_len"] == 1
    assert by_radio[b]["snr"] == 4.5 and by_radio[b]["rssi"] == -90
    assert {r["label"] for r in rows} == {"Truck", "Base"}
    assert all(r["kind"] == "heard" for r in rows)

    mid = (await message_ids(test_db, "net check from the north side"))[0]
    async with api_client() as client:
        res = await client.get(f"/api/othex/radios/heard?ids=0,{mid}")
    assert res.status_code == 200
    body = res.json()
    assert body["0"] == [] and len(body[str(mid)]) == 2


async def test_dm_to_a_secondary_is_stored_with_its_via_tag(profile, test_db):
    fl = await profile.new_link(7)
    rid = await add_ready(profile, "Truck", fl)
    gull = fl.radio.chatters[0]
    fl.radio.emit_dm(gull, "meet at the north gate")

    ids = await until(lambda: message_ids(test_db, "meet at the north gate"), 10, "DM stored")
    async with test_db.readonly() as conn:
        async with conn.execute(
            "SELECT type, conversation_key, outgoing FROM messages WHERE id = ?", (ids[0],)
        ) as cur:
            row = await cur.fetchone()
    assert row["type"] == "PRIV" and row["outgoing"] == 0
    assert row["conversation_key"] == gull.pub.hex()

    async def via_recorded():  # the heard row lands just after the message row
        heard = (await radio_store.heard_for_messages(ids))[ids[0]]
        return any(r["kind"] == "received" for r in heard)

    await until(via_recorded, 10, "via tag")
    async with api_client() as client:
        res = await client.get(f"/api/othex/messages/{ids[0]}/heard")
    assert res.status_code == 200
    via = [r for r in res.json() if r["kind"] == "received"]
    assert [r["radio_id"] for r in via] == [rid]
    assert via[0]["label"] == "Truck"
    # the DM thread now prefers this radio for replies to Gull
    assert await profile.pick_for_dm(gull.pub.hex()) == rid


async def test_queue_drains_into_the_profile_on_connect(profile, test_db):
    fl = await profile.new_link(7)
    assert len(fl.radio.queue) == 3  # 2 channel + 1 DM waiting on the radio
    rid = await add_ready(profile, "Truck", fl)
    assert profile.links[rid].drained == 3
    assert fl.radio.queue == []
    chan = await message_ids(test_db, "anyone on tonight?")
    dm = await message_ids(test_db, "hey, are you around? (queued while you were away)")
    assert len(chan) == 1 and len(dm) == 1
    heard = await radio_store.heard_for_messages(chan + dm)
    assert [r["radio_id"] for r in heard[chan[0]]] == [rid]
    assert [(r["radio_id"], r["kind"]) for r in heard[dm[0]]] == [(rid, "received")]
    # the radio's own contacts joined the profile without touching routes
    from app.repository import ContactRepository

    gull = await ContactRepository.get_by_key(fl.radio.chatters[0].pub.hex())
    assert gull is not None and gull.direct_path_len == -1
    route = await radio_store.get_radio_contact(rid, gull.public_key)
    assert route is not None and route["out_path_len"] >= 0  # kept per radio


async def test_reconnects_after_the_link_drops(profile):
    fl = await profile.new_link(7)
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    assert sec.connects >= 1
    status = await profile.status_of(rid)
    assert status["online"] is True and status["pubkey"] == fl.radio.pub.hex()
    before = sec.connects  # a slow first handshake under load may already have retried

    fl.lk.backend._set_state(False, "test: radio lost")
    await until(lambda: not sec.online, 10, "offline")
    assert (await profile.status_of(rid))["online"] is False

    fl.lk.backend._set_state(True, "test: radio back")
    await until(lambda: sec.ready and sec.connects > before, 30, "reconnected")
    assert (await profile.status_of(rid))["online"] is True


async def test_remove_a_radio_keeps_the_archive(profile, test_db):
    fl = await profile.new_link(7)
    rid = await add_ready(profile, "Truck", fl)
    chan = await message_ids(test_db, "anyone on tonight?")
    assert chan

    async with api_client() as client:
        listed = (await client.get("/api/othex/radios")).json()
        assert [r["id"] for r in listed["radios"] if not r["is_primary"]] == [rid]
        assert "own keys" in listed["note"]
        primary = next(r for r in listed["radios"] if r["is_primary"])
        assert (await client.delete(f"/api/othex/radios/{primary['id']}")).status_code == 409
        res = await client.delete(f"/api/othex/radios/{rid}")
        assert res.status_code == 200
        listed = (await client.get("/api/othex/radios")).json()
        assert [r["id"] for r in listed["radios"] if not r["is_primary"]] == []

    assert rid not in profile.links
    await until(lambda: fl.lk.client is None, 5, "link client closed")
    assert await message_ids(test_db, "anyone on tonight?") == chan  # archive stays
    heard = (await radio_store.heard_for_messages(chan))[chan[0]]
    assert heard and heard[0]["label"] == "Removed radio"


async def test_add_radio_validation(profile):
    fl = await profile.new_link(7)
    async with api_client() as client:
        ok = await client.post(
            "/api/othex/radios",
            json={"label": "Truck", "transport": "tcp", "address": "127.0.0.1", "port": fl.port},
        )
        assert ok.status_code == 200 and ok.json()["label"] == "Truck"
        dup = await client.post(
            "/api/othex/radios",
            json={"label": "Again", "transport": "tcp", "address": "127.0.0.1", "port": fl.port},
        )
        assert dup.status_code == 409  # a link serves one client; no self-kicking
        ble = await client.post(
            "/api/othex/radios", json={"label": "BT", "transport": "ble", "address": "AA:BB"}
        )
        assert ble.status_code == 422
        no_port = await client.post(
            "/api/othex/radios", json={"label": "X", "transport": "tcp", "address": "10.0.0.9"}
        )
        assert no_port.status_code == 422
        where = {"transport": "tcp", "address": "10.0.0.9", "port": 5000}
        assert (
            await client.post("/api/othex/radios", json={"label": "  ", **where})
        ).status_code == 422
        # nothing anybody can see
        unseen = ("  ", "\u200b\u2060", "\u2800", "\u3164 \u115f\u1160\uffa0", "\ufe0f\u034f\u00ad")
        for bad in unseen:
            for field in ("label", "address"):
                r = await client.post("/api/othex/radios", json={"label": "Y", **where, field: bad})
                assert r.status_code == 422
        r = await client.post("/api/othex/radios", json={"label": "Y", **where, "address": "  "})
        assert r.status_code == 422
        path = f"/api/othex/radios/{ok.json()['id']}"
        for name in ("\u26f0\ufe0f", "\u5c71", "7"):  # a symbol, a letter or a number is enough
            assert (await client.patch(path, json={"label": name})).status_code == 200
        hidden = [{field: bad} for bad in unseen for field in ("label", "address")]
        for change in (*hidden, {"label": ""}, {"address": ""}):
            assert (await client.patch(path, json=change)).status_code == 422
        same = await client.patch(path, json={"address": " 127.0.0.1 "})
        assert same.status_code == 200 and same.json()["address"] == "127.0.0.1"
        for field in ("label", "transport", "address", "enabled"):
            assert (await client.patch(path, json={field: None})).status_code == 422
        assert (await client.patch(path, json={"label": "  "})).status_code == 422
        named = await client.patch(path, json={"label": " Boat "})
        assert named.status_code == 200 and named.json()["label"] == "Boat"
        assert named.json()["address"] == "127.0.0.1" and named.json()["enabled"] is True
        prof = await client.patch("/api/othex/profile", json={"name": "Rowan"})
        assert prof.status_code == 200
        assert (await client.get("/api/othex/profile")).json()["name"] == "Rowan"


async def test_a_radio_removed_during_a_save_is_no_server_error(profile, monkeypatch):
    fl = await profile.new_link(7)
    rid = await add_ready(profile, "Truck", fl)
    stopping, go_on = asyncio.Event(), asyncio.Event()
    stop = profile.links[rid].stop

    async def slow_stop():
        stopping.set()
        await go_on.wait()
        await stop()

    monkeypatch.setattr(profile.links[rid], "stop", slow_stop)
    async with api_client() as client:
        removal = asyncio.create_task(client.delete(f"/api/othex/radios/{rid}"))
        await stopping.wait()
        save = asyncio.create_task(
            client.patch(f"/api/othex/radios/{rid}", json={"address": "192.0.2.77"})
        )
        await asyncio.sleep(0.05)
        go_on.set()
        assert (await removal).status_code == 200
        res = await save
    assert res.status_code == 404
    assert res.json()["detail"] == "No such radio in this profile"


@pytest.mark.parametrize("first", [{"address": "192.0.2.77"}, {"enabled": True}])
async def test_two_saves_at_once_keep_both(profile, monkeypatch, first):
    """The first one is still being checked when another page saves a new port."""
    row = await radio_store.add_radio("Truck", "tcp", "192.0.2.7", 5000, False)
    path = f"/api/othex/radios/{row['id']}"
    checking, go_on = asyncio.Event(), asyncio.Event()
    validate = radios_api._validate_source

    async def slow(*args, **kw):
        if not checking.is_set():
            checking.set()
            await go_on.wait()
        await validate(*args, **kw)

    monkeypatch.setattr(radios_api, "_validate_source", slow)
    monkeypatch.setattr(profile, "_start_link", AsyncMock())
    async with api_client() as client:
        one = asyncio.create_task(client.patch(path, json=first))
        await checking.wait()
        two = asyncio.create_task(client.patch(path, json={"port": 6000}))
        await asyncio.sleep(0.05)
        go_on.set()
        assert [(await one).status_code, (await two).status_code] == [200, 200]
    saved = await radio_store.get_radio(row["id"])
    assert saved["port"] == 6000
    assert all(saved[k] == v for k, v in first.items())


async def test_a_connection_is_added_once(profile, monkeypatch):
    monkeypatch.setattr(profile, "_start_link", AsyncMock())
    body = {"label": "Truck", "transport": "tcp", "address": "192.0.2.7", "port": 5000}
    async with api_client() as client:
        both = await asyncio.gather(*(client.post("/api/othex/radios", json=body) for _ in "ab"))
    assert sorted(r.status_code for r in both) == [200, 409]


async def test_open_pages_hear_of_a_new_key_and_a_new_default(profile, monkeypatch):
    row = await radio_store.add_radio("Truck", "tcp", "192.0.2.7", 5000, False)
    await radios.note_identity(row["id"], "aa" * 32, "Truck", 1000)
    told = []
    monkeypatch.setattr(radios, "_broadcast", told.append)
    await radios.note_identity(row["id"], "aa" * 32, "Truck", 1001)
    assert told == []
    await radios.note_identity(row["id"], "bb" * 32, "Truck", 1002)
    assert told == [{"id": row["id"], "pubkey": "bb" * 32}]
    async with api_client() as client:
        for radio_id in (row["id"], None):
            told.clear()
            await client.patch("/api/othex/radios/default", json={"radio_id": radio_id})
            assert told == [{"default_radio_id": radio_id}]
        told.clear()
        assert (
            await client.patch("/api/othex/radios/default", json={"radio_id": 999})
        ).status_code == 404
        assert told == []


async def test_read_only_guard_covers_secondaries(profile, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "radio_read_only", True)
    readonly.install_command_guard()
    fl = await profile.new_link(7, read_only=False)  # link filter OFF: only the server guard
    rid = await add_ready(profile, "Truck", fl)  # connect, sync and drain all still work
    assert profile.links[rid].drained == 3

    res = await profile.links[rid].mc.commands.send_advert(flood=False)
    assert res.type.name == "ERROR" and res.payload.get("reason") == "read_only"

    with pytest.raises(HTTPException) as exc:
        await radios_api.send_channel(
            radios_api.RadioSendChannel(
                channel_key=fake.hashtag_key("#test").hex().upper(), text="hello", radio_id=rid
            )
        )
    assert exc.value.status_code == 422
    assert fl.radio.transmitted == []
    assert hooks.is_transmit_route("POST", "/api/othex/radios/send/channel")
    assert hooks.is_transmit_route("POST", "/api/othex/radios/send/direct")
    assert not hooks.is_transmit_route("POST", "/api/othex/radios")  # config, not a transmit


async def test_sends_pick_a_radio_and_own_echo_shows_once(profile, test_db):
    from app.repository import ChannelRepository

    a_link = await profile.new_link(7, read_only=False)
    b_link = await profile.new_link(8, read_only=False)
    a = await add_ready(profile, "Truck", a_link)
    b = await add_ready(profile, "Base", b_link)

    # channel: explicit radio choice
    key = fake.hashtag_key("#test").hex().upper()
    assert await ChannelRepository.get_by_key(key) is not None
    msg = await radios_api.send_channel(
        radios_api.RadioSendChannel(channel_key=key, text="hello from the truck", radio_id=a)
    )
    assert msg.outgoing and msg.text == "Othex Test Radio: hello from the truck"
    assert a_link.radio.transmitted  # the fake radio logged the send
    assert b_link.radio.transmitted == []

    # the other radio hears our own transmission: still one message
    payload = fake.group_text_payload(
        fake.hashtag_key("#test"), "Othex Test Radio", "hello from the truck", msg.sender_timestamp
    )
    raw = fake.build_packet(fake.ROUTE_FLOOD, fake.PT_GRP_TXT, [], payload, 1)
    b_link.radio._rx_log(raw, 9.0, -60)

    async def heard_by_b():
        rows = (await radio_store.heard_for_messages([msg.id]))[msg.id]
        return rows if any(r["radio_id"] == b for r in rows) else False

    rows = await until(heard_by_b, 10, "echo heard by the second radio")
    assert len(await message_ids(test_db, "hello from the truck")) == 1
    assert {(r["radio_id"], r["kind"]) for r in rows} == {(a, "sent"), (b, "heard")}

    # DM: auto picks the radio with the freshest path to the contact
    gull_b = b_link.radio.chatters[0]
    b_link.radio.emit_dm(gull_b, "are you at the base?")
    in_ids = await until(lambda: message_ids(test_db, "are you at the base?"), 10, "DM on Base")

    async def via_base():
        rows = (await radio_store.heard_for_messages(in_ids))[in_ids[0]]
        return any(r["radio_id"] == b and r["kind"] == "received" for r in rows)

    await until(via_base, 10, "via tag on Base")
    dm = await radios_api.send_direct(
        radios_api.RadioSendDirect(destination=gull_b.pub.hex(), text="yes, at the base")
    )
    heard = (await radio_store.heard_for_messages([dm.id]))[dm.id]
    assert [(r["radio_id"], r["kind"]) for r in heard] == [(b, "sent")]
    assert any(t["cmd"] for t in b_link.radio.transmitted)
    # manual override still wins
    assert await profile.pick_for_dm(gull_b.pub.hex(), a) == a


# ----------------------------------------------------------------- edge cases


async def _message(mid: int):
    from app.repository import MessageRepository

    return await MessageRepository.get_by_id(mid)


async def test_own_send_heard_directly_by_another_radio_is_not_an_echo(profile, test_db):
    a_link = await profile.new_link(7, read_only=False)
    b_link = await profile.new_link(8, read_only=False)
    a = await add_ready(profile, "Truck", a_link)
    b = await add_ready(profile, "Base", b_link)
    key = fake.hashtag_key("#test")
    msg = await radios_api.send_channel(
        radios_api.RadioSendChannel(channel_key=key.hex().upper(), text="local only", radio_id=a)
    )
    payload = fake.group_text_payload(key, "Othex Test Radio", "local only", msg.sender_timestamp)
    hs = b_link.radio.path_hash_mode + 1

    # zero hops: the Base radio heard the Truck itself, not a repeater
    b_link.radio._rx_log(
        fake.build_packet(fake.ROUTE_FLOOD, fake.PT_GRP_TXT, [], payload, hs), 9, -60
    )

    async def heard_by_b():
        rows = (await radio_store.heard_for_messages([msg.id]))[msg.id]
        return [r for r in rows if r["radio_id"] == b]

    rows = await until(heard_by_b, 10, "local reception recorded")
    assert rows[0]["path_len"] == 0 and rows[0]["kind"] == "heard"
    assert (await _message(msg.id)).acked == 0  # the echo watchdog may still resend

    # the main radio's handler takes the same view
    assert await radios.primary_heard_own_send(
        fake.build_packet(fake.ROUTE_FLOOD, fake.PT_GRP_TXT, [], payload, hs), 5.0, -70
    )
    heard = (await radio_store.heard_for_messages([msg.id]))[msg.id]
    assert any(r["radio_id"] == profile.primary_id for r in heard)
    assert (await _message(msg.id)).acked == 0

    # one hop through a repeater: a real echo, counted as before
    rep = b_link.radio.repeaters[0].hash(hs)
    b_link.radio._rx_log(
        fake.build_packet(fake.ROUTE_FLOOD, fake.PT_GRP_TXT, [rep], payload, hs), 3, -80
    )

    async def echoed():
        return (await _message(msg.id)).acked >= 1

    await until(echoed, 10, "repeater echo counted")
    assert len(await message_ids(test_db, "local only")) == 1


async def test_primary_hook_inactive_without_extra_radios(profile):
    key = fake.hashtag_key("#test")
    payload = fake.group_text_payload(key, "Othex Test Radio", "anything", 1)
    raw = fake.build_packet(fake.ROUTE_FLOOD, fake.PT_GRP_TXT, [], payload, 1)
    assert profile.links == {}
    assert await radios.primary_heard_own_send(raw, 1.0, -90) is False


async def test_channel_message_without_raw_packet_is_kept(profile, test_db):
    fl = await profile.new_link(7)
    rid = await add_ready(profile, "Truck", fl)
    ra = fl.radio

    # the raw packet never reaches the server: only the firmware's decoded copy
    ra._rx_log = lambda *a, **k: None
    ra.emit_channel_message(1, ra.chatters[1], "only the firmware saw this", path=[ra.repeaters[0]])
    ids = await until(lambda: message_ids(test_db, "only the firmware saw this"), 10, "stored")
    heard = (await radio_store.heard_for_messages(ids))[ids[0]]
    assert [(r["radio_id"], r["kind"]) for r in heard] == [(rid, "heard")]
    del ra._rx_log

    # both copies arrive: one message, one heard row, no extra path for the second copy
    ra.emit_channel_message(1, ra.chatters[1], "both ways in", path=[ra.repeaters[0]])
    ids = await until(lambda: message_ids(test_db, "both ways in"), 10, "stored")
    await until(lambda: not ra.queue, 10, "firmware copy fetched")
    await asyncio.sleep(0.3)
    assert len(await message_ids(test_db, "both ways in")) == 1
    heard = (await radio_store.heard_for_messages(ids))[ids[0]]
    assert [r["radio_id"] for r in heard] == [rid]
    msg = await _message(ids[0])
    assert len(msg.paths or []) == 1


def _fake_dispatch_failing(radio, code_fail: int, slot: int | None = None):
    real = radio._dispatch

    def dispatch(code, f):
        if code == code_fail and (slot is None or (len(f) > 1 and f[1] == slot)):
            return radio._err(1)  # a failed read, not "no such slot" (2)
        return real(code, f)

    radio._dispatch = dispatch


async def test_unreadable_channel_slot_is_never_written_and_queue_stays(profile):
    fl = await profile.new_link(7, read_only=False)
    _fake_dispatch_failing(fl.radio, 31, slot=1)  # #test cannot be read
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    assert sec.slot_unknown == {1}
    assert 0 in sec.slot_by_key.values() and 1 not in sec.slot_empty
    assert sec.drain_stopped and sec.drained == 0
    assert "stay on the radio" in (sec.last_error or "")
    assert len(fl.radio.queue) == 3  # nothing consumed
    assert getattr(sec.mc, "_auto_fetch_subscription", None) is None

    # a new channel goes to a slot the radio confirmed empty, never to slot 1
    empty_before = set(sec.slot_empty)
    slot, needs_configure, _ = sec.runtime.plan_channel_send_slot("AB" * 16)
    assert needs_configure and slot in empty_before and slot != 1
    assert slot in sec.slot_unknown  # pending until the write is confirmed
    for idx in sorted(sec.slot_empty):
        sec.runtime.note_channel_slot_loaded(f"{idx:02X}" * 16, idx)
    with pytest.raises(HTTPException) as exc:
        sec.runtime.plan_channel_send_slot("CD" * 16)
    assert exc.value.status_code == 422 and "could not be read" in exc.value.detail
    # a slot whose contents are no longer known is not reused either
    sec.runtime.invalidate_cached_channel_slot(f"{min(sec.slot_by_key.values()):02X}" * 16)
    assert sec.slot_unknown


async def test_channel_slot_read_is_retried_once(profile):
    fl = await profile.new_link(7)
    real = fl.radio._dispatch
    failed: list[int] = []

    def flaky(code, f):
        if code == 31 and f[1] == 1 and not failed:
            failed.append(1)
            return fl.radio._err(1)
        return real(code, f)

    fl.radio._dispatch = flaky
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    assert failed and sec.slot_unknown == set()
    assert sec.drained == 3 and not sec.drain_stopped


async def test_drain_stops_at_a_message_it_cannot_store(profile, monkeypatch):
    real = radios.SecondaryLink._store_channel

    async def fail_second(self, payload):
        if "radio check" in payload.get("text", ""):
            return False
        return await real(self, payload)

    monkeypatch.setattr(radios.SecondaryLink, "_store_channel", fail_second)
    fl = await profile.new_link(7)
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    assert sec.drained == 1  # the first channel message only
    assert sec.drain_stopped and "could not be stored" in (sec.last_error or "")
    assert len(fl.radio.queue) == 1  # the DM after it stays on the radio
    assert getattr(sec.mc, "_auto_fetch_subscription", None) is None


class _FakeTransport:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class _FakeMC:
    """Stands in for meshcore.MeshCore in connect-failure tests."""

    instances: list[_FakeMC] = []

    def __init__(self, mode: str):
        self.mode = mode
        self.disconnected = False
        self.stopped = False
        self.transport = _FakeTransport()
        self.connection_manager = type("CM", (), {})()
        self.connection_manager.connection = type("CX", (), {})()
        self.connection_manager.connection.transport = self.transport
        self.commands = type("Cmds", (), {})()
        _FakeMC.instances.append(self)

    async def connect(self):
        if self.mode == "raise":
            raise ConnectionError("refused")
        if self.mode == "none":
            return None
        await asyncio.sleep(3600)  # hangs: timeout or cancel

    async def disconnect(self):
        self.disconnected = True

    def stop(self):
        self.stopped = True

    async def stop_auto_message_fetching(self):
        return None


@pytest.mark.parametrize("mode", ["raise", "none", "hang"])
async def test_failed_connect_always_closes_the_instance(profile, monkeypatch, mode):
    _FakeMC.instances = []
    monkeypatch.setattr(radios, "CONNECT_TIMEOUT", 0.2)
    monkeypatch.setattr(radios.SecondaryLink, "_build", lambda self: _FakeMC(mode))
    row = await radio_store.add_radio("Ghost", "tcp", "192.0.2.50", 5000, True)
    link = radios.SecondaryLink(profile, row)
    link.start()
    await until(lambda: len(_FakeMC.instances) >= 2, 10, "two attempts")
    await link.stop()
    assert link.mc is None
    for mc in _FakeMC.instances:
        assert mc.stopped and mc.transport.closed
        assert mc.disconnected
    assert link.last_error


async def test_cancel_during_connect_closes_the_instance(profile, monkeypatch):
    _FakeMC.instances = []
    monkeypatch.setattr(radios.SecondaryLink, "_build", lambda self: _FakeMC("hang"))
    row = await radio_store.add_radio("Ghost", "tcp", "192.0.2.51", 5000, True)
    link = radios.SecondaryLink(profile, row)
    link.start()
    await until(lambda: _FakeMC.instances, 5, "connecting")
    await asyncio.sleep(0.05)
    await link.stop()
    (mc,) = _FakeMC.instances
    assert mc.disconnected and mc.stopped and mc.transport.closed


async def test_routes_follow_resets_and_path_updates(profile):
    fl = await profile.new_link(7, read_only=False)
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    gull = fl.radio.chatters[0]
    route = await radio_store.get_radio_contact(rid, gull.pub.hex())
    assert route["out_path_len"] >= 0

    # the radio fell back to flood and says so
    fl.radio.contacts[gull.pub]["out_path_len"] = 0xFF
    fl.radio.push(bytes([0x81]) + gull.pub)

    async def flood():
        r = await radio_store.get_radio_contact(rid, gull.pub.hex())
        return r["out_path_len"] == -1 and r["out_path"] is None

    await until(flood, 10, "route reset stored")

    # a new route learned on the radio
    rep = fl.radio.repeaters[0]
    fl.radio.contacts[gull.pub]["out_path_len"] = 1
    fl.radio.contacts[gull.pub]["out_path"] = rep.hash(1)
    fl.radio.push(bytes([0x81]) + gull.pub)

    async def learned():
        r = await radio_store.get_radio_contact(rid, gull.pub.hex())
        return r["out_path_len"] == 1 and r["out_path"] == rep.hash(1).hex().lower()

    await until(learned, 10, "new route stored")

    # a complete snapshot without the contact drops its route
    del fl.radio.contacts[gull.pub]
    async with sec.op_lock:
        await sec._sync_contacts()
    r = await radio_store.get_radio_contact(rid, gull.pub.hex())
    assert r["out_path_len"] == -1


async def test_reset_path_on_a_secondary_forgets_the_stored_route(profile):
    from meshcore.events import Event, EventType

    row = await radio_store.add_radio("Ghost", "tcp", "192.0.2.52", 5000, False)
    link = radios.SecondaryLink(profile, row)
    key = "ab" * 32
    await radio_store.upsert_radio_contact_route(row["id"], key, "aa", 1, 0, 1)

    class Cmds:
        async def reset_path(self, k):
            return Event(EventType.OK, {})

    mc = type("MC", (), {})()
    mc.commands = Cmds()
    link._wrap_reset_path(mc)
    res = await mc.commands.reset_path(key)
    assert res.type == EventType.OK
    assert (await radio_store.get_radio_contact(row["id"], key))["out_path_len"] == -1


async def test_secondary_reports_hash_mode_and_gets_the_flood_scope(profile):
    fl = await profile.new_link(7, read_only=False)
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    assert sec.runtime.path_hash_mode_supported is True
    assert sec.runtime.path_hash_mode == fl.radio.path_hash_mode
    scope_names = {k for k, v in fake.CMD.items() if v == 54} | {"54"}
    assert any(e["cmd"] in scope_names for e in fl.radio.changed)


async def test_read_only_secondary_does_not_set_the_flood_scope(profile, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "radio_read_only", True)
    readonly.install_command_guard()
    fl = await profile.new_link(7, read_only=False)
    await add_ready(profile, "Truck", fl)
    assert fl.radio.changed == []


async def test_primary_firmware_dm_gets_its_via_row(profile, test_db):
    from types import SimpleNamespace

    from app.event_handlers import on_contact_message
    from app.models import ContactUpsert
    from app.repository import ContactRepository

    key = "c3" * 32
    await ContactRepository.upsert(ContactUpsert.from_radio_dict(key, {"adv_name": "Heron"}))
    await on_contact_message(
        SimpleNamespace(
            payload={
                "public_key": key,
                "text": "to the main radio",
                "sender_timestamp": 1234,
                "txt_type": 0,
                "path_len": 1,
            }
        )
    )
    ids = await message_ids(test_db, "to the main radio")
    heard = (await radio_store.heard_for_messages(ids))[ids[0]]
    assert [(r["radio_id"], r["kind"]) for r in heard] == [(profile.primary_id, "received")]


async def test_room_duplicate_lookup_keeps_the_author_apart(profile, test_db):
    room = "d4" * 32
    async with test_db.tx() as conn:
        for author in ("aa" * 32, "bb" * 32):
            await conn.execute(
                "INSERT INTO messages (type, conversation_key, text, sender_timestamp, "
                "received_at, outgoing, sender_key) VALUES ('PRIV', ?, 'same words', 99, 99, 0, ?)",
                (room, author),
            )
    first = await radio_store.find_incoming_dm(room, "same words", 99, "aa" * 32)
    second = await radio_store.find_incoming_dm(room, "same words", 99, "bb" * 32)
    assert first and second and first != second


async def test_resend_goes_through_the_radio_that_sent(profile, test_db):
    a_link = await profile.new_link(7, read_only=False)
    b_link = await profile.new_link(8, read_only=False)
    a = await add_ready(profile, "Truck", a_link)
    await add_ready(profile, "Base", b_link)
    key = fake.hashtag_key("#test").hex().upper()
    msg = await radios_api.send_channel(
        radios_api.RadioSendChannel(channel_key=key, text="say again", radio_id=a)
    )
    sent_a = len(a_link.radio.transmitted)
    res = await radios_api.resend_channel(msg.id, new_timestamp=False)
    assert res.message_id == msg.id
    res2 = await radios_api.resend_channel(msg.id, new_timestamp=True)
    assert res2.message_id != msg.id and res2.message.text == msg.text  # no double prefix
    assert len(a_link.radio.transmitted) == sent_a + 2
    assert b_link.radio.transmitted == []
    heard = (await radio_store.heard_for_messages([res2.message_id]))[res2.message_id]
    assert [(r["radio_id"], r["kind"]) for r in heard] == [(a, "sent")]
    assert hooks.is_transmit_route("POST", f"/api/othex/radios/send/resend/{msg.id}")


async def test_secondary_on_the_main_radio_connection_is_not_started(test_db, monkeypatch):
    monkeypatch.setattr(radio_store, "db", test_db)
    monkeypatch.setattr(radios, "primary_connection", lambda: ("tcp", "127.0.0.1", 5999))
    await radio_store.ensure_schema()
    row = await radio_store.add_radio("Old truck", "tcp", "127.0.0.1", 5999, True)
    mgr = radios.ProfileRadios()
    monkeypatch.setattr(radios, "manager", mgr)
    await mgr.start()
    try:
        link = mgr.links[row["id"]]
        assert link._task is None
        status = await mgr.status_of(row["id"])
        assert status["online"] is False and status["last_error"] == radios.SAME_AS_PRIMARY
    finally:
        await mgr.stop()


async def test_the_port_found_for_the_main_radio_is_taken(profile, monkeypatch, tmp_path):
    """No port is set for the main radio: the one it was found on is its connection."""
    from app.radio import radio_manager

    port, by_id = tmp_path / "ttyX0", tmp_path / "by-id"
    port.touch()
    try:
        by_id.symlink_to(port)  # what /dev/serial/by-id has
    except OSError:  # Windows without the right to make links
        by_id = port
    monkeypatch.setattr(radios, "primary_connection", lambda: ("serial", None, None))
    await radio_store.ensure_primary("serial", None, None)
    old = await radio_store.add_radio("Bench", "serial", str(by_id), None, False)
    monkeypatch.setattr(radio_manager, "othex_serial_port", str(port))
    monkeypatch.setattr(radio_manager, "_meshcore", object())
    async with api_client() as client:
        new = {"label": "Truck", "transport": "serial", "address": str(by_id)}
        res = await client.post("/api/othex/radios", json=new)
        assert res.status_code == 409 and "already in the list" in res.json()["detail"]
        res = await client.patch(f"/api/othex/radios/{old['id']}", json={"enabled": True})
        assert res.status_code == 409
    status = await profile.update(old["id"], enabled=True)
    assert status["last_error"] == radios.SAME_AS_PRIMARY
    assert profile.links[old["id"]]._task is None


async def test_an_address_with_control_characters(profile):
    from app.radio import same_serial_port

    async with api_client() as client:
        for address in ("/dev/ttyX1\0", "/dev/tty\nX1", "\n/dev/ttyX1", "/dev/ttyX1\t"):
            new = {"label": "Truck", "transport": "serial", "address": address}
            assert (await client.post("/api/othex/radios", json=new)).status_code == 422
    assert not same_serial_port("/dev/ttyX1\0", "/dev/ttyX1")  # one stored before that check


async def test_the_ports_of_the_other_radios(profile):
    await radio_store.ensure_primary("serial", "/dev/ttyX0", None)
    await radio_store.add_radio("Truck", "serial", "/dev/ttyX1", None, True)
    await radio_store.add_radio("Bench", "serial", "/dev/ttyX2", None, False)  # switched off
    await radio_store.add_radio("Hill", "tcp", "192.0.2.7", 5000, True)
    assert await radios.other_serial_ports() == ["/dev/ttyX1"]


async def _search_ports(monkeypatch, responds):
    """The main radio is looked for on /dev/ttyX0 and /dev/ttyX1; ``responds`` tries one."""
    from app import radio

    monkeypatch.setattr(radio.settings, "serial_port", "")
    monkeypatch.setattr(radio, "detect_serial_devices", lambda: ["/dev/ttyX0", "/dev/ttyX1"])
    monkeypatch.setattr(radio, "test_serial_device", responds)
    monkeypatch.setattr(radio.radio_manager, "_meshcore", None)
    monkeypatch.setattr(radio.radio_manager, "othex_serial_port", None)
    monkeypatch.setattr(radios, "primary_connection", lambda: ("serial", None, None))
    await radio_store.ensure_primary("serial", None, None)
    await radio.radio_manager._connect_serial()


async def test_a_radio_added_while_the_main_one_is_searched(profile, monkeypatch):
    """Its port is not opened, and the one that is being tried cannot be added."""
    from app.radio import radio_manager

    tried, answers = [], []

    async def responds(port, _baudrate):
        tried.append(port)
        async with api_client() as client:
            for address in ("/dev/ttyX0", "/dev/ttyX1"):
                new = {"label": f"On {address}", "transport": "serial", "address": address}
                answers.append(await client.post("/api/othex/radios", json=new))
        return False

    with pytest.raises(RuntimeError, match=r"Not tried, in My radios: /dev/ttyX1\."):
        await _search_ports(monkeypatch, responds)
    assert tried == ["/dev/ttyX0"]
    assert [r.status_code for r in answers] == [409, 200]
    assert "looking for the main radio" in answers[0].json()["detail"]
    assert radio_manager.othex_serial_port is None  # it can be added now
    async with api_client() as client:
        new = {"label": "Truck", "transport": "serial", "address": "/dev/ttyX0"}
        assert (await client.post("/api/othex/radios", json=new)).status_code == 200


async def test_a_found_port_stays_taken_until_it_is_open(profile, monkeypatch):
    from app import radio

    answers = []

    async def responds(_port, _baudrate):
        return True

    async def create(**_kwargs):
        async with api_client() as client:
            new = {"label": "Truck", "transport": "serial", "address": "/dev/ttyX0"}
            answers.append((await client.post("/api/othex/radios", json=new)).status_code)
        raise OSError("gone")

    monkeypatch.setattr(radio.MeshCore, "create_serial", create)
    with pytest.raises(OSError, match="gone"):
        await _search_ports(monkeypatch, responds)
    assert answers == [409]
    assert radio.radio_manager.othex_serial_port is None


async def test_a_found_port_is_free_again_when_no_radio_answers(profile, monkeypatch):
    from app import radio

    async def responds(_port, _baudrate):
        return True

    monkeypatch.setattr(radio.MeshCore, "create_serial", AsyncMock(return_value=None))
    monkeypatch.setattr(radio.radio_manager, "_last_connected", False)
    with pytest.raises(radio.RadioSilentError):
        await _search_ports(monkeypatch, responds)
    assert radio.radio_manager.othex_serial_port is None
    assert not radio.radio_manager._last_connected and not radios.main_radio_is_searched()


async def test_no_port_is_tried_when_the_other_radios_are_not_known(profile, monkeypatch):
    tried = []

    async def responds(port, _baudrate):
        tried.append(port)
        return True

    async def broken():
        raise OSError("disk")

    monkeypatch.setattr(radio_store, "list_radios", broken)
    with pytest.raises(RuntimeError, match="My radios could not be read"):
        await _search_ports(monkeypatch, responds)
    assert tried == []


async def test_heard_rows_keep_hop_count_and_migrate(profile, test_db):
    async with test_db.tx() as conn:
        await conn.execute("DROP TABLE othex_message_heard")
        await conn.execute(
            "CREATE TABLE othex_message_heard (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "message_id INTEGER NOT NULL, radio_id INTEGER NOT NULL, "
            "kind TEXT NOT NULL DEFAULT 'heard', path TEXT NOT NULL DEFAULT '', path_len INTEGER, "
            "snr REAL, rssi INTEGER, heard_at INTEGER NOT NULL, "
            "UNIQUE (message_id, radio_id, kind, path))"
        )
        await conn.execute(
            "INSERT INTO othex_message_heard (message_id, radio_id, kind, path, path_len, heard_at) "
            "VALUES (5, 1, 'heard', 'aabb', 1, 1)"
        )
    await radio_store.ensure_schema()
    await radio_store.ensure_schema()  # idempotent
    rows = (await radio_store.heard_for_messages([5]))[5]
    assert [(r["path"], r["path_len"]) for r in rows] == [("aabb", 1)]
    # same bytes read as two one-byte hops: a different path
    await radio_store.record_heard(5, 1, "heard", path="aabb", path_len=2, heard_at=2)
    await radio_store.record_heard(5, 1, "heard", path="aabb", path_len=2, heard_at=3)
    rows = (await radio_store.heard_for_messages([5]))[5]
    assert sorted(r["path_len"] for r in rows) == [1, 2]


class _FakeSerial:
    opened: list[tuple[bool, bool]] = []

    def __init__(self):
        self.port = None
        self.baudrate = None
        self.dtr = True
        self.rts = True

    def open(self):
        _FakeSerial.opened.append((self.dtr, self.rts))

    def close(self):
        pass


async def test_read_only_serial_open_keeps_reset_lines_low(monkeypatch):
    import serial
    import serial_asyncio_fast
    from meshcore.serial_cx import SerialConnection

    from app.config import settings

    _FakeSerial.opened = []
    monkeypatch.setattr(serial, "Serial", _FakeSerial)

    async def fake_connection_for_serial(loop, factory, ser):
        proto = factory()
        proto.connection_made(_FakeTransport())
        return None, proto

    monkeypatch.setattr(serial_asyncio_fast, "connection_for_serial", fake_connection_for_serial)
    monkeypatch.setattr(SerialConnection, "connect", SerialConnection.connect)  # restored after
    monkeypatch.setattr(radios, "_serial_guard_installed", False)
    radios.install_serial_no_reset()
    radios.install_serial_no_reset()  # idempotent

    monkeypatch.setattr(settings, "radio_read_only", True)
    cx = SerialConnection("/dev/ttyFAKE0", 115200)
    assert await cx.connect(timeout=1) == "/dev/ttyFAKE0"
    assert _FakeSerial.opened == [(False, False)]  # both lines low BEFORE open()

    with pytest.raises(ConnectionError, match="radio link for serial"):
        await SerialConnection("socket://192.0.2.1:5000", 115200).connect(timeout=1)


# ------------------------------------------------- more edge cases


def test_slot_state_needs_the_full_empty_form():
    zero, key = bytes(16), b"\x01" * 16
    assert radios._slot_state({"channel_name": "", "channel_secret": zero}) == "empty"
    assert radios._slot_state({"channel_name": "#x", "channel_secret": key}) == "occupied"
    assert radios._slot_state({"channel_name": "", "channel_secret": key}) == "occupied"
    assert radios._slot_state({"channel_name": "", "channel_secret": b"\x01" * 5}) == "unknown"
    assert radios._slot_state({"channel_name": "#x", "channel_secret": zero}) == "unknown"
    assert radios._slot_state({"channel_name": "", "channel_secret": bytes(15)}) == "unknown"
    assert radios._slot_state({"channel_name": None, "channel_secret": zero}) == "unknown"
    assert radios._slot_state({}) == "unknown"


async def test_answer_for_another_slot_or_half_empty_slot_is_unknown(profile):
    fl = await profile.new_link(7)
    real = fl.radio._dispatch

    def odd(code, f):
        if code == 31 and f[1] == 4:  # a late answer for slot 5
            return [bytes([18, 5]) + bytes(32) + bytes(16)]
        if code == 31 and f[1] == 6:  # a name but no secret: not the empty form
            return [bytes([18, 6]) + b"odd".ljust(32, b"\0") + bytes(16)]
        return real(code, f)

    fl.radio._dispatch = odd
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    assert sec.slot_unknown == {4, 6}
    assert sec.slot_empty == {5, 7}
    assert sec.drain_stopped and len(fl.radio.queue) == 3
    slot, _, _ = sec.runtime.plan_channel_send_slot("AB" * 16)
    assert slot == 5


async def test_a_key_without_a_name_is_a_channel(profile):
    from app.repository import ChannelRepository

    fl = await profile.new_link(7)
    real = fl.radio._dispatch

    def nameless(code, f):
        if code == 31 and f[1] == 6:
            return [bytes([18, 6]) + bytes(32) + b"\x07" * 16]
        return real(code, f)

    fl.radio._dispatch = nameless
    sec = profile.links[await add_ready(profile, "Truck", fl)]
    assert sec.slot_by_key["07" * 16] == 6 and not sec.slot_unknown
    assert not sec.drain_stopped and fl.radio.queue == []  # its queue is read
    assert (await ChannelRepository.get_by_key("07" * 16)).name == "Unnamed 0707"


async def _cleared_as_main_radio(fl: FakeLink, slots: dict[int, str]) -> SimpleNamespace:
    """The radio was the main one: its slots were cleared with messages left in the queue."""
    from app.othex import channel_slots
    from app.repository import ChannelRepository

    was = SimpleNamespace(self_info={"public_key": fl.radio.pub.hex()})
    for idx, key in slots.items():
        await ChannelRepository.upsert(key=key, name=f"Crew {idx}")
        fl.radio._queue_channel(idx, -20, "Heron 2", f"for slot {idx}", 1300 + idx, [])
    await channel_slots.save(was, slots)
    return was


async def _filed(text: str) -> list[str]:
    from app.repository import MessageRepository

    rows = await MessageRepository.get_all(msg_type="CHAN")
    return [m.conversation_key for m in rows if m.text == text]


async def _kept_aside() -> list[tuple[int, str]]:
    from app.othex import channel_slots

    async with channel_slots._db().readonly() as conn:
        async with conn.execute("SELECT slot, text FROM othex_unplaced ORDER BY id") as cur:
            return [(r[0], r[1]) for r in await cur.fetchall()]


async def test_a_radio_that_was_the_main_one_mixes_no_queued_channels(profile):
    crew, club, now_there = "A7" * 16, "B8" * 16, "C9" * 16
    fl = await profile.new_link(7)
    await _cleared_as_main_radio(fl, {5: crew, 6: club})
    real = fl.radio._dispatch

    def loaded_since(code, f):  # another app gave slot 6 to a channel of its own
        if code == 31 and f[1] == 6:
            return [bytes([18, 6]) + b"theirs".ljust(32, b"\0") + bytes.fromhex(now_there)]
        return real(code, f)

    fl.radio._dispatch = loaded_since
    sec = profile.links[await add_ready(profile, "Truck", fl)]
    assert not sec.drain_stopped and sec.drained == 5 and fl.radio.queue == []
    # empty, or from either of two channels: in none, and kept
    assert await _filed("Heron 2: for slot 5") == await _filed("Heron 2: for slot 6") == []
    assert await _kept_aside() == [(5, "Heron 2: for slot 5"), (6, "Heron 2: for slot 6")]
    # read out: the slot is free for a send again, after the others
    assert sec.slots_held == {}
    taken = [sec.runtime.plan_channel_send_slot(f"{i:02X}" * 16)[0] for i in range(1, 4)]
    assert taken == [4, 7, 5]


async def test_an_extra_radio_leaves_the_slots_saved_for_the_main_one(profile):
    """Both have one identity, and the main one still has messages in its queue."""
    from app.othex import channel_slots

    crew = "A7" * 16
    fl = await profile.new_link(7)
    main = await _cleared_as_main_radio(fl, {5: crew})
    waiting, fl.radio.queue = fl.radio.queue, []
    sec = profile.links[await add_ready(profile, "Truck", fl)]
    assert not sec.drain_stopped and sec.slots_held == {} and sec.slots_before == {}
    assert await channel_slots.load(main) == {5: crew}
    # later the main radio is moved to this very connection, its slot given to another
    # channel by an app of its own
    theirs = bytes([18, 5]) + b"theirs".ljust(32, b"\0") + bytes.fromhex("C9" * 16)
    real, fl.radio.queue, before = fl.radio._dispatch, waiting, sec.mc
    fl.radio._dispatch = lambda code, f: [theirs] if code == 31 and f[1] == 5 else real(code, f)
    before.connection_manager.connection.transport.abort()
    await until(lambda: sec.mc is not before and sec.ready, 15, "the next connection")
    assert fl.radio.queue == [] and await _filed("Heron 2: for slot 5") == []
    assert await _kept_aside() == [(5, "Heron 2: for slot 5")]


async def _raw_told(key: str, text: str, sent: int) -> None:
    """The raw packet of a message was heard and stored in its channel."""
    from app.repository import MessageRepository, RawPacketRepository

    packet, _ = await RawPacketRepository.create(text.encode(), sent)
    message = await MessageRepository.create(
        msg_type="CHAN", text=text, conversation_key=key, sender_timestamp=sent, received_at=sent
    )
    assert message is not None
    await RawPacketRepository.mark_decrypted(packet, message)


@pytest.mark.parametrize("raw_told", [False, True])
@pytest.mark.parametrize("saved", ["before", "after", "never"])
async def test_a_message_of_a_slot_used_and_cleared_mixes_no_channels(
    profile, monkeypatch, saved, raw_told
):
    """A private channel is put on an extra radio and cleared again; its last message is
    still in the queue when the link drops. The slot may be saved for Public."""
    from app.channel_constants import PUBLIC_CHANNEL_KEY
    from app.config import settings
    from app.othex import channel_slots, readonly
    from tests.othex import test_chanradio as ch

    monkeypatch.setattr(settings, "othex_protect_radio", True)
    monkeypatch.setattr(settings, "radio_read_only", False)
    readonly.install_command_guard()
    private, text = "C9" * 16, "Heron 2: private"
    fl = await profile.new_link(7, read_only=False)
    main = SimpleNamespace(self_info={"public_key": fl.radio.pub.hex()})
    if saved == "before":
        await channel_slots.save(main, {5: PUBLIC_CHANNEL_KEY})
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    assert await channel_slots.in_doubt(main) is (saved == "before")
    await ch.add_channel("Crew", private)
    await ch.add_channel("Public", PUBLIC_CHANNEL_KEY)
    fl.radio.channels[4] = fake.Channel("x", bytes([1] * 16))
    async with ch.client() as client:
        slot = (await ch.plan(client, private, rid)).json()["slot"]
        fl.radio.channels[4] = None
        assert slot == 5 and (await ch.put(client, private, 5, rid)).status_code == 200
        assert (await ch.clear(client, private, 5, rid)).status_code == 200
    if saved == "after":  # by another radio with this identity
        await channel_slots.save(main, {5: PUBLIC_CHANNEL_KEY})
    if raw_told:
        await _raw_told(private, text, 1400)
    fl.radio._queue_channel(5, -20, "Heron 2", "private", 1400, [])
    fl.radio._queue_channel(0, -20, "Heron 2", "goes on", 1401, [])
    # connected anew, also under a new row
    if saved == "after":
        await profile.remove(rid)
        sec = profile.links[await add_ready(profile, "Truck again", fl)]
    else:
        before = sec.mc
        before.connection_manager.connection.transport.abort()
        await until(lambda: sec.mc is not before and sec.ready, 15, "the next connection")
    assert fl.radio.queue == [] and not sec.drain_stopped
    assert len(await _filed("Heron 2: goes on")) == 1
    assert await _filed(text) == ([private] if raw_told else [])
    if not raw_told:
        assert await _kept_aside() == [(5, text)]


@pytest.mark.parametrize("raw_told", [False, True])
async def test_the_main_radio_doubts_a_slot_it_had_as_an_extra_one(profile, monkeypatch, raw_told):
    from app import radio_sync
    from app.channel_constants import PUBLIC_CHANNEL_KEY
    from app.config import settings
    from app.othex import channel_slots
    from app.othex.queue_tap import open_tap
    from app.radio import radio_manager

    text = "Heron 2: private"
    mc = MagicMock(self_info={"public_key": "ab" * 32})
    await channel_slots.save(mc, {5: PUBLIC_CHANNEL_KEY})
    await channel_slots.note_extra(mc)  # connected as an extra radio in between
    if raw_told:
        await radio_sync.ChannelRepository.upsert(key="C9" * 16, name="Crew")
        await _raw_told("C9" * 16, text, 1400)
    monkeypatch.setattr(radio_manager, "_meshcore", mc)
    monkeypatch.setattr(settings, "othex_protect_radio", False)
    monkeypatch.setattr(settings, "radio_read_only", False)
    tap = open_tap(mc)
    await radio_sync._othex_recall(mc, tap)
    radio_sync._othex_note_slot(mc, tap, 5, "empty", None)
    # no send gives it to Public either: the next connect would take it for that
    assert radio_manager.plan_channel_send_slot(PUBLIC_CHANNEL_KEY)[0] != 5
    placed = await radio_sync._othex_place_queued(mc, tap, 5, text, 1400)
    assert placed == (None, None, True)
    if not raw_told:
        assert await _kept_aside() == [(5, text)]
    tap.close()
    await channel_slots.forget(mc)  # read out: what is saved from now on counts
    await channel_slots.save(mc, {5: PUBLIC_CHANNEL_KEY})
    assert not await channel_slots.in_doubt(mc)


@pytest.mark.parametrize("told", [None, "A7" * 16])
@pytest.mark.parametrize("how", ["late", "reconnect", "halted", "moved"])
async def test_a_send_never_gives_its_channel_to_an_older_message(profile, monkeypatch, how, told):
    """Slot 5 is empty at the connect, but a message in the queue names it: it is from a
    channel nobody knows any more, not from the one a send loads there meanwhile."""
    from app import radio_sync
    from app.config import settings
    from app.othex import channel_slots, queue_tap
    from app.repository import ChannelRepository

    monkeypatch.setattr(settings, "othex_protect_radio", False)
    monkeypatch.setattr(settings, "radio_read_only", False)
    monkeypatch.setattr(queue_tap, "REPLY_TIMEOUT", 0.05)
    monkeypatch.setattr(queue_tap, "LATE_REPLY", 0.05)
    monkeypatch.setattr(queue_tap, "FINISH_DELAY", 0.4)
    club, text = "D4" * 16, "Heron 2: for the crew only"
    await ChannelRepository.upsert(key=club, name="Club")
    if told:
        await ChannelRepository.upsert(key=told, name="Crew")
        await _raw_told(told, text, 1400)
    fl = await profile.new_link(7)
    fl.radio.queue = []
    fl.radio._queue_channel(5, -20, "Heron 2", "for the crew only", 1400, [])
    real, state = fl.radio._dispatch, {"silent": True, "loaded": False}

    def odd(code, f):
        if code == 10 and state["silent"]:
            return []
        if code == 31 and f[1] == 4 and how == "halted" and state["silent"]:
            return [bytes([1, 2])]  # one slot not read: the queue is left alone
        if code == 31 and f[1] == 5 and state["loaded"]:
            name = b"Club".ljust(32, b"\0")
            return [bytes([18, 5]) + name + bytes.fromhex(club)]
        return real(code, f)

    fl.radio._dispatch = odd
    if how == "halted":
        monkeypatch.setattr(radios.SecondaryLink, "_read_slot", _never_reads(4, state))
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    assert sec.queue_unread and sec.drain_stopped is (how == "halted")
    async with sec.op_lock:
        sec.slot_empty -= {4, 7}  # so the send takes the one the message names
        await radio_sync.othex_slots_before_send(sec.runtime, sec.mc, club)
        assert sec.runtime.plan_channel_send_slot(club) == (5, True, None)
        sec.runtime.note_channel_slot_loaded(club, 5)
        state["loaded"] = True
    assert await channel_slots.filled(sec.mc) == {5}
    before = sec.mc
    if how == "moved":  # it is the main radio now
        await profile.remove(rid)
        main = MagicMock(self_info=before.self_info, spec=["self_info", "subscribe"])
        assert await channel_slots.filled(main) == {5}
        return
    state["silent"] = False
    if how != "late":
        before.connection_manager.connection.transport.abort()
        await until(lambda: sec.mc is not before and sec.ready, 15, "the next connection")
    await until(lambda: not fl.radio.queue and not sec.queue_unread, 10, "the queue")
    assert await _filed(text) == ([told] if told else [])
    if not told:
        assert await _kept_aside() == [(5, text)]
    assert await channel_slots.filled(sec.mc) == set() == sec.slots_filled


async def test_a_radio_pointed_at_another_ones_address_starts_over(profile, monkeypatch):
    """Two radios with one identity. One has read out its queue; pointed at the other, it
    meets a queue nobody read, with slot 5 given to a channel meanwhile."""
    from app import radio_sync
    from app.config import settings
    from app.othex import channel_slots, queue_tap
    from app.repository import ChannelRepository

    monkeypatch.setattr(settings, "othex_protect_radio", False)
    monkeypatch.setattr(settings, "radio_read_only", False)
    monkeypatch.setattr(queue_tap, "REPLY_TIMEOUT", 0.05)
    monkeypatch.setattr(queue_tap, "LATE_REPLY", 0.05)
    club, text = "D4" * 16, "Heron 2: for the crew only"
    await ChannelRepository.upsert(key=club, name="Club")
    a, b = await profile.new_link(7), await profile.new_link(7)
    a.radio.queue = []
    b.radio.queue = []
    a.radio._queue_channel(5, -20, "Heron 2", "for the crew only", 1400, [])
    real, state = a.radio._dispatch, {"silent": True, "loaded": False}

    def odd(code, f):
        if code == 10 and state["silent"]:
            return []
        if code == 31 and f[1] == 5 and state["loaded"]:
            name = b"Club".ljust(32, b"\0")
            return [bytes([18, 5]) + name + bytes.fromhex(club)]
        return real(code, f)

    a.radio._dispatch = odd
    first = await add_ready(profile, "Truck", a)
    sec = profile.links[first]
    async with sec.op_lock:
        sec.slot_empty -= {4, 7}
        await radio_sync.othex_slots_before_send(sec.runtime, sec.mc, club)
        assert sec.runtime.plan_channel_send_slot(club) == (5, True, None)
        sec.runtime.note_channel_slot_loaded(club, 5)
        state["loaded"] = True
    second = await add_ready(profile, "Desk", b)
    assert profile.links[second].mc.self_info["public_key"] == sec.mc.self_info["public_key"]
    assert await channel_slots.filled(profile.links[second].mc) == set()  # read out
    await profile.remove(first)
    state["silent"] = False
    await profile.update(second, port=a.port)
    link = profile.links[second]
    await until(lambda: link.ready and not link.queue_unread, 15, "the other radio")
    assert not a.radio.queue and await _filed(text) == []
    assert await _kept_aside() == [(5, text)]
    assert await channel_slots.filled(link.mc) == set()


def _never_reads(slot: int, state: dict):
    real = radios.SecondaryLink._read_slot

    async def read(self, idx):
        if idx == slot and state["silent"]:
            return "unknown", None
        return await real(self, idx)

    return read


async def test_an_extra_radio_reads_nothing_before_its_slots_are_in_doubt(profile, monkeypatch):
    from app.othex import channel_slots

    note = AsyncMock(side_effect=[OSError("full"), None])
    monkeypatch.setattr(channel_slots, "note_extra", note)
    fl = await profile.new_link(7)
    await _cleared_as_main_radio(fl, {5: "A7" * 16})
    await add_ready(profile, "Truck", fl)  # the connect is tried again
    assert note.await_count == 2 and fl.radio.queue == []
    assert await _kept_aside() == [(5, "Heron 2: for slot 5")]


async def test_text_alone_does_not_tell_the_channel(profile):
    from app.othex import channel_slots
    from app.repository import ChannelRepository, MessageRepository

    await ChannelRepository.upsert(key="A7" * 16, name="Crew")
    await MessageRepository.create(
        msg_type="CHAN",
        text="Rowan: hi",
        conversation_key="A7" * 16,
        sender_timestamp=9,
        received_at=9,
    )
    assert await channel_slots.stored_under("Rowan: hi", 9) is None  # no raw packet
    await _raw_told("A7" * 16, "Rowan: hello", 9)
    assert await channel_slots.stored_under("Rowan: hello", 9) == "A7" * 16
    assert await channel_slots.stored_under("Rowan: hello", 8) is None


async def test_a_moved_radio_whose_slot_went_to_another_channel_mixes_none(profile):
    """The main radio, connected as an extra one before the main connection is up."""
    from app.othex import channel_slots

    crew, public = "A7" * 16, "C9" * 16
    fl = await profile.new_link(7)
    main = await _cleared_as_main_radio(fl, {6: crew})
    real = fl.radio._dispatch
    fl.radio._dispatch = lambda code, f: (
        [bytes([18, 6]) + b"theirs".ljust(32, b"\0") + bytes.fromhex(public)]
        if code == 31 and f[1] == 6
        else real(code, f)
    )
    sec = profile.links[await add_ready(profile, "Truck", fl)]
    assert fl.radio.queue == [] and not sec.drain_stopped
    assert await _filed("Heron 2: for slot 6") == []
    assert await _kept_aside() == [(6, "Heron 2: for slot 6")]
    assert await channel_slots.load(main) == {6: crew}


@pytest.mark.parametrize("denied", [0, 1, 2, 3, 4])
async def test_a_slot_that_answers_late_is_compared_with_what_it_held(profile, denied):
    """Denied at the connect, and with another channel once its message is read."""
    crew, now_there = "A7" * 16, "C9" * 16
    fl = await profile.new_link(7)
    await _cleared_as_main_radio(fl, {6: crew})
    real, left = fl.radio._dispatch, [denied]

    def odd(code, f):
        if code == 31 and f[1] == 6:
            if left[0]:
                left[0] -= 1
                return [bytes([1, 2])]
            return [bytes([18, 6]) + b"theirs".ljust(32, b"\0") + bytes.fromhex(now_there)]
        return real(code, f)

    fl.radio._dispatch = odd
    profile.links[await add_ready(profile, "Truck", fl)]
    assert await _filed("Heron 2: for slot 6") == []


@pytest.mark.parametrize("after", [None, 0.01, 0.4])
async def test_an_extra_radio_stores_the_message_that_comes_in_as_it_is_let_go(profile, after):
    from app.othex.queue_tap import open_tap
    from app.othex.teardown import asks_of

    fl = await profile.new_link(7)
    link = profile.links[await add_ready(profile, "Truck", fl)]
    idx, key = next(iter(link.key_by_slot.items()))
    open_tap(link.mc, {idx: key})
    asks_of(link.mc.dispatcher).note()  # asked for, not answered yet
    sent = bytes([0x08, idx, 0xFF, 0]) + (1303).to_bytes(4, "little") + b"Heron: parting"
    frame = b"\x3e" + len(sent).to_bytes(2, "little") + sent
    cx = link.mc.connection_manager.connection
    if after is None:
        cx.handle_rx(frame)
    else:
        asyncio.get_running_loop().call_later(after, cx.handle_rx, frame)
    await asyncio.wait_for(link.stop(), 4)
    assert len(await _filed("Heron: parting")) == 1


async def test_an_extra_radio_let_go_in_its_first_read_stores_the_message(profile):
    fl = await profile.new_link(7)
    real, asked = fl.radio._dispatch, []

    def slow(code, f):
        mcs = [sec.mc for sec in profile.links.values()]
        if code == 10 and any(getattr(mc, "_auto_fetch_running", False) for mc in mcs):
            if not asked:
                fl.radio._queue_channel(0, -20, "Heron", "parting", 1303, [])
                sent = fl.radio.queue.pop()
                asyncio.get_running_loop().call_later(0.4, fl.radio.push, sent)
            asked.append(code)
            return []
        return real(code, f)

    fl.radio._dispatch = slow
    rid = (await profile.add("Truck", "tcp", "127.0.0.1", fl.port))["id"]
    await until(lambda: asked, 15, "the first read")
    await asyncio.wait_for(profile.links[rid].stop(), 6)
    assert len(await _filed("Heron: parting")) == 1


async def test_an_extra_radio_let_go_before_a_slot_was_read_keeps_its_message_aside(profile):
    from app.othex.queue_tap import open_tap

    fl = await profile.new_link(7)
    real = fl.radio._dispatch
    fl.radio._dispatch = lambda code, f: (
        [bytes([1, 2])] if code == 31 and f[1] == 6 else real(code, f)
    )
    sec = profile.links[await add_ready(profile, "Truck", fl)]
    tap = open_tap(sec.mc, dict(sec.key_by_slot))
    sent = bytes([0x08, 6, 0xFF, 0]) + (1303).to_bytes(4, "little") + b"Heron: parting"
    sec.mc.connection_manager.connection.handle_rx(b"\x3e" + len(sent).to_bytes(2, "little") + sent)
    await until(lambda: tap.events, 5, "the message")
    await asyncio.wait_for(sec.stop(), 6)
    assert await _filed("Heron: parting") == []
    assert await _kept_aside() == [(6, "Heron: parting")]


async def test_a_close_cancelled_half_way_loses_no_message(profile, monkeypatch):
    from app.othex.queue_tap import open_tap

    fl = await profile.new_link(7)
    sec = profile.links[await add_ready(profile, "Truck", fl)]
    idx, key = next(iter(sec.key_by_slot.items()))
    tap = open_tap(sec.mc, {idx: key})
    real, storing = sec._store_queued, asyncio.Event()

    async def slow(event):
        storing.set()
        await asyncio.sleep(0.2)
        return await real(event)

    monkeypatch.setattr(sec, "_store_queued", slow)
    for n in (1, 2):
        sent = bytes([0x08, idx, 0xFF, 0]) + (1300 + n).to_bytes(4, "little")
        sent += f"Heron: parting {n}".encode()
        frame = b"\x3e" + len(sent).to_bytes(2, "little") + sent
        sec.mc.connection_manager.connection.handle_rx(frame)
    await until(lambda: len(tap.events) == 2, 5, "the messages")
    closing = asyncio.create_task(sec._close())
    await asyncio.wait_for(storing.wait(), 5)
    closing.cancel()
    await asyncio.gather(closing, return_exceptions=True)
    await asyncio.wait_for(sec.stop(), 8)
    assert [len(await _filed(f"Heron: parting {n}")) for n in (1, 2)] == [1, 1]


async def test_no_send_gets_a_slot_the_queue_may_still_name(profile, monkeypatch):
    from app.othex import channel_slots

    crew = "A7" * 16
    fl = await profile.new_link(7)
    was = await _cleared_as_main_radio(fl, {4: crew})
    fl.radio.queue.insert(0, fl.radio.queue.pop())  # its message comes first
    real = radios.SecondaryLink._store_channel

    async def store(self, payload):
        return payload.get("channel_idx") != 1 and await real(self, payload)

    monkeypatch.setattr(radios.SecondaryLink, "_store_channel", store)
    sec = profile.links[await add_ready(profile, "Truck", fl)]
    # one message could not be stored: the rest stays on the radio, and may name slot 4
    assert sec.drain_stopped and fl.radio.queue
    assert await _kept_aside() == [(4, "Heron 2: for slot 4")]
    assert await channel_slots.load(was) == {4: crew}
    assert sec.runtime.plan_channel_send_slot("AB" * 16)[0] == 5


async def test_a_cleared_slot_that_does_not_answer_keeps_the_queue(profile):
    fl = await profile.new_link(7)
    await _cleared_as_main_radio(fl, {9: "A7" * 16})  # past the slots the radio reports
    real = fl.radio._dispatch
    fl.radio._dispatch = lambda code, f: (
        [bytes([1, 3])] if code == 31 and f[1] == 9 else real(code, f)
    )
    sec = profile.links[await add_ready(profile, "Truck", fl)]
    assert sec.drain_stopped and len(fl.radio.queue) == 4 and 9 in sec.slot_unknown


async def test_an_extra_radio_tells_the_channel_of_its_own_held_messages_only(profile):
    """Taken off the radio while its slot was not known; radios may share an identity."""
    from app.othex import channel_slots

    fl = await profile.new_link(7)
    main = MagicMock(self_info={"public_key": fl.radio.pub.hex()})
    channel_slots.note_connection(main)
    sec = profile.links[await add_ready(profile, "Truck", fl)]
    before = sec.mc
    before.connection_manager.connection.transport.abort()
    await until(lambda: sec.mc is not before and sec.ready, 15, "the next connection")
    assert channel_slots.slot_of_radio_that_left(before, 0) == sec.key_by_slot[0]
    assert channel_slots.slot_of_radio_that_left(before, 6) == channel_slots.FREE
    assert channel_slots.slot_of_radio_that_left(main, 0) == ""


async def test_planned_slot_is_pending_until_the_write_is_confirmed(profile):
    fl = await profile.new_link(7)
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    first, needs, _ = sec.runtime.plan_channel_send_slot("AB" * 16)
    assert needs and first not in sec.slot_empty and first in sec.slot_unknown
    # the write's answer was lost: the next channel never reuses that slot
    second, _, _ = sec.runtime.plan_channel_send_slot("CD" * 16)
    assert second != first
    sec.runtime.note_channel_slot_loaded("CD" * 16, second)
    assert second not in sec.slot_unknown and sec.slot_by_key["CD" * 16] == second
    assert first in sec.slot_unknown


async def test_unknown_slot_count_keeps_the_queue_and_device_state_resets(profile):
    fl = await profile.new_link(7)
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    assert sec.max_channels == 40 and sec.slots_complete and sec.drained == 3
    real = fl.radio._dispatch

    def no_device_no_end(code, f):
        if code == 22:  # device query fails: the slot count is unknown
            return fl.radio._err(1)
        if code == 31 and f[1] >= 8:  # and the radio never says "no such slot"
            return [bytes([18, f[1]]) + bytes(48)]
        return real(code, f)

    before = sec.connects
    fl.lk.backend._set_state(False, "test: radio lost")
    await until(lambda: not sec.online, 10, "offline")
    fl.radio._dispatch = no_device_no_end
    fl.radio.emit_channel_message(1, fl.radio.chatters[1], "after reconnect", path=[])
    queued = len(fl.radio.queue)
    fl.lk.backend._set_state(True, "test: radio back")
    await until(lambda: sec.connects > before and sec.online, 30, "reconnected")
    await until(lambda: sec.drain_stopped, 15, "drain held")
    assert sec.max_channels is None  # nothing carried over from the last connection
    assert not sec.slots_complete and sec.slot_unknown == set()
    assert "did not report all its channel slots" in (sec.last_error or "")
    assert len(fl.radio.queue) == queued and queued >= 1


async def test_two_slots_with_one_key_both_resolve(profile):
    fl = await profile.new_link(7)
    fl.radio.channels[4] = fake.Channel("#test", fake.hashtag_key("#test"))
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    key = fake.hashtag_key("#test").hex().upper()
    assert sec.key_by_slot[1] == key and sec.key_by_slot[4] == key
    assert sec.slot_by_key[key] == 1  # sends use the lowest slot
    assert await sec._key_for_slot(4) == key  # messages arriving on slot 4 still map
    assert await sec._key_for_slot(True) is None


async def test_resend_refuses_a_changed_radio_identity(profile, test_db):
    a_link = await profile.new_link(7, read_only=False)
    await add_ready(profile, "Base", await profile.new_link(8, read_only=False))
    a = await add_ready(profile, "Truck", a_link)
    key = fake.hashtag_key("#test").hex().upper()
    msg = await radios_api.send_channel(
        radios_api.RadioSendChannel(channel_key=key, text="who sent", radio_id=a)
    )
    sent = await radio_store.sent_record(msg.id)
    assert sent == {"radio_id": a, "radio_pubkey": a_link.radio.pub.hex()}
    async with test_db.tx() as conn:
        await conn.execute(
            "UPDATE othex_message_heard SET radio_pubkey = ? WHERE message_id = ?",
            ("ee" * 32, msg.id),
        )
    transmitted = len(a_link.radio.transmitted)
    with pytest.raises(HTTPException) as exc:
        await radios_api.resend_channel(msg.id, new_timestamp=True)
    assert exc.value.status_code == 409 and exc.value.detail == radios_api.IDENTITY_CHANGED
    assert len(a_link.radio.transmitted) == transmitted
    # rows from before the key was kept are checked by radio id, as before
    async with test_db.tx() as conn:
        await conn.execute(
            "UPDATE othex_message_heard SET radio_pubkey = NULL WHERE message_id = ?", (msg.id,)
        )
    res = await radios_api.resend_channel(msg.id, new_timestamp=True)
    assert res.message_id != msg.id and len(a_link.radio.transmitted) == transmitted + 1


async def test_send_succeeds_when_noting_the_radio_fails(profile, monkeypatch, caplog):
    fl = await profile.new_link(7, read_only=False)
    a = await add_ready(profile, "Truck", fl)

    async def broken(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(radios_api, "record_heard", broken)
    key = fake.hashtag_key("#test").hex().upper()
    msg = await radios_api.send_channel(
        radios_api.RadioSendChannel(channel_key=key, text="still sent", radio_id=a)
    )
    assert msg.id and len(fl.radio.transmitted) == 1
    assert "could not be noted" in caplog.text


async def test_new_heard_row_is_broadcast_once(profile, test_db, monkeypatch):
    from app import websocket

    seen: list[tuple[str, dict]] = []
    monkeypatch.setattr(websocket, "broadcast_event", lambda t, d, **k: seen.append((t, d)))
    garage = await radio_store.add_radio("Garage", "tcp", "10.0.0.9", 5000, False)
    assert await radios.record_heard(41, garage["id"], "heard", path="aa", path_len=1, heard_at=1)
    assert not await radios.record_heard(
        41, garage["id"], "heard", path="aa", path_len=1, heard_at=2
    )
    assert seen == [(radios.HEARD_EVENT, {"message_id": 41})]


async def test_radio_still_starting_is_not_picked_or_used(profile):
    fl = await profile.new_link(7)
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    sec.ready = False  # online but still syncing
    assert rid not in profile._online_ids()
    with pytest.raises(HTTPException) as exc:
        profile.pick_for_channel(rid)
    assert exc.value.status_code == 423 and "still starting" in exc.value.detail
    with pytest.raises(HTTPException) as exc:
        sec.runtime.require_connected()
    assert exc.value.status_code == 423 and "still starting" in exc.value.detail


async def test_switching_on_a_radio_checks_its_connection(profile):
    fl = await profile.new_link(7)
    await add_ready(profile, "Truck", fl)
    # stored while off with a connection another radio uses now
    row = await radio_store.add_radio("Old truck", "tcp", "127.0.0.1", fl.port, False)
    async with api_client() as client:
        res = await client.patch(f"/api/othex/radios/{row['id']}", json={"enabled": True})
    assert res.status_code == 409 and "Truck" in res.json()["detail"]
    assert (await radio_store.get_radio(row["id"]))["enabled"] is False
    # and the manager itself never starts it, whatever the caller checked
    status = await profile.update(row["id"], enabled=True)
    assert status["online"] is False and "Same connection as Truck" in status["last_error"]
    assert profile.links[row["id"]]._task is None


async def test_concurrent_updates_leave_one_running_link(profile, monkeypatch):
    fl = await profile.new_link(7)
    rid = await add_ready(profile, "Truck", fl)
    started: list = []
    real_start = radios.SecondaryLink.start

    def track(self):
        started.append(self)
        real_start(self)

    monkeypatch.setattr(radios.SecondaryLink, "start", track)
    await asyncio.gather(
        profile.update(rid, port=fl.port),
        profile.update(rid, port=fl.port),
        profile.update(rid, enabled=True),
    )
    running = [ln for ln in started if ln._task is not None and not ln._task.done()]
    assert running == [profile.links[rid]]


async def test_read_only_serial_without_the_safe_opener_is_not_opened(profile, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "radio_read_only", True)
    monkeypatch.setattr(radios, "_serial_guard_installed", False)
    sec = radios.SecondaryLink(
        profile, {"id": 99, "label": "Bench", "transport": "serial", "address": "/dev/ttyX"}
    )
    with pytest.raises(ConnectionError, match="safe serial opener"):
        sec._build()
    monkeypatch.setattr(settings, "radio_read_only", False)
    if not readonly.listen_sync_enabled():  # live mode: the core app's opener is fine
        assert sec._build() is not None


async def _heard_sql(test_db) -> str | None:
    async with test_db.readonly() as conn:
        async with conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'othex_message_heard%'"
        ) as cur:
            return sorted(r["name"] for r in await cur.fetchall())


async def _old_form(test_db, heard_at_null: bool) -> None:
    async with test_db.tx() as conn:
        await conn.execute("DROP TABLE othex_message_heard")
        await conn.execute(
            "CREATE TABLE othex_message_heard (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "message_id INTEGER NOT NULL, radio_id INTEGER NOT NULL, "
            "kind TEXT NOT NULL DEFAULT 'heard', path TEXT NOT NULL DEFAULT '', path_len INTEGER, "
            "snr REAL, rssi INTEGER, heard_at INTEGER, "
            "UNIQUE (message_id, radio_id, kind, path))"
        )
        await conn.execute(
            "INSERT INTO othex_message_heard (message_id, radio_id, kind, path, path_len, heard_at)"
            " VALUES (5, 1, 'heard', 'aa', 1, 1), (6, 1, 'sent', '', NULL, ?)",
            (None if heard_at_null else 2,),
        )


async def test_heard_migration_is_all_or_nothing(profile, test_db):
    await _old_form(test_db, heard_at_null=True)  # one row cannot be copied
    await radio_store.ensure_schema()
    assert await _heard_sql(test_db) == ["othex_message_heard"]  # no stranded _old table
    async with test_db.readonly() as conn:
        async with conn.execute("SELECT message_id FROM othex_message_heard ORDER BY id") as cur:
            assert [r[0] for r in await cur.fetchall()] == [5, 6]  # every row kept
        async with conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'othex_message_heard'"
        ) as cur:
            assert "UNIQUE" in (await cur.fetchone())[0]  # still the old form
    # fixed data: the next start migrates, keeping ids
    async with test_db.tx() as conn:
        await conn.execute("UPDATE othex_message_heard SET heard_at = 2 WHERE heard_at IS NULL")
    await radio_store.ensure_schema()
    rows = await radio_store.heard_for_messages([5, 6])
    assert [r["path"] for r in rows[5]] == ["aa"] and [r["kind"] for r in rows[6]] == ["sent"]
    assert await _heard_sql(test_db) == ["othex_message_heard"]


async def test_heard_migration_recovers_rows_left_in_the_old_table(profile, test_db):
    await radio_store.record_heard(5, 1, "heard", path="aa", path_len=1, heard_at=1)
    async with test_db.tx() as conn:
        await conn.execute(
            "CREATE TABLE othex_message_heard_old (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "message_id INTEGER NOT NULL, radio_id INTEGER NOT NULL, "
            "kind TEXT NOT NULL DEFAULT 'heard', path TEXT NOT NULL DEFAULT '', path_len INTEGER, "
            "snr REAL, rssi INTEGER, heard_at INTEGER NOT NULL, "
            "UNIQUE (message_id, radio_id, kind, path))"
        )
        await conn.execute(
            "INSERT INTO othex_message_heard_old (message_id, radio_id, kind, path, path_len,"
            " heard_at) VALUES (5, 1, 'heard', 'aa', 1, 1), (7, 2, 'received', 'bb', 1, 3)"
        )
    await radio_store.ensure_schema()
    assert await _heard_sql(test_db) == ["othex_message_heard"]
    rows = await radio_store.heard_for_messages([5, 7])
    assert len(rows[5]) == 1 and [r["kind"] for r in rows[7]] == ["received"]


@pytest.mark.parametrize("main", [False, True])
async def test_a_local_radio_hearing_our_send_counts_in_the_stats(monkeypatch, main):
    from app.othex import meshobs

    offered: list[tuple[dict, int | None]] = []

    async def own(_raw):
        return 42

    async def noop(*_a, **_k):
        return None

    monkeypatch.setattr(radios, "own_send_heard_locally", own)
    monkeypatch.setattr(radios, "record_heard", noop)
    monkeypatch.setattr(radios.manager, "note_seen", noop)
    monkeypatch.setattr(radios.manager, "primary_id", 1)
    monkeypatch.setattr(
        meshobs, "offer", lambda data: offered.append((data, meshobs.current_radio.get()))
    )
    raw = bytes.fromhex("1500aabbcc")
    assert await radios.heard_own_send(1 if main else 7, raw, 9.5, -60)
    ((data, radio),) = offered
    assert data["data"] == raw.hex() and data["snr"] == 9.5 and data["rssi"] == -60
    assert radio == (None if main else 7)
    assert meshobs.current_radio.get() is None  # put back


async def test_a_queue_cut_short_is_finished_before_the_fetcher_starts(profile, monkeypatch):
    from app.othex import queue_tap

    monkeypatch.setattr(queue_tap, "REPLY_TIMEOUT", 0.1)
    monkeypatch.setattr(queue_tap, "LATE_REPLY", 0.1)
    monkeypatch.setattr(queue_tap, "SILENT_ASKS", 1)
    monkeypatch.setattr(queue_tap, "FINISH_DELAY", 0.5)
    fl = await profile.new_link(7)
    real, silent = fl.radio._dispatch, [1]

    def quiet_once(code, f):
        if code == 10 and silent:
            silent.pop()
            return []
        return real(code, f)

    fl.radio._dispatch = quiet_once
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    assert sec.drained == 0 and not sec.drain_stopped
    assert getattr(sec.mc, "_auto_fetch_subscription", None) is None
    await until(lambda: getattr(sec.mc, "_auto_fetch_subscription", None), 10, "live")
    assert sec.drained == 3 and not fl.radio.queue
    assert queue_tap.queue_tap(sec.mc) is None


async def test_a_message_taken_off_a_radio_that_left_is_stored(profile, monkeypatch, test_db):
    from meshcore.events import Event, EventType

    from app.othex import push_alerts, queue_tap

    fl = await profile.new_link(7)
    rid = await add_ready(profile, "Truck", fl)
    sec = profile.links[rid]
    mc, slot = sec.mc, next(iter(sec.key_by_slot))
    key = sec.key_by_slot[slot]
    tap = queue_tap.open_tap(mc, sec.key_by_slot)
    # a send wrote another channel into that slot since the connect
    sec.key_by_slot = {**sec.key_by_slot, slot: "EE" * 16}
    payload = {"channel_idx": slot, "text": "Heron: handed over last", "sender_timestamp": 1300}
    seen, real = [], sec._store_queued

    async def store(event):
        seen.append(push_alerts.in_queue_drain())
        return await real(event)

    monkeypatch.setattr(sec, "_store_queued", store)
    tap._on_message(Event(EventType.CHANNEL_MSG_RECV, payload))
    fl.lk.backend._set_state(False, "test: radio lost")
    ids = await until(lambda: message_ids(test_db, "handed over last"), 10, "stored")
    assert (await _message(ids[0])).conversation_key == key
    assert seen == [True]  # kept by the radio: not heard just now


async def _swap_while_waiting(link, new_key, start):
    """Start a request while the radio is busy; another radio is there when it is free."""
    async with link.op_lock:
        task = asyncio.create_task(start())
        await asyncio.sleep(0.1)
        assert not task.done()
        link.mc.self_info["public_key"] = new_key
    return await task


async def test_resend_refuses_a_radio_that_took_its_place_meanwhile(profile, test_db):
    a_link = await profile.new_link(7, read_only=False)
    a = await add_ready(profile, "Truck", a_link)
    key = fake.hashtag_key("#test").hex().upper()
    msg = await radios_api.send_channel(
        radios_api.RadioSendChannel(channel_key=key, text="who sent", radio_id=a)
    )
    transmitted = len(a_link.radio.transmitted)
    for again in (False, True):
        profile.links[a].mc.self_info["public_key"] = a_link.radio.pub.hex()
        with pytest.raises(HTTPException) as exc:
            await _swap_while_waiting(
                profile.links[a],
                "ee" * 32,
                lambda again=again: radios_api.resend_channel(msg.id, new_timestamp=again),
            )
        assert exc.value.status_code == 409 and exc.value.detail == radios_api.IDENTITY_CHANGED
    assert len(a_link.radio.transmitted) == transmitted


async def test_the_sender_is_the_radio_that_sent(profile, test_db, monkeypatch):
    """Not the one that is connected by the time it is written down."""
    fl = await profile.new_link(7, read_only=False)
    a = await add_ready(profile, "Truck", fl)
    monkeypatch.setattr(profile, "connected_pubkey", lambda _rid: "ee" * 32)
    key = fake.hashtag_key("#test").hex().upper()
    msg = await radios_api.send_channel(
        radios_api.RadioSendChannel(channel_key=key, text="who sent", radio_id=a)
    )
    sent = await radio_store.sent_record(msg.id)
    assert sent["radio_pubkey"] == fl.radio.pub.hex()
    ada = "ad" * 32
    await ContactRepository.upsert({"public_key": ada, "name": "Ada", "type": 1})
    dm = await radios_api.send_direct(
        radios_api.RadioSendDirect(destination=ada, text="hi", radio_id=a)
    )
    sent = await radio_store.sent_record(dm.id)
    assert sent["radio_pubkey"] == fl.radio.pub.hex()


async def test_resend_without_a_sent_record_goes_by_the_message(profile, test_db, monkeypatch):
    """The main radio's own route keeps no such record: the message says who sent it."""
    fl = await profile.new_link(7, read_only=False)
    a = await add_ready(profile, "Truck", fl)
    key = fake.hashtag_key("#test").hex().upper()
    msg = await radios_api.send_channel(
        radios_api.RadioSendChannel(channel_key=key, text="who sent", radio_id=a)
    )
    async with test_db.tx() as conn:
        await conn.execute("DELETE FROM othex_message_heard WHERE message_id = ?", (msg.id,))
        await conn.execute("UPDATE messages SET sender_key = ? WHERE id = ?", ("ee" * 32, msg.id))
    runtime = profile.runtime_for(a)
    monkeypatch.setattr(profile, "_primary_runtime", lambda: runtime)
    profile.primary_id = a  # the only radio there is
    before = len(fl.radio.transmitted)
    with pytest.raises(HTTPException) as exc:
        await radios_api.resend_channel(msg.id, new_timestamp=True)
    assert exc.value.status_code == 409 and exc.value.detail == radios_api.IDENTITY_CHANGED
    assert len(fl.radio.transmitted) == before


async def test_another_radio_in_its_place_makes_open_chats_ask_again(profile, monkeypatch):
    """What the one before could reach is forgotten, so Auto may pick another radio."""
    told = []
    monkeypatch.setattr(radios, "routes_changed", told.append)
    a = await add_ready(profile, "Truck", await profile.new_link(7, read_only=False))
    fresh = await radio_store.add_radio("Base", "tcp", "127.0.0.1", 5999, False)
    told.clear()
    await radios.note_identity(fresh["id"], "aa" * 32, "Base", 1000)  # the first there
    await radios.note_identity(fresh["id"], "aa" * 32, "Base 2", 1001)  # a new name
    assert told == []
    await radios.note_identity(fresh["id"], "bb" * 32, "Base", 1002)
    assert told == [None]
    await radios.note_identity(a, "cc" * 32, "Truck", 1003)
    assert told == [None, None]


async def test_new_ways_to_a_contact_are_told(profile, test_db, monkeypatch):
    """An open chat on Auto shows who sends: it must hear when that changes."""
    from app import websocket

    told = []
    monkeypatch.setattr(
        websocket,
        "broadcast_event",
        lambda kind, data, **_kw: told.append(data["public_key"]) if kind == "othex_routes" else 0,
    )
    a = await add_ready(profile, "Truck", await profile.new_link(7, read_only=False))
    assert None in told  # its contacts were read
    ada = "ad" * 32
    await ContactRepository.upsert({"public_key": ada, "name": "Ada", "type": 1})
    mids = [
        await MessageRepository.create(
            msg_type=kind,
            text="hi",
            conversation_key=ck,
            sender_timestamp=n,
            received_at=n,
        )
        for n, (kind, ck) in enumerate((("PRIV", ada), ("CHAN", "AB" * 16)), start=1000)
    ]
    told.clear()
    assert await radios.record_heard(mids[0], a, "received")
    assert told == [ada]
    assert not await radios.record_heard(mids[0], a, "received")
    await radios.record_heard(mids[1], a, "heard")
    assert told == [ada]


async def test_a_radio_without_a_name_is_told_as_that(profile, test_db):
    """The message box counts the name the radio puts in front: none is not "unknown"."""
    a = await add_ready(profile, "Truck", await profile.new_link(7, read_only=False))
    mc = profile.links[a].mc
    mc.self_info["name"] = ""
    assert (await profile.status_of(a))["name"] == ""  # right after the rename
    await profile.links[a].keep_identity()
    assert (await radio_store.get_radio(a))["name"] == ""  # and when it is off
    await radio_store.set_identity(a, mc.self_info["public_key"], None, 2_000_000_000)
    assert (await radio_store.get_radio(a))["name"] == ""  # it did not say this time


async def test_a_direct_message_that_would_be_cut_is_refused(profile, test_db):
    fl = await profile.new_link(7, read_only=False)
    a = await add_ready(profile, "Truck", fl)
    before = len(fl.radio.transmitted)
    to = {"destination": fl.radio.chatters[0].pub.hex(), "radio_id": a}
    with pytest.raises(HTTPException) as exc:
        await radios_api.send_direct(radios_api.RadioSendDirect(text="x" * 157, **to))
    assert exc.value.status_code == 422 and "1 byte too long" in exc.value.detail
    assert len(fl.radio.transmitted) == before
    sent = await radios_api.send_direct(radios_api.RadioSendDirect(text="x" * 156, **to))
    assert len(sent.text) == 156 and len(fl.radio.transmitted) == before + 1


async def test_another_radio_that_starts_again_is_left_alone(profile, test_db):
    """It connected anew while a request waited for it."""
    from app.radio import RadioOperationBusyError

    fl = await profile.new_link(7, read_only=False)
    link = profile.links[await add_ready(profile, "Truck", fl)]
    link.ready = False
    try:
        with pytest.raises(HTTPException, match="still starting") as exc:
            async with link.runtime.radio_operation("reboot"):
                pytest.fail("the radio was handed out")
        assert exc.value.status_code == 423
        with pytest.raises(RadioOperationBusyError):
            async with link.runtime.radio_operation("battery", blocking=False):
                pytest.fail("the radio was handed out")
    finally:
        link.ready = True
