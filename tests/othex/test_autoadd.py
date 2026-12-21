"""The radio's auto-add settings on the Radio page: reads, and the operator's
confirmed save (one-shot allowance on a protected radio, other bits kept,
read back, logged).

Every radio here is the in-process fake radio behind the real radio link on
127.0.0.1. Nothing reaches a real radio and nothing is sent on air.
"""

from __future__ import annotations

import pytest

from app.config import settings
from app.othex import autoadd, hooks, readonly
from tests.othex.test_chanradio import main, protected  # noqa: F401
from tests.othex.test_radio_controls import client, dev, main_rt  # noqa: F401

URL = "/api/othex/radio/autoadd"


def autoadd_writes(radio) -> list[dict]:
    return [c for c in radio.changed if c["cmd"] == "SET_AUTOADD_CONFIG"]


def other_writes(radio) -> list[dict]:
    return [c for c in radio.changed if c["cmd"] == "SET_OTHER_PARAMS"]


def allowed_58() -> int:
    return sum(
        1 for b in readonly.blocked_log() if b["code"] == 58 and b.get("reason") == "allowed"
    )


def seen(radio, every: bool | None = None) -> dict:
    manual = radio.other["manual_add"] & 1
    return {
        "config": radio.autoadd["config"],
        "max_hops": radio.autoadd["max_hops"],
        "adds_every_type": (not manual) if every is None else every,
    }


async def test_the_read_shows_what_the_radio_holds_and_writes_nothing(main_rt):  # noqa: F811
    radio = main_rt.radio
    radio.autoadd.update(config=0x05, max_hops=4)  # overwrite oldest + repeaters, 3 hops
    async with client() as c:
        r = await c.get(URL)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["config"] == 0x05
    assert body["overwrite_oldest"] is True
    assert body["types"] == {"chat": False, "repeater": True, "room": False, "sensor": False}
    assert body["max_hops"] == 4
    assert body["adds_every_type"] is True  # the fake's manual-add flag is 0
    assert body["device"] == dev(main_rt)
    assert body["protect_radio"] is True and body["server_sets_overwrite"] is False
    assert "othex_autoadd_read" in main_rt.rt.ops
    assert radio.changed == [] and radio.transmitted == []


async def test_a_protected_save_changes_only_the_bits_asked_for(main_rt):  # noqa: F811
    from meshcore import EventType

    radio = main_rt.radio
    radio.other["manual_add"] = 1
    radio.autoadd.update(config=0x85, max_hops=4)  # an unknown high bit, overwrite, repeaters
    before = allowed_58()
    async with client() as c:
        r = await c.post(
            URL,
            json={
                "confirm": True,
                "device": dev(main_rt),
                "seen": seen(radio),
                "overwrite_oldest": False,
                "types": {"chat": True},
            },
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    # 0x80 and the repeater bit kept; overwrite off; companions on
    assert radio.autoadd == {"config": 0x86, "max_hops": 4}
    assert body["config"] == 0x86 and body["overwrite_oldest"] is False
    assert body["types"] == {"chat": True, "repeater": True, "room": False, "sensor": False}
    assert body["adds_every_type"] is False
    # one write, without the max hops byte (unchanged), and nothing else written
    assert [w["len"] for w in autoadd_writes(radio)] == [2]
    assert other_writes(radio) == []
    assert allowed_58() == before + 1
    assert readonly.open_write_allowances() == 0
    assert "othex_autoadd_write" in main_rt.rt.ops
    # the allowance is gone: the core app's own write is still refused
    res = await main_rt.mc.commands.set_autoadd_config(0x87)
    assert res.type == EventType.ERROR and res.payload.get("reason") == "protected"
    assert radio.autoadd["config"] == 0x86
    assert radio.transmitted == []


async def test_max_hops_is_sent_only_when_it_changes(main_rt):  # noqa: F811
    radio = main_rt.radio
    radio.autoadd.update(config=0x01, max_hops=0)
    async with client() as c:
        r = await c.post(
            URL,
            json={"confirm": True, "device": dev(main_rt), "seen": seen(radio), "max_hops": 3},
        )
        assert r.status_code == 200, r.text
        assert radio.autoadd == {"config": 0x01, "max_hops": 3}
        assert [w["len"] for w in autoadd_writes(radio)] == [3]
        # the same values again: nothing is written
        r = await c.post(
            URL,
            json={
                "confirm": True,
                "device": dev(main_rt),
                "seen": seen(radio),
                "max_hops": 3,
                "overwrite_oldest": True,
            },
        )
        assert r.status_code == 200 and r.json()["status"] == "unchanged"
        # past the firmware's limit: refused before anything happens
        r = await c.post(
            URL,
            json={"confirm": True, "device": dev(main_rt), "seen": seen(radio), "max_hops": 65},
        )
        assert r.status_code == 422
    assert len(autoadd_writes(radio)) == 1


async def test_add_every_type_keeps_the_radios_other_settings(main_rt):  # noqa: F811
    radio = main_rt.radio
    radio.other.update(manual_add=0, telemetry=0x16, adv_loc=1, multi_acks=1)
    async with client() as c:
        r = await c.post(
            URL,
            json={
                "confirm": True,
                "device": dev(main_rt),
                "seen": seen(radio),
                "adds_every_type": False,
            },
        )
    assert r.status_code == 200, r.text
    assert r.json()["adds_every_type"] is False
    assert radio.other == {"manual_add": 1, "telemetry": 0x16, "adv_loc": 1, "multi_acks": 1}
    assert len(other_writes(radio)) == 1 and autoadd_writes(radio) == []
    assert main_rt.mc.self_info["manual_add_contacts"] is True


async def test_a_change_on_the_radio_since_the_read_writes_nothing(main_rt):  # noqa: F811
    radio = main_rt.radio
    radio.autoadd.update(config=0x01, max_hops=0)
    shown = seen(radio)
    radio.autoadd["config"] = 0x03  # changed on the radio after the page read it
    async with client() as c:
        r = await c.post(
            URL,
            json={
                "confirm": True,
                "device": dev(main_rt),
                "seen": shown,
                "types": {"sensor": True},
            },
        )
        assert r.status_code == 409 and "Nothing was written" in r.json()["detail"]
        shown = seen(radio, every=False)  # the page thought only chosen types were added
        r = await c.post(
            URL,
            json={
                "confirm": True,
                "device": dev(main_rt),
                "seen": shown,
                "types": {"sensor": True},
            },
        )
        assert r.status_code == 409
    assert radio.changed == []


async def test_confirm_radio_and_mode_are_checked_first(main_rt, monkeypatch):  # noqa: F811
    radio = main_rt.radio
    async with client() as c:
        r = await c.post(
            URL, json={"device": dev(main_rt), "seen": seen(radio), "overwrite_oldest": True}
        )
        assert r.status_code == 400
        r = await c.post(
            URL,
            json={
                "confirm": True,
                "device": "ef" * 32,
                "seen": seen(radio),
                "overwrite_oldest": True,
            },
        )
        assert r.status_code == 409
        monkeypatch.setattr(main_rt.rt, "is_connected", False)
        r = await c.get(URL)
        assert r.status_code == 503
        monkeypatch.setattr(main_rt.rt, "is_connected", True)
        # read-only: the read still works, the save is refused at the gate and in the handler
        monkeypatch.setattr(settings, "radio_read_only", True, raising=False)
        r = await c.get(URL)
        assert r.status_code == 200 and r.json()["read_only"] is True
        body = {
            "confirm": True,
            "device": dev(main_rt),
            "seen": seen(radio),
            "overwrite_oldest": True,
        }
        r = await c.post(URL, json=body)
        assert r.status_code == 409
    with pytest.raises(Exception) as err:
        await autoadd.save_autoadd(autoadd.AutoAddRequest(**body))
    assert getattr(err.value, "status_code", None) == 409
    assert radio.changed == [] and radio.transmitted == []
    assert hooks.is_transmit_route("POST", URL)
    assert not hooks.is_transmit_route("GET", URL)


async def test_an_unconfirmed_readback_says_so(main_rt, monkeypatch):  # noqa: F811
    radio = main_rt.radio
    radio.autoadd.update(config=0x00, max_hops=0)

    async def lost(mc, frame):  # the radio answered, but kept its old value
        return "ok"

    monkeypatch.setattr(autoadd, "_write_autoadd", lost)
    async with client() as c:
        r = await c.post(
            URL,
            json={
                "confirm": True,
                "device": dev(main_rt),
                "seen": seen(radio),
                "overwrite_oldest": True,
            },
        )
    assert r.status_code == 502 and "did not confirm" in r.json()["detail"]


async def test_firmware_without_max_hops(main_rt, monkeypatch):  # noqa: F811
    radio = main_rt.radio
    radio.autoadd.update(config=0x01, max_hops=0)
    real = radio._dispatch

    def old_firmware(code, frame):
        if code == 59:
            return [bytes([25, radio.autoadd["config"]])]
        return real(code, frame)

    monkeypatch.setattr(radio, "_dispatch", old_firmware)
    async with client() as c:
        r = await c.get(URL)
        assert r.status_code == 200 and r.json()["max_hops"] is None
        shown = {**seen(radio), "max_hops": None}
        r = await c.post(
            URL, json={"confirm": True, "device": dev(main_rt), "seen": shown, "max_hops": 2}
        )
        assert r.status_code == 422 and "Nothing was written" in r.json()["detail"]
        r = await c.post(
            URL,
            json={"confirm": True, "device": dev(main_rt), "seen": shown, "types": {"room": True}},
        )
        assert r.status_code == 200, r.text
    assert radio.autoadd["config"] == 0x09
    assert [w["len"] for w in autoadd_writes(radio)] == [2]


async def test_a_different_radio_answering_the_save_writes_nothing(main_rt, monkeypatch):  # noqa: F811
    from unittest.mock import AsyncMock

    from meshcore.events import Event, EventType

    radio = main_rt.radio
    other = {**main_rt.mc.self_info, "public_key": "ef" * 32}
    monkeypatch.setattr(
        main_rt.mc.commands,
        "send_appstart",
        AsyncMock(return_value=Event(EventType.SELF_INFO, other)),
    )
    async with client() as c:
        r = await c.post(
            URL,
            json={
                "confirm": True,
                "device": dev(main_rt),
                "seen": seen(radio),
                "overwrite_oldest": not bool(radio.autoadd["config"] & 1),
            },
        )
    assert r.status_code == 409
    assert autoadd_writes(radio) == [] and other_writes(radio) == []


async def test_the_server_sets_overwrite_only_with_autoevict_on(main_rt, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "othex_protect_radio", False, raising=False)
    monkeypatch.setattr(settings, "load_with_autoevict", False, raising=False)
    async with client() as c:
        assert (await c.get(URL)).json()["server_sets_overwrite"] is False
    monkeypatch.setattr(settings, "load_with_autoevict", True, raising=False)
    async with client() as c:
        assert (await c.get(URL)).json()["server_sets_overwrite"] is True


async def test_with_writes_on_and_no_protection_the_save_goes_straight(main_rt, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "othex_protect_radio", False, raising=False)
    monkeypatch.setattr(settings, "load_with_autoevict", True, raising=False)
    radio = main_rt.radio
    radio.autoadd.update(config=0x00, max_hops=0)
    before = allowed_58()
    async with client() as c:
        r = await c.get(URL)
        assert r.json()["server_sets_overwrite"] is True
        r = await c.post(
            URL,
            json={
                "confirm": True,
                "device": dev(main_rt),
                "seen": seen(radio),
                "overwrite_oldest": True,
            },
        )
    assert r.status_code == 200, r.text
    assert radio.autoadd["config"] == 0x01
    assert allowed_58() == before  # no allowance needed, none logged


async def test_the_allowance_is_for_one_well_formed_auto_add_write(main):  # noqa: F811
    from meshcore import EventType

    cmds = main.mc.commands
    for bad in (b"\x3a", b"\x3a\x01\x41", b"\x3a\x01\x02\x03", b"\x20\x01", b"\x26\x01"):
        with pytest.raises(ValueError):
            with readonly.allow_one_autoadd_write(cmds, bad):
                pass
    assert readonly.open_write_allowances() == 0
    with readonly.allow_one_autoadd_write(cmds, b"\x3a\x03"):
        # other bytes are refused even while it is open
        res = await cmds.send(b"\x3a\x1f", [EventType.OK, EventType.ERROR])
        assert res.payload.get("reason") == "protected"
        res = await cmds.send(b"\x3a\x03", [EventType.OK, EventType.ERROR])
        assert res.type == EventType.OK
        res = await cmds.send(b"\x3a\x03", [EventType.OK, EventType.ERROR])
        assert res.payload.get("reason") == "protected"  # never twice
    assert main.radio.autoadd["config"] == 0x03
    assert len(autoadd_writes(main.radio)) == 1


def test_describe_reads_every_bit():
    assert autoadd.describe(0x1F, 0, False) == {
        "config": 0x1F,
        "overwrite_oldest": True,
        "types": {"chat": True, "repeater": True, "room": True, "sensor": True},
        "max_hops": 0,
        "adds_every_type": True,
    }
    assert autoadd.describe(0x00, None, None)["adds_every_type"] is None
