"""Othex 1.2.0 watch: favorites that go quiet and come back (toast + opt-in push).

Pushes go to a fake push service; nothing goes on air. Nodes are fictional,
placed in open ocean.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import pytest
from fastapi import FastAPI

from app.othex import meshobs, meshstats, meshwatch, nodemeta, paths, push_alerts
from app.push import manager as push_manager_module
from app.repository import push_subscriptions as push_subs_repo


def key(prefix: str) -> str:
    return (prefix + "0" * 64)[:64]


GAUGE = key("dd44")
BUOY = key("5e")
NOW = 1_900_000_000
PHONE = "https://push.example.test/phone"
LAPTOP = "https://push.example.test/laptop"


@pytest.fixture
async def watch(test_db, monkeypatch):
    for mod in (meshobs, paths, nodemeta, push_alerts, push_subs_repo):
        monkeypatch.setattr(mod, "db", test_db)
    meshobs.reset_cache()
    meshstats.reset_cache()
    nodemeta.reset_cache()
    monkeypatch.setattr(meshobs, "_now", lambda: float(NOW))
    monkeypatch.setattr(meshobs, "_self_node", lambda: None)
    events: list[dict] = []
    from app import websocket

    monkeypatch.setattr(
        websocket,
        "broadcast_event",
        lambda t, d, **_k: events.append(d) if t == meshwatch.EVENT else None,
    )
    async with test_db.tx() as conn:
        for k, name, seen in ((GAUGE, "Tide Gauge", NOW - 3 * 3600), (BUOY, "Buoy Seven", NOW)):
            await conn.execute(
                "INSERT INTO contacts (public_key, name, type, lat, lon, last_seen)"
                " VALUES (?, ?, 1, -40.1, -130.2, ?)",
                (k, name, seen),
            )
    await meshobs.ensure_schema()
    await nodemeta.save_meta(GAUGE, True, None, 3600)
    yield events
    meshobs.reset_cache()
    meshstats.reset_cache()
    nodemeta.reset_cache()


async def heard_someone(test_db, at: int = NOW - 60) -> None:
    async with test_db.tx() as conn:
        await conn.execute(
            "INSERT INTO othex_obs (at, ptype, route, hops, path_hex, src_key, last_hop_key)"
            " VALUES (?, 'ADVERT', 'flood', 0, '', ?, ?)",
            (at, BUOY, BUOY),
        )


@pytest.fixture
def watch_now(monkeypatch):
    """Moves the clock: ``watch_now(t)``."""

    def move(t: int) -> None:
        monkeypatch.setattr(meshobs, "_now", lambda: float(t))

    return move


async def heard_again(test_db, watch_now, after: int = 600) -> None:
    """The gauge is heard ``after`` seconds past the quiet mark (the clock moves on)."""
    watch_now(NOW + after)
    async with test_db.tx() as conn:
        await conn.execute(
            "UPDATE contacts SET last_seen = ? WHERE public_key = ?", (NOW + after - 5, GAUGE)
        )
    meshstats.reset_cache()


async def device(endpoint: str, nodes: bool | None) -> dict:
    sub = await push_subs_repo.PushSubscriptionRepository.create(
        endpoint=endpoint, p256dh="p", auth="a", label=endpoint
    )
    await push_alerts.put_device_rules(
        push_alerts.DeviceRules(endpoint=endpoint, mode="important", nodes=nodes)
    )
    return sub


def fake_push():
    calls: list[dict] = []

    async def send(**kwargs):
        calls.append(kwargs)
        return 201

    return calls, (
        patch.object(push_manager_module, "send_push", side_effect=send),
        patch.object(push_manager_module, "get_vapid_private_key", return_value="key"),
    )


async def test_quiet_then_back_toasts_and_pushes_opted_in_devices(watch, test_db, watch_now):
    await heard_someone(test_db)
    await device(PHONE, True)
    await device(LAPTOP, None)  # never turned watch alerts on
    calls, (p1, p2) = fake_push()
    with p1, p2:
        (change,) = await meshwatch.check()
        assert change["state"] == "quiet" and change["public_key"] == GAUGE
        assert change["silent_for_s"] == 3 * 3600 and change["quiet_after_s"] == 3600
        assert await meshwatch.check() == []  # told once
        # marked from the moment it went quiet (last heard + its quiet time)
        assert (await nodemeta.get_meta(GAUGE))["quiet_since"] == NOW - 2 * 3600
        await heard_again(test_db, watch_now)
        (back,) = await meshwatch.check()
    assert back["state"] == "back" and back["quiet_for_s"] == 2 * 3600 + 600
    assert (await nodemeta.get_meta(GAUGE))["quiet_since"] is None
    assert [e["state"] for e in watch] == ["quiet", "back"]
    assert [c["subscription_info"]["endpoint"] for c in calls] == [PHONE, PHONE]
    quiet = json.loads(calls[0]["payload"])
    assert quiet == {
        "title": "Tide Gauge went quiet",
        "body": "Not heard for 3 h.",
        "tag": "othex-node-dd440000",
        "url_hash": f"#othex/node/{GAUGE}",
        "kind": "node",
    }
    assert json.loads(calls[1]["payload"])["title"] == "Tide Gauge is back"
    assert calls[0]["ttl"] == push_alerts.NODE_TTL


async def test_nothing_goes_quiet_while_nothing_is_heard(watch, test_db):
    assert await meshwatch.check() == []  # the radio heard nobody: not the node's fault
    await heard_someone(test_db, at=NOW - 3 * 3600 + 600)  # before its quiet time ran out
    meshstats.reset_cache()
    assert await meshwatch.check() == []
    await heard_someone(test_db)
    assert [c["state"] for c in await meshwatch.check()] == ["quiet"]
    assert len(watch) == 1


async def test_unfavorite_clears_the_mark_and_no_device_means_no_push(watch, test_db):
    await heard_someone(test_db)
    calls, (p1, p2) = fake_push()
    with p1, p2:
        assert len(await meshwatch.check()) == 1
    assert calls == []  # no device asked for watch alerts
    await nodemeta.save_meta(GAUGE, False, None)
    assert (await nodemeta.get_meta(GAUGE))["quiet_since"] is None
    meshstats.reset_cache()
    assert await meshwatch.check() == []


async def test_a_raised_quiet_time_is_no_back_without_a_packet(watch, test_db, watch_now):
    await heard_someone(test_db)
    assert [c["state"] for c in await meshwatch.check()] == ["quiet"]
    await nodemeta.save_meta(GAUGE, None, None, 6 * 3600)  # 1 h -> 6 h
    meshstats.reset_cache()
    assert await meshwatch.check() == []
    (item,) = (await meshstats.watch())["nodes"]
    assert item["state"] == "quiet" and item["quiet_since"] == NOW - 2 * 3600  # until heard
    watch_now(NOW - 3600)  # a clock set back: still no "back"
    meshstats.reset_cache()
    assert await meshwatch.check() == []
    await heard_again(test_db, watch_now)
    assert [c["state"] for c in await meshwatch.check()] == ["back"]
    assert [e["state"] for e in watch] == ["quiet", "back"]


async def test_a_usual_gap_moving_at_midnight_is_no_back(watch, test_db, watch_now):
    await nodemeta.save_meta(GAUGE, None, None, 0)  # quiet time from its usual gap
    day = meshobs.day_of(NOW - 86400)
    sql = "INSERT INTO othex_stats_daily (day, key, metric, n, p50) VALUES (?, ?, 'gap', 5, ?)"
    async with test_db.tx() as conn:
        await conn.execute(sql, (day, GAUGE, 600.0))  # quiet after 2 h
    await heard_someone(test_db)
    assert [c["state"] for c in await meshwatch.check()] == ["quiet"]
    async with test_db.tx() as conn:  # the 7-day window moves on: now quiet after 12 h
        await conn.execute("UPDATE othex_stats_daily SET p50 = ? WHERE key = ?", (4 * 3600, GAUGE))
    meshstats.reset_cache()
    assert await meshwatch.check() == []
    await heard_again(test_db, watch_now)
    assert [c["state"] for c in await meshwatch.check()] == ["back"]


async def test_a_cached_watch_does_not_mark_a_node_just_heard(watch, test_db):
    await heard_someone(test_db)
    assert (await meshstats.watch_list())[0]["state"] == "quiet"  # cached: silent 3 h
    async with test_db.tx() as conn:  # heard 3 s ago, the cache has not seen it
        await conn.execute(
            "INSERT INTO othex_obs (at, ptype, route, hops, path_hex, src_key, last_hop_key)"
            " VALUES (?, 'ADVERT', 'flood', 0, '', ?, ?)",
            (NOW - 3, GAUGE, GAUGE),
        )
    assert await meshwatch.check() == []
    assert (await nodemeta.get_meta(GAUGE))["quiet_since"] is None


@pytest.mark.parametrize("carried", [False, True])
async def test_heard_before_midnight_counts_before_the_rollup(watch, test_db, watch_now, carried):
    today = meshobs.day_bounds(meshobs.day_of(NOW))[0]
    watch_now(today + 1800)
    async with test_db.tx() as conn:
        await conn.execute(
            "UPDATE contacts SET last_seen = ? WHERE public_key = ?", (today - 5 * 3600, GAUGE)
        )
        # a minute before midnight: as the sender, or carried as a repeater
        await conn.execute(
            "INSERT INTO othex_obs (at, ptype, route, hops, path_hex, src_key, last_hop_key,"
            " repeaters_json) VALUES (?, 'TXT', 'flood', 1, 'dd', ?, ?, ?)",
            (
                today - 60,
                BUOY if carried else GAUGE,
                BUOY,
                json.dumps([GAUGE] if carried else []),
            ),
        )
    await heard_someone(test_db, at=today + 1700)
    assert await meshobs._get_setting(meshobs.ROLLED_SETTING) is None  # not rolled yet
    assert await meshwatch.check() == []  # silent 31 min, not 5.5 h
    (item,) = await meshstats.watch_list(fresh=True)
    assert item["last_active"] == today - 60 and item["state"] != "quiet"


async def test_a_row_written_after_the_rollup_counts_for_the_watch(watch, test_db, watch_now):
    today = meshobs.day_bounds(meshobs.day_of(NOW))[0]
    watch_now(today + 1800)
    async with test_db.tx() as conn:
        await conn.execute(
            "UPDATE contacts SET last_seen = ? WHERE public_key = ?", (today - 5 * 3600, GAUGE)
        )
    await heard_someone(test_db, at=today - 3 * 3600)
    await heard_someone(test_db, at=today + 1700)
    await meshobs.rollup_catch_up()  # yesterday rolled just after midnight
    assert await meshobs._get_setting(meshobs.ROLLED_SETTING) == meshobs.day_of(today - 1)
    async with test_db.tx() as conn:  # heard before midnight, written after the rollup
        await conn.execute(
            "INSERT INTO othex_obs (at, ptype, route, hops, path_hex, src_key, last_hop_key)"
            " VALUES (?, 'ADVERT', 'flood', 0, '', ?, ?)",
            (today - 60, GAUGE, GAUGE),
        )
    assert await meshwatch.check() == []  # silent 31 min, not 5.5 h
    (item,) = await meshstats.watch_list(fresh=True)
    assert item["last_active"] == today - 60 and item["state"] != "quiet"


async def test_a_rollup_finishing_during_the_watch_read_hides_nothing(
    watch, test_db, watch_now, monkeypatch
):
    today = meshobs.day_bounds(meshobs.day_of(NOW))[0]
    watch_now(today + 1800)
    async with test_db.tx() as conn:
        await conn.execute(
            "UPDATE contacts SET last_seen = ? WHERE public_key = ?", (today - 5 * 3600, GAUGE)
        )
    await heard_someone(test_db, at=today - 3 * 3600)
    async with test_db.tx() as conn:  # heard just before midnight, not rolled yet
        await conn.execute(
            "INSERT INTO othex_obs (at, ptype, route, hops, path_hex, src_key, last_hop_key)"
            " VALUES (?, 'ADVERT', 'flood', 0, '', ?, ?)",
            (today - 60, GAUGE, GAUGE),
        )
    real = meshstats._activity_for

    async def then_rolled(*args):  # the midnight rollup finishes right after this read
        out = await real(*args)
        await meshobs.rollup_catch_up()
        return out

    monkeypatch.setattr(meshstats, "_activity_for", then_rolled)
    (item,) = await meshstats.watch_list(fresh=True)
    assert item["last_active"] == today - 60 and item["state"] != "quiet"


async def test_a_packet_written_during_the_watch_read_is_no_false_quiet(
    watch, test_db, monkeypatch
):
    real = meshstats.watch_list

    async def then_heard(*args, **kwargs):  # the gauge's packet is flushed right after
        out = await real(*args, **kwargs)
        async with test_db.tx() as conn:
            await conn.execute(
                "INSERT INTO othex_obs (at, ptype, route, hops, path_hex, src_key, last_hop_key)"
                " VALUES (?, 'ADVERT', 'flood', 0, '', ?, ?)",
                (NOW - 3, GAUGE, GAUGE),
            )
        return out

    monkeypatch.setattr(meshstats, "watch_list", then_heard)
    assert await meshwatch.check() == []
    monkeypatch.setattr(meshstats, "watch_list", real)
    meshstats.reset_cache()
    assert await meshwatch.check() == []  # and no "back" either
    assert (await nodemeta.get_meta(GAUGE))["quiet_since"] is None


async def test_an_older_watch_read_stored_meanwhile_is_not_used_by_the_check(
    watch, test_db, monkeypatch
):
    await heard_someone(test_db)
    async with test_db.tx() as conn:  # the gauge relayed a packet 3 s ago
        await conn.execute(
            "INSERT INTO othex_obs (at, ptype, route, hops, path_hex, src_key, last_hop_key)"
            " VALUES (?, 'TXT', 'flood', 1, 'dd', ?, ?)",
            (NOW - 3, BUOY, GAUGE),
        )
    real = meshstats._rollup_marks
    day = meshobs.day_of(NOW)

    async def slower_read_lands(*args):  # a /watch read from before the relay stores now
        for key in (("today_for", GAUGE), ("today_for", day, GAUGE)):
            meshstats._cache[key] = (meshstats._monotonic() + 1, {})
        return await real(*args)

    monkeypatch.setattr(meshstats, "_rollup_marks", slower_read_lands)
    assert await meshwatch.check() == []
    assert (await nodemeta.get_meta(GAUGE))["quiet_since"] is None


async def test_midnight_during_the_watch_read_loses_nothing(watch, test_db, watch_now, monkeypatch):
    today = meshobs.day_bounds(meshobs.day_of(NOW))[0]
    watch_now(today - 1)  # 23:59:59
    async with test_db.tx() as conn:
        await conn.execute(
            "UPDATE contacts SET last_seen = ? WHERE public_key = ?", (today - 5 * 3600, GAUGE)
        )
        await conn.execute(  # the gauge relayed a packet at 23:59
            "INSERT INTO othex_obs (at, ptype, route, hops, path_hex, src_key, last_hop_key)"
            " VALUES (?, 'TXT', 'flood', 1, 'dd', ?, ?)",
            (today - 60, BUOY, GAUGE),
        )
    await heard_someone(test_db, at=today - 30)
    real = meshstats.contact_names

    async def past_midnight(*args, **kwargs):
        watch_now(today + 1)
        return await real(*args, **kwargs)

    monkeypatch.setattr(meshstats, "contact_names", past_midnight)
    assert await meshwatch.check() == []
    assert (await nodemeta.get_meta(GAUGE))["quiet_since"] is None


async def test_a_long_quiet_time_looks_back_that_far(watch, test_db):
    await nodemeta.save_meta(GAUGE, None, None, 14 * 86400)
    eight_days = NOW - 8 * 86400
    async with test_db.tx() as conn:
        await conn.execute(
            "UPDATE contacts SET last_seen = ? WHERE public_key = ?", (NOW - 20 * 86400, GAUGE)
        )
        await conn.execute(
            "INSERT INTO othex_stats_daily (day, key, metric, n, max) VALUES (?, ?, 'seen', 3, ?)",
            (meshobs.day_of(eight_days), GAUGE, eight_days),
        )
    await heard_someone(test_db)
    assert await meshwatch.check() == []  # relayed 8 days ago: inside its 14 days
    (item,) = await meshstats.watch_list(fresh=True)
    assert item["last_active"] == eight_days and item["state"] == "ok"


async def test_device_opt_in_is_kept_until_changed(watch):
    await device(PHONE, True)
    rules = push_alerts.DeviceRules(endpoint=PHONE, mode="all")
    assert (await push_alerts.put_device_rules(rules))["nodes"] is True  # left out: kept
    off = push_alerts.DeviceRules(endpoint=PHONE, mode="all", nodes=False)
    assert await push_alerts.put_device_rules(off) == {"mode": "all", "muted": 0, "nodes": False}
    assert await push_alerts.node_alert_endpoints() == set()
    with pytest.raises(ValueError):
        push_alerts.DeviceRules.model_validate({"endpoint": PHONE, "nodes": "yes"})


async def test_old_device_table_gains_the_opt_in(test_db, monkeypatch):
    monkeypatch.setattr(push_alerts, "db", test_db)
    async with test_db.tx() as conn:
        await conn.execute(
            "CREATE TABLE othex_push_device (endpoint TEXT PRIMARY KEY, mode TEXT NOT NULL"
            " DEFAULT 'all', muted TEXT NOT NULL DEFAULT '[]', updated_at INTEGER NOT NULL)"
        )
        await conn.execute("INSERT INTO othex_push_device VALUES ('x', 'all', '[]', 1)")
    assert await push_alerts.node_alert_endpoints() == set()
    assert (await push_alerts.load_device_prefs()) == {"x": {"mode": "all", "muted": []}}


def test_node_payload_words():
    quiet = json.loads(
        push_alerts.node_payload(
            {"public_key": GAUGE, "state": "quiet", "silent_for_s": 3 * 86400, "usual_gap_s": 900}
        )
    )
    assert quiet["title"] == f"Node {GAUGE[:8]} went quiet"
    assert quiet["body"] == "Not heard for 3 days (usually every 15 min)."
    back = json.loads(
        push_alerts.node_payload(
            {"public_key": GAUGE, "name": "Tide Gauge", "state": "back", "quiet_for_s": 7300}
        )
    )
    assert back["body"] == "Heard again; it had gone quiet 2 h ago."


async def test_install_runs_the_watch_in_the_lifespan(monkeypatch):
    ran = asyncio.Event()

    async def fake_check():
        ran.set()
        return []

    monkeypatch.setattr(meshwatch, "START_DELAY_SECONDS", 0)
    monkeypatch.setattr(meshwatch, "check", fake_check)
    app = FastAPI()
    meshwatch.install(app)
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(ran.wait(), 2)


async def test_an_unrolled_yesterday_counts_for_the_usual_gap(watch, test_db, watch_now):
    """A node heard every 10 minutes the day before yesterday and every six
    hours yesterday has a usual gap of hours. Just after midnight, before yesterday is
    rolled up, its raw rows still count: no false quiet at 00:01."""
    await nodemeta.save_meta(GAUGE, True, None, 0)  # back to the automatic quiet time
    today = meshobs.day_bounds(meshobs.day_of(NOW))[0]
    yesterday = meshobs.day_of(today - 1)
    before = meshobs.day_of(meshobs.day_bounds(yesterday)[0] - 1)
    watch_now(today + 60)  # 00:01
    async with test_db.tx() as conn:
        await conn.execute(
            "UPDATE contacts SET last_seen = ? WHERE public_key = ?", (today - 3 * 3600, GAUGE)
        )
        await conn.execute(
            "INSERT INTO othex_stats_daily (day, key, metric, n, p50, max) VALUES"
            " (?, ?, 'gap', 100, 600, 900)",
            (before, GAUGE),
        )
        for hour in (3, 9, 15, 21):  # yesterday, every six hours; last at 21:00
            await conn.execute(
                "INSERT INTO othex_obs (at, ptype, route, hops, path_hex, src_key, last_hop_key)"
                " VALUES (?, 'ADVERT', 'flood', 0, '', ?, ?)",
                (today - (24 - hour) * 3600, GAUGE, GAUGE),
            )
    await meshobs._set_setting(meshobs.ROLLED_SETTING, before)  # yesterday not rolled
    await heard_someone(test_db, at=today + 30)
    assert await meshwatch.check() == []
    (item,) = await meshstats.watch_list(fresh=True)
    assert item["usual_gap_s"] == (600 + 6 * 3600) / 2
    assert item["silent_for_s"] == 3 * 3600 + 60 and item["state"] != "quiet"
    assert (await nodemeta.get_meta(GAUGE))["quiet_since"] is None


async def test_days_the_rollup_fell_behind_on_still_count(watch, test_db, watch_now):
    """The rollup is two days behind; a favorite set to 48 h, last heard
    relaying 24h10m ago (the day before yesterday) and advertising four days ago, is not
    quiet: every day the daily rows do not show yet is read from the raw rows."""
    await nodemeta.save_meta(GAUGE, True, None, 48 * 3600)
    today = meshobs.day_bounds(meshobs.day_of(NOW))[0]
    watch_now(today + 300)  # 00:05
    relayed = today - 86400 - 300  # 23:55 the day before yesterday: 24h10m ago
    yesterday = meshobs.day_of(today - 1)
    two_back = meshobs.day_of(meshobs.day_bounds(yesterday)[0] - 1)
    three_back = meshobs.day_of(meshobs.day_bounds(two_back)[0] - 1)
    assert meshobs.day_of(relayed) == two_back
    async with test_db.tx() as conn:
        await conn.execute(
            "UPDATE contacts SET last_seen = ?, last_advert = ? WHERE public_key = ?",
            (today - 4 * 86400, today - 4 * 86400, GAUGE),
        )
        await conn.execute(
            "INSERT INTO othex_obs (at, ptype, route, hops, path_hex, src_key, last_hop_key,"
            " repeaters_json) VALUES (?, 'TXT', 'flood', 2, '', 'ff', 'ee', ?)",
            (relayed, f'["{GAUGE}"]'),
        )
    await meshobs._set_setting(meshobs.ROLLED_SETTING, three_back)  # two days behind
    await heard_someone(test_db, at=today + 200)
    (item,) = await meshstats.watch_list(fresh=True)
    assert item["silent_for_s"] == today + 300 - relayed
    assert item["state"] != "quiet"
    assert await meshwatch.check() == []
    assert (await nodemeta.get_meta(GAUGE))["quiet_since"] is None


async def test_today_read_across_midnight_keeps_to_its_own_day(watch, test_db, watch_now):
    """today_for(now=before midnight) read after midnight counts that day's rows only."""
    today = meshobs.day_bounds(meshobs.day_of(NOW))[0]
    async with test_db.tx() as conn:
        for at in (today - 120, today - 60, today + 30):
            await conn.execute(
                "INSERT INTO othex_obs (at, ptype, route, hops, path_hex, src_key, last_hop_key)"
                " VALUES (?, 'ADVERT', 'flood', 0, '', ?, ?)",
                (at, GAUGE, GAUGE),
            )
    watch_now(today + 60)  # midnight came while the read was on the way
    stats = await meshstats.today_for([GAUGE], now=today - 1, fresh=True)
    assert stats[(GAUGE, "packets")]["n"] == 2
    assert stats[(GAUGE, "seen")]["max"] == today - 60
