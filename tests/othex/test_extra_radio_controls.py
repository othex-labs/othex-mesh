"""The radio controls for an extra radio (all on the in-process fake radio)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import settings
from app.othex import chanradio, onair, radio_controls
from app.othex import radio_store as store
from app.services.radio_commands import settings_read_again
from tests.othex.test_chanradio import protected  # noqa: F401
from tests.othex.test_radio_controls import client, radio_writes
from tests.othex.test_radios import add_ready, fake, link, profile, until  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def extra(profile, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "radio_read_only", False)
    monkeypatch.setattr(chanradio, "_manager", lambda: profile)
    fl = await profile.new_link(11, read_only=False)
    rid = await add_ready(profile, "Travel radio", fl)
    fl.radio.changed.clear()
    fl.radio.transmitted.clear()
    fl.rid = rid
    fl.device = profile.links[rid].mc.self_info["public_key"]
    fl.url = f"/api/othex/radios/{rid}"
    yield fl


async def test_reads_the_settings_of_that_radio(extra):
    async with client() as c:
        r = await c.get(f"{extra.url}/config")
    body = r.json()
    assert r.status_code == 200 and body["public_key"] == extra.device
    assert body["name"] and body["radio"]["sf"] and "private_key" not in body
    assert extra.radio.changed == [] and extra.radio.transmitted == []


async def test_saves_and_reads_back(extra, profile, protected):  # noqa: F811
    async with client() as c:
        now = (await c.get(f"{extra.url}/config")).json()
        update = {
            "name": "Backpack",
            "lat": 26.5,
            "lon": -80.25,
            "tx_power": now["tx_power"] - 1,
            "radio": {**now["radio"], "sf": 9},
            "advert_location_source": "current",
            "multi_acks_enabled": True,
            "telemetry_mode_base": 2,
        }
        r = await c.patch(
            f"{extra.url}/config",
            json={"confirm": True, "device": extra.device, "update": update},
        )
        assert r.status_code == 200, r.text
        got = r.json()
        for k, v in update.items():
            assert got[k] == (pytest.approx(v) if isinstance(v, float) else v), k
        radios = (await c.get("/api/othex/radios")).json()["radios"]
    assert next(x for x in radios if x["id"] == extra.rid)["name"] == "Backpack"
    assert extra.radio.transmitted == []
    assert not any("TIME" in w for w in radio_writes(extra.radio))  # the clock is left alone


@pytest.mark.parametrize("what", ["config", "advertise", "reboot", "autoadd"])
async def test_needs_a_confirm_and_the_same_radio(extra, what):
    bodies = {
        "config": {"update": {"name": "X"}},
        "advertise": {"mode": "flood", "location": "off"},
        "reboot": {},
        "autoadd": {"seen": {"config": 0}, "overwrite_oldest": True},
    }
    async with client() as c:
        verb = c.patch if what == "config" else c.post
        r = await verb(f"{extra.url}/{what}", json={**bodies[what], "device": extra.device})
        assert r.status_code == 400
        r = await verb(
            f"{extra.url}/{what}", json={**bodies[what], "confirm": True, "device": "ab" * 32}
        )
        assert r.status_code == 409 and "Nothing was done" in r.json()["detail"]
        settings.radio_read_only = True
        r = await verb(
            f"{extra.url}/{what}", json={**bodies[what], "confirm": True, "device": extra.device}
        )
        settings.radio_read_only = False
        assert r.status_code in (403, 409, 423)
    assert extra.radio.changed == [] and extra.radio.transmitted == []


async def test_announce(extra, protected):  # noqa: F811
    async with client() as c:
        now = (await c.get(f"{extra.url}/config")).json()
        body = {
            "confirm": True,
            "device": extra.device,
            "mode": "zero_hop",
            "location": now["advert_location_source"],
            "lat": now["lat"],
            "lon": now["lon"],
        }
        wrong = {**body, "location": "off" if body["location"] == "current" else "current"}
        r = await c.post(f"{extra.url}/advertise", json=wrong)
        assert r.status_code == 409 and extra.radio.transmitted == []
        r = await c.post(f"{extra.url}/advertise", json=body)
        assert r.status_code == 200, r.text
    assert len(extra.radio.transmitted) == 1


async def test_restart(extra):
    async with client() as c:
        r = await c.post(f"{extra.url}/reboot", json={"confirm": True, "device": extra.device})
    assert r.status_code == 200, r.text
    assert any("REBOOT" in w for w in radio_writes(extra.radio))


async def test_auto_add(extra, protected):  # noqa: F811
    async with client() as c:
        now = (await c.get(f"{extra.url}/autoadd")).json()
        assert now["device"] == extra.device
        r = await c.post(
            f"{extra.url}/autoadd",
            json={
                "confirm": True,
                "device": extra.device,
                "seen": {k: now[k] for k in ("config", "max_hops", "adds_every_type")},
                "overwrite_oldest": not now["overwrite_oldest"],
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["overwrite_oldest"] is not now["overwrite_oldest"]


async def test_a_new_name_is_told_to_every_open_page(extra, profile, monkeypatch):  # noqa: F811
    from app.othex import radios

    told = []
    monkeypatch.setattr(radios, "_broadcast", told.append)
    async with client() as c:
        for name in ("Backpack", "Backpack", None):
            update = {"name": name} if name else {"path_hash_mode": 1}
            r = await c.patch(
                f"{extra.url}/config",
                json={"confirm": True, "device": extra.device, "update": update},
            )
            assert r.status_code == 200, r.text
            assert [(d["id"], d["name"]) for d in told] == [(extra.rid, "Backpack")]


async def test_a_setting_the_radio_does_not_take_is_said(extra, profile, monkeypatch):  # noqa: F811
    async def ignored(_name):
        return None

    monkeypatch.setattr(profile.links[extra.rid].mc.commands, "set_name", ignored)
    async with client() as c:
        r = await c.patch(
            f"{extra.url}/config",
            json={"confirm": True, "device": extra.device, "update": {"name": "Backpack"}},
        )
    assert r.status_code == 502 and "name" in r.json()["detail"]


@pytest.mark.parametrize("key", ["radio_freq", "radio_bw", "radio_sf", "radio_cr"])
async def test_a_value_the_radio_leaves_out_is_not_confirmed(key):
    from app.othex.radio_controls import not_taken
    from app.routers.radio import RadioConfigResponse, RadioConfigUpdate, RadioSettings

    radio = RadioSettings(freq=910.525, bw=62.5, sf=7, cr=5)
    now = RadioConfigResponse(
        public_key="ab" * 32, name="X", lat=0, lon=0, tx_power=1, max_tx_power=22, radio=radio
    )
    held = {"radio_freq": 910.525, "radio_bw": 62.5, "radio_sf": 7, "radio_cr": 5}
    assert not_taken(RadioConfigUpdate(radio=radio), now, held) == []
    del held[key]
    assert not_taken(RadioConfigUpdate(radio=radio), now, held) == ["radio settings"]


async def test_no_answer_when_read_back_is_no_success(extra, profile, monkeypatch):  # noqa: F811
    async def silent():
        return None

    async with client() as c:
        now = (await c.get(f"{extra.url}/config")).json()
        monkeypatch.setattr(profile.links[extra.rid].mc.commands, "send_appstart", silent)
        r = await c.patch(
            f"{extra.url}/config",
            json={"confirm": True, "device": extra.device, "update": {"name": now["name"]}},
        )
    assert r.status_code == 502 and "did not answer" in r.json()["detail"]


async def test_unknown_offline_and_main_radio(extra, profile, monkeypatch):  # noqa: F811
    async with client() as c:
        assert (await c.get("/api/othex/radios/999/config")).status_code == 404
        assert (await c.get(f"/api/othex/radios/{10**30}/config")).status_code == 422
        profile.links[extra.rid].online = False
        assert (await c.get(f"{extra.url}/config")).status_code == 423
        profile.links[extra.rid].online = True


def _silent(radio, *codes: int) -> set[int]:
    """The radio does what it is told, but its answers to these commands get lost."""
    real = radio._dispatch
    lost = set(codes)

    def dispatch(code, f):
        answer = real(code, f)
        return [] if code in lost else answer

    radio._dispatch = dispatch
    return lost


async def test_a_location_change_whose_answer_was_lost_is_never_announced(
    extra,
    profile,  # noqa: F811
    protected,  # noqa: F811
):
    mc = profile.links[extra.rid].mc
    async with client() as c:
        now = (await c.get(f"{extra.url}/config")).json()
        assert now["advert_location_source"] == "off"
        mc.commands.default_timeout = 0.3
        lost = _silent(extra.radio, 38)
        r = await c.patch(
            f"{extra.url}/config",
            json={
                "confirm": True,
                "device": extra.device,
                "update": {"advert_location_source": "current"},
            },
        )
        assert r.status_code >= 400
        assert extra.radio.other["adv_loc"] == 1  # the radio took it all the same
        body = {"confirm": True, "device": extra.device, "mode": "flood", "location": "off"}
        lost.add(1)
        r = await c.post(f"{extra.url}/advertise", json=body)
        assert r.status_code == 502 and "nothing was sent" in r.json()["detail"]
        lost.clear()
        mc.self_info["adv_loc_policy"] = 0  # what the app would still believe
        r = await c.post(f"{extra.url}/advertise", json=body)
        assert r.status_code == 409 and "Nothing was sent" in r.json()["detail"]
    assert extra.radio.transmitted == []


async def test_path_hash_size_counts_only_when_the_radio_says_so(extra, monkeypatch):
    async def save(c, mode):
        return await c.patch(
            f"{extra.url}/config",
            json={"confirm": True, "device": extra.device, "update": {"path_hash_mode": mode}},
        )

    async with client() as c:
        r = await save(c, 2)
        assert r.status_code == 200 and r.json()["path_hash_mode"] == 2, r.text
        real = extra.radio._dispatch
        monkeypatch.setattr(
            extra.radio,
            "_dispatch",
            lambda code, f: extra.radio._ok() if code == 61 else real(code, f),
        )
        r = await save(c, 0)
        assert r.status_code == 502 and "path hash size" in r.json()["detail"]
        assert (await c.get(f"{extra.url}/config")).json()["path_hash_mode"] == 2


async def test_switched_off_and_main_radio_say_so(extra, monkeypatch):
    async with client() as c:
        r = await c.patch(f"{extra.url}", json={"enabled": False})
        assert r.status_code == 200, r.text
        r = await c.get(f"{extra.url}/config")
        assert r.status_code == 423 and r.json()["detail"] == "Travel radio is switched off"
        # the main radio has its own routes: these never touch it
        main = SimpleNamespace(link=None, runtime=None, label="Main radio")
        monkeypatch.setattr(chanradio, "resolve_target", AsyncMock(return_value=main))
        r = await c.get("/api/othex/radios/1/config")
        assert r.status_code == 409 and r.json()["detail"] == radio_controls.MAIN_RADIO


async def test_after_a_save_without_an_answer_the_radio_is_asked(
    extra,
    profile,  # noqa: F811
    monkeypatch,
):
    mc = profile.links[extra.rid].mc
    real = mc.commands.send_appstart
    monkeypatch.setattr(mc.commands, "send_appstart", AsyncMock(return_value=None))
    body = {"confirm": True, "device": extra.device, "update": {"name": "Backpack"}}
    async with client() as c:
        assert (await c.patch(f"{extra.url}/config", json=body)).status_code == 502
        r = await c.get(f"{extra.url}/config")
        assert r.status_code == 502 and "not certain" in r.json()["detail"]
        monkeypatch.setattr(mc.commands, "send_appstart", real)
        r = await c.get(f"{extra.url}/config")
        assert r.status_code == 200 and r.json()["name"] == "Backpack"
        radios = (await c.get("/api/othex/radios")).json()["radios"]
    assert next(x for x in radios if x["id"] == extra.rid)["name"] == "Backpack"
    row = await store.get_radio(extra.rid)
    assert row is not None and row["name"] == "Backpack"  # also while it is offline


@pytest.mark.parametrize("setter", ["telemetry_mode_base", "multi_acks_enabled"])
async def test_the_librarys_own_read_before_a_write_does_not_count(
    extra,
    profile,  # noqa: F811
    monkeypatch,
    setter,
):
    """Its setters read the settings, change one and write them all: the read is the old one."""
    mc = profile.links[extra.rid].mc
    real, asked = mc.commands.send_appstart, []

    async def appstart():
        asked.append(1)
        return await real() if len(asked) == 1 else None

    monkeypatch.setattr(mc.commands, "send_appstart", appstart)
    body = {"confirm": True, "device": extra.device, "update": {setter: 1}}
    async with client() as c:
        assert (await c.patch(f"{extra.url}/config", json=body)).status_code == 502
        assert (await c.get(f"{extra.url}/config")).status_code == 502
        n = len(extra.radio.changed)
        r = await c.patch(f"{extra.url}/config", json={**body, "update": {"name": "Other"}})
        assert r.status_code == 502 and "Nothing was written this time" in r.json()["detail"]
        assert len(extra.radio.changed) == n
        monkeypatch.setattr(mc.commands, "send_appstart", real)
        r = await c.get(f"{extra.url}/config")
    assert r.status_code == 200 and r.json()[setter] == 1


async def test_radio_parameters_somebody_else_changed_stay(extra):
    async with client() as c:
        now = (await c.get(f"{extra.url}/config")).json()["radio"]
        body = {"confirm": True, "device": extra.device}

        def change(**new):
            update = {"radio": {**now, **new}, "radio_before": now}
            return c.patch(f"{extra.url}/config", json={**body, "update": update})

        assert (await change(sf=9)).status_code == 200
        n = len(extra.radio.changed)
        r = await change(cr=8)  # a second page that read them before
        assert r.status_code == 409 and "changed on the radio" in r.json()["detail"]
        assert len(extra.radio.changed) == n
        got = (await c.get(f"{extra.url}/config")).json()["radio"]
    assert got["sf"] == 9 and got["cr"] == now["cr"]


@pytest.mark.parametrize("answer", [2, None])
async def test_an_unsure_path_hash_size_is_never_shown_as_known(
    extra,
    profile,  # noqa: F811
    monkeypatch,
    answer,
):
    radio_link = profile.links[extra.rid]
    mc = radio_link.mc
    radio_link.path_hash_mode, radio_link.path_hash_mode_supported = 0, True
    monkeypatch.setattr(
        "app.services.radio_commands.read_path_hash_mode", AsyncMock(return_value=answer)
    )
    onair.writing(mc, onair.PATH)
    async with client() as c:
        r = await c.get(f"{extra.url}/config")
    if answer is None:
        assert r.status_code == 502
    else:
        assert r.status_code == 200 and r.json()["path_hash_mode"] == 2


async def _unanswered_save(c, extra, mc, monkeypatch, **update):
    """A save whose read-back got no answer; returns the read that works again."""
    real = mc.commands.send_appstart
    monkeypatch.setattr(mc.commands, "send_appstart", AsyncMock(return_value=None))
    body = {"confirm": True, "device": extra.device, "update": update}
    assert (await c.patch(f"{extra.url}/config", json=body)).status_code == 502
    return real


async def test_another_radio_found_while_asking_again_is_left_alone(
    extra,
    profile,  # noqa: F811
    monkeypatch,
):
    mc = profile.links[extra.rid].mc
    async with client() as c:
        real = await _unanswered_save(c, extra, mc, monkeypatch, name="Backpack")

        async def another():
            result = await real()
            mc.self_info["public_key"] = "cd" * 32
            return result

        monkeypatch.setattr(mc.commands, "send_appstart", another)
        n = len(extra.radio.changed)
        body = {"confirm": True, "device": extra.device, "update": {"name": "Other"}}
        r = await c.patch(f"{extra.url}/config", json=body)
    assert r.status_code == 409 and "Nothing was done" in r.json()["detail"], r.text
    assert len(extra.radio.changed) == n


async def test_a_new_name_is_kept_whatever_asked_the_radio_again(
    extra,
    profile,  # noqa: F811
    monkeypatch,
):
    """A send reads the settings again too: the list then has the name that went on air."""
    conn = profile.links[extra.rid]
    async with client() as c:
        real = await _unanswered_save(c, extra, conn.mc, monkeypatch, name="Backpack")
    row = await store.get_radio(extra.rid)
    assert row is not None and row["name"] != "Backpack"
    monkeypatch.setattr(conn.mc.commands, "send_appstart", real)
    async with conn.runtime.radio_operation("send") as mc:
        assert await settings_read_again(mc)
    row = await store.get_radio(extra.rid)
    assert row is not None and row["name"] == "Backpack"


@pytest.mark.parametrize("what", ["advertise", "autoadd"])
async def test_the_name_is_kept_when_another_control_reads_it(
    extra,
    profile,  # noqa: F811
    monkeypatch,
    what,
):
    conn = profile.links[extra.rid]
    async with client() as c:
        real = await _unanswered_save(c, extra, conn.mc, monkeypatch, name="Backpack")
        monkeypatch.setattr(conn.mc.commands, "send_appstart", real)
        if what == "autoadd":
            now = (await c.get(f"{extra.url}/autoadd")).json()
            seen = {k: now[k] for k in ("config", "max_hops", "adds_every_type")}
            body = {"confirm": True, "device": extra.device, "seen": seen, "overwrite_oldest": True}
            assert (await c.post(f"{extra.url}/autoadd", json=body)).status_code == 200
        else:
            body = {"confirm": True, "device": extra.device, "mode": "flood", "location": "off"}
            r = await c.post(f"{extra.url}/advertise", json=body)
            assert r.status_code == 200, r.text
    row = await store.get_radio(extra.rid)
    assert row is not None and row["name"] == "Backpack"


@pytest.mark.parametrize("gone", ["link", "noted"])
async def test_a_dropped_link_does_not_answer_with_what_it_said_before(
    extra,
    profile,  # noqa: F811
    monkeypatch,
    gone,
):
    conn = profile.links[extra.rid]
    async with client() as c:
        assert (await c.get(f"{extra.url}/config")).status_code == 200
        if gone == "link":
            monkeypatch.setattr(type(conn.mc), "is_connected", False)
        else:
            monkeypatch.setattr(conn._lost, "is_set", lambda: True)
        r = await c.get(f"{extra.url}/config")
    assert conn.online and conn.ready  # its loop has not looked yet
    assert r.status_code == 423 and "offline" in r.json()["detail"], r.text


async def test_gone_offline_while_the_page_asked(extra, profile, monkeypatch):  # noqa: F811
    conn = profile.links[extra.rid]
    real = radio_controls._target

    async def target(radio_id):
        found = await real(radio_id)
        monkeypatch.setattr(conn, "mc", None)
        return found

    monkeypatch.setattr(radio_controls, "_target", target)
    async with client() as c:
        r = await c.get(f"{extra.url}/config")
    assert r.status_code == 423, r.text


async def test_one_khz_is_a_change(extra):
    async with client() as c:
        now = (await c.get(f"{extra.url}/config")).json()["radio"]
        body = {"confirm": True, "device": extra.device}

        async def change(before, **new):
            update = {"radio": {**before, **new}, "radio_before": before}
            return await c.patch(f"{extra.url}/config", json={**body, "update": update})

        for freq in (915.001, 910.527, 869.618, 902.003):
            r = await change(now, freq=freq)
            assert r.status_code == 200, r.text
            assert round(r.json()["radio"]["freq"] * 1000) == round(freq * 1000)
            r = await change({**now, "freq": freq - 0.001}, sf=9)  # read before that change
            assert r.status_code == 409, r.text
            now = {**now, "freq": freq}


async def test_an_ignored_khz_is_reported(extra, monkeypatch):
    real = extra.radio._dispatch
    monkeypatch.setattr(
        extra.radio, "_dispatch", lambda code, f: extra.radio._ok() if code == 11 else real(code, f)
    )
    async with client() as c:
        now = (await c.get(f"{extra.url}/config")).json()["radio"]
        update = {"radio": {**now, "freq": now["freq"] + 0.001}}
        r = await c.patch(
            f"{extra.url}/config", json={"confirm": True, "device": extra.device, "update": update}
        )
    assert r.status_code == 502, r.text


async def test_a_save_never_answers_with_an_unsure_path_hash_size(
    extra,
    profile,  # noqa: F811
    monkeypatch,
):
    conn = profile.links[extra.rid]
    conn.path_hash_mode, conn.path_hash_mode_supported = 0, True
    read = AsyncMock(return_value=None)
    monkeypatch.setattr("app.services.radio_commands.read_path_hash_mode", read)
    onair.writing(conn.mc, onair.PATH)
    body = {"confirm": True, "device": extra.device, "update": {"name": "Backpack"}}
    async with client() as c:
        r = await c.patch(f"{extra.url}/config", json=body)
        assert r.status_code == 502 and "path hash size" in r.json()["detail"], r.text
        read.return_value = 2
        r = await c.patch(f"{extra.url}/config", json=body)
    assert r.status_code == 200 and r.json()["path_hash_mode"] == 2


async def test_the_server_never_sets_overwrite_on_another_radio(extra, monkeypatch):
    monkeypatch.setattr(settings, "load_with_autoevict", True)
    monkeypatch.setattr(settings, "othex_protect_radio", False)
    async with client() as c:
        now = (await c.get(f"{extra.url}/autoadd")).json()
        assert now["server_sets_overwrite"] is False
        seen = {k: now[k] for k in ("config", "max_hops", "adds_every_type")}
        body = {"confirm": True, "device": extra.device, "seen": seen, "overwrite_oldest": True}
        r = await c.post(f"{extra.url}/autoadd", json=body)
    assert r.status_code == 200 and r.json()["server_sets_overwrite"] is False


GOOD = {"freq": 910.525, "bw": 62.5, "sf": 7, "cr": 5}


@pytest.mark.parametrize(
    "update",
    [
        {"tx_power": -1},
        {"lat": 90.5},
        {"lon": -181},
        {"radio": {"freq": 0, "bw": 62.5, "sf": 7, "cr": 5}},
        {"radio": {"freq": 910.525, "bw": 62.5, "sf": 300, "cr": 5}},
        {"radio": {"freq": 915.0006, "bw": 62.5, "sf": 7, "cr": 5}},
        {"radio": {"freq": 910.525, "bw": 0.0004, "sf": 7, "cr": 5}},
        {"radio": {"freq": 910.525, "bw": 0.0009999, "sf": 7, "cr": 5}},
        {"radio": {"freq": 915.0000005, "bw": 250, "sf": 7, "cr": 5}},
        {"radio": GOOD, "radio_before": {"freq": 1e306, "bw": 62.5, "sf": 7, "cr": 5}},
        {"radio": GOOD, "radio_before": {"freq": -1, "bw": 62.5, "sf": 7, "cr": 5}},
    ],
)
async def test_values_no_radio_can_take_are_refused_first(extra, update):
    body = {"confirm": True, "device": extra.device, "update": {"name": "Other", **update}}
    async with client() as c:
        r = await c.patch(f"{extra.url}/config", json=body)
    assert r.status_code == 422 and extra.radio.changed == []
