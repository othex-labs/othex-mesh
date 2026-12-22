"""Othex 1.2.0 mesh stats views: node stats, hops, delivery, repeaters, watch,
likely route, diagnostics and the signal-history adverts.

Everything is read from the app's own database, filled here by hand or through
the capture queue; nothing goes on air. Nodes are fictional, placed in open ocean.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing

import httpx
import pytest
from fastapi import FastAPI

from app.othex import meshobs, meshstats, meshwatch, msgdelete, nodemeta, paths
from tests.othex.test_meshobs import SENDER, advert_body


def key(prefix: str) -> str:
    return (prefix + "0" * 64)[:64]


R1 = key("aa11")
R2 = key("bb22")
TWIN = key("cc33")
GAUGE = key("dd44")
ME = {"public_key": key("4d"), "name": "Deck Radio", "type": 1, "lat": -40.3456, "lon": -130.4567}

CONTACTS = [
    (SENDER, "Buoy Seven", 1, -40.00, -130.10),
    (R1, "Swell Relay", 2, -40.10, -130.20),
    (R2, "Kelp Relay", 2, -40.20, -130.30),
    (TWIN, "Buoy Seven", 1, -40.05, -130.15),
    (GAUGE, "Tide Gauge", 1, -40.06, -130.16),
]

NOW = 1_900_000_000


def advert(path_hex: str = "", salt: int = 0) -> str:
    """A signed flood advert with 1-byte hops; ``salt`` makes each one a different packet."""
    header = (4 << 2) | 1
    return bytes([header, len(path_hex) // 2]).hex() + path_hex + advert_body(stamp=salt)


def heard(data_hex: str, at: int, snr: float = 5.0, rssi: int = -90) -> dict:
    return {"timestamp": at, "data": data_hex, "snr": snr, "rssi": rssi}


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
async def st(test_db, monkeypatch):
    meshobs.reset_cache()
    meshstats.reset_cache()
    nodemeta.reset_cache()
    for mod in (meshobs, paths, nodemeta):
        monkeypatch.setattr(mod, "db", test_db)
    monkeypatch.setattr(meshobs, "_self_node", lambda: dict(ME))
    monkeypatch.setattr(meshobs, "_now", lambda: float(NOW))
    monkeypatch.setattr(meshobs, "_capturing", True)
    clock = Clock()
    monkeypatch.setattr(meshstats, "_monotonic", clock)
    async with test_db.tx() as conn:
        for k, name, typ, lat, lon in CONTACTS:
            await conn.execute(
                "INSERT INTO contacts (public_key, name, type, lat, lon, last_seen)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (k, name, typ, lat, lon, NOW - 60),
            )
    await meshobs.ensure_schema()
    yield clock
    meshobs.reset_cache()
    meshstats.reset_cache()
    nodemeta.reset_cache()


async def capture(*events: dict) -> None:
    for e in events:
        meshobs.offer(e)
    await meshobs.flush()


async def four_adverts() -> None:
    """Buoy Seven heard four times today: via R1, via R1+R2, via R1, then directly."""
    await capture(
        heard(advert("aa", 1), NOW - 3000, snr=4.0, rssi=-95),
        heard(advert("aabb", 2), NOW - 2000, snr=2.0, rssi=-104),
        heard(advert("aa", 3), NOW - 1000, snr=3.0, rssi=-99),
        heard(advert("", 4), NOW - 500, snr=7.0, rssi=-80),
    )


async def put(test_db, sql: str, *rows: tuple) -> None:
    async with test_db.tx() as conn:
        for r in rows:
            await conn.execute(sql, r)


DM_SQL = (
    "INSERT INTO othex_dm_delivery (message_id, contact_key, sent_ms, last_sent_ms, acked_ms,"
    " rtt_ms, attempts, hops) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)
DAILY_SQL = (
    "INSERT INTO othex_stats_daily (day, key, metric, n, p50, min, max, avg)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)


def client() -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(meshstats.router, prefix="/api/othex")
    app.include_router(paths.router, prefix="/api/othex")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


# ---------------------------------------------------------------- the rules


def test_quiet_rule():
    assert meshstats.quiet_threshold(None) == 24 * 3600  # no usual gap yet
    assert meshstats.quiet_threshold(600) == 2 * 3600  # at least two hours
    assert meshstats.quiet_threshold(4 * 3600) == 12 * 3600  # three usual gaps
    q = meshstats._quiet(NOW - 7201, 600, NOW)
    assert q["quiet"] is True and q["silent_for_s"] == 7201 and q["quiet_after_s"] == 7200
    assert meshstats._quiet(NOW - 7201, 600, NOW, after=8000)["quiet"] is False
    assert meshstats._quiet(None, None, NOW)["quiet"] is False


def test_diagnostic_keys_are_cut_to_four_bytes():
    assert meshstats.short_key(R1) == "aa110000" and meshstats.short_key(None) is None


@pytest.mark.parametrize(
    "url",
    [
        "nodes/nothex/stats",
        f"nodes/{SENDER[:-1]}/stats",
        f"nodes/{SENDER}/stats?days=0",
        f"nodes/{SENDER}/stats?days=401",
        f"nodes/{SENDER}/stats?days=two",
        "network/hops?hours=0",
        "network/hops?hours=169",
        "network/delivery?days=366",
        "repeaters/activity?days=31",
        f"nodes/{SENDER}/likely-route?days=31",
        "nodes/zz/likely-route",
    ],
)
async def test_inputs_are_validated(st, url):
    async with client() as c:
        r = await c.get(f"/api/othex/{url}")
    assert r.status_code == 422


async def test_views_are_get_only(st):
    async with client() as c:
        for url in ("watch", "diagnostics", "network/hops", f"nodes/{SENDER}/stats"):
            assert (await c.post(f"/api/othex/{url}")).status_code == 405


# --------------------------------------------------------------- node stats


async def test_node_stats(st, test_db):
    await four_adverts()
    await put(
        test_db,
        DM_SQL,
        (1, SENDER, (NOW - 900) * 1000, (NOW - 900) * 1000, (NOW - 899) * 1000, 1500, 1, 1),
        (2, SENDER, (NOW - 800) * 1000, (NOW - 700) * 1000, None, None, 2, 1),  # lost
        (3, SENDER, (NOW - 30) * 1000, (NOW - 30) * 1000, None, None, 1, 1),  # may still come
    )
    async with client() as c:
        r = await c.get(f"/api/othex/nodes/{SENDER.upper()}/stats")
    assert r.status_code == 200
    body = r.json()
    assert body["public_key"] == SENDER and body["name"] == "Buoy Seven"
    assert body["days"] == 7 and body["detail_days"] == 7
    assert body["today"] == {
        "heard": 4,
        "packets": 4,
        "heard_by": 3,
        "carried": 0,
        "hops_median": 1.0,
    }
    (day,) = body["daily"]
    assert day["day"] == meshobs.day_of(NOW) and day["route_changes"] == 3
    assert body["hops"] == {"median": 1.0, "best": 0.0, "worst": 2.0, "n": 4}
    assert body["route_changes"] == 3
    assert body["repeaters"] == [
        {"public_key": R1, "name": "Swell Relay", "count": 3},
        {"public_key": R2, "name": "Kelp Relay", "count": 1},
    ]
    assert body["heard_by"][0] == {"public_key": R1, "name": "Swell Relay", "count": 2}
    assert body["snr"] == {"n": 1, "median": 7.0, "min": 7.0, "max": 7.0}  # heard directly
    assert body["rssi"]["median"] == -80.0
    assert body["last_active"] == NOW - 500
    assert body["usual_gap_s"] == 1000.0
    assert body["delivery"] == {
        "sent": 2,
        "acked": 1,
        "pending": 1,
        "rate": 0.5,
        "rtt_p50_ms": 1500,
        "attempts_avg": 1.5,
    }


async def test_answers_are_cached_for_thirty_seconds(st):
    await four_adverts()
    async with client() as c:
        url = f"/api/othex/nodes/{SENDER}/stats"
        assert (await c.get(url)).json()["today"]["heard"] == 4
        await capture(heard(advert("bb", 9), NOW - 100))
        st.t += 29
        assert (await c.get(url)).json()["today"]["heard"] == 4
        st.t += 2
        assert (await c.get(url)).json()["today"]["heard"] == 5


async def test_unknown_node_has_empty_stats(st):
    async with client() as c:
        body = (await c.get(f"/api/othex/nodes/{key('ef')}/stats?days=400")).json()
    assert body["name"] is None and body["daily"] == [] and body["detail_days"] == 30
    assert body["hops"]["n"] == 0 and body["last_active"] is None
    assert body["delivery"]["rate"] is None


# ------------------------------------------------------------------ network


async def test_network_hops_by_hour(st):
    await four_adverts()
    async with client() as c:
        body = (await c.get("/api/othex/network/hops?hours=3")).json()
    assert body["hours"] == 3 and body["start"] % 3600 == 0
    assert body["total"] == 4 and body["hops"] == {"0": 1, "1": 2, "2": 1}
    assert body["p50"] == 1.0
    assert sum(b["total"] for b in body["buckets"]) == 4
    assert all(b["hour"] % 3600 == 0 for b in body["buckets"])


async def test_network_delivery_by_route_length(st, test_db):
    sent = (NOW - 3 * 86400) * 1000
    await put(
        test_db,
        DM_SQL,
        (1, SENDER, sent, sent, sent + 800, 800, 1, 1),
        (2, GAUGE, sent, sent, sent + 2400, 2400, 1, 2),
        (3, GAUGE, sent, sent, None, None, 3, 2),
        (4, TWIN, sent, sent, sent + 400, 400, 1, None),  # flood
        (5, TWIN, (NOW - 40 * 86400) * 1000, 0, None, None, 1, None),  # outside the window
    )
    async with client() as c:
        body = (await c.get("/api/othex/network/delivery")).json()
    assert body["days"] == 30 and body["sent"] == 4 and body["acked"] == 3
    assert body["rate"] == 0.75 and body["rtt_p50_ms"] == 800 and body["pending"] == 0
    assert [(h["hops"], h["sent"], h["acked"]) for h in body["by_hops"]] == [
        (1, 1, 1),
        (2, 2, 1),
        (None, 1, 1),
    ]
    assert body["daily"] == [
        {"day": meshobs.day_of(NOW - 3 * 86400), "sent": 4, "acked": 3, "rate": 0.75}
    ]


async def test_deleted_dms_leave_the_delivery_stats(st, test_db, monkeypatch):
    sent = (NOW - 3 * 86400) * 1000
    await put(
        test_db,
        DM_SQL,
        (1, GAUGE, sent, sent, sent + 800, 800, 1, 1),
        (2, GAUGE, sent, sent, None, None, 3, 1),  # deleted from the archive
    )
    monkeypatch.setattr(msgdelete, "_deleted", {2})
    async with client() as c:
        net = (await c.get("/api/othex/network/delivery")).json()
        node = (await c.get(f"/api/othex/nodes/{GAUGE}/stats")).json()
    assert (net["sent"], net["acked"], net["rate"]) == (1, 1, 1.0)
    assert (node["delivery"]["sent"], node["delivery"]["rate"]) == (1, 1.0)


# ---------------------------------------------------------------- repeaters


async def test_repeater_activity_and_gone_quiet(st, test_db):
    await four_adverts()
    old = meshobs.day_of(NOW - 3 * 86400)
    gone = key("ab")  # a relay only the daily rows remember
    await put(
        test_db,
        DAILY_SQL,
        (old, gone, "carried", 5, None, None, None, None),
        (old, gone, "seen", 5, None, NOW - 3 * 86400 - 600, NOW - 3 * 86400, None),
        (old, gone, "gap", 4, 600, 500, 700, 600),
        (old, gone, "snr", 3, 1.5, 1.0, 2.0, 1.5),
    )
    async with client() as c:
        body = (await c.get("/api/othex/repeaters/activity")).json()
    assert body["days"] == 7 and body["quiet"] == 1
    quiet, swell, kelp = body["repeaters"]
    assert swell["public_key"] == R1 and swell["name"] == "Swell Relay"
    assert swell["carried"] == 3 and swell["last_hop"] == 2 and swell["quiet"] is False
    assert swell["last_active"] == NOW - 1000
    assert kelp["public_key"] == R2 and kelp["carried"] == 1 and kelp["quiet"] is False
    assert quiet["public_key"] == gone and quiet["name"] is None and quiet["carried"] == 5
    assert quiet["usual_gap_s"] == 600.0 and quiet["quiet_after_s"] == 7200
    assert quiet["quiet"] is True and quiet["silent_for_s"] == 3 * 86400
    assert quiet["snr_trend"] == [{"day": old, "snr": 1.5}]
    assert GAUGE not in {r["public_key"] for r in body["repeaters"]}  # not a repeater


async def test_a_favorite_repeaters_own_quiet_time_counts_in_the_list(st, test_db):
    await four_adverts()
    await nodemeta.save_meta(R1, True, None, 900)  # last heard 1000 s ago
    await nodemeta.save_meta(R2, True, None, 900)
    await nodemeta.save_meta(R2, False, None)  # no longer a favorite: automatic again
    async with client() as c:
        body = (await c.get("/api/othex/repeaters/activity")).json()
    swell, kelp = body["repeaters"]
    assert swell["public_key"] == R1 and swell["quiet_after_s"] == 900 and swell["quiet"] is True
    assert kelp["public_key"] == R2 and kelp["quiet_after_s"] != 900 and kelp["quiet"] is False
    assert body["quiet"] == 1


# -------------------------------------------------------------------- watch


async def test_favorites_are_the_watch_list(st, test_db):
    await four_adverts()
    async with test_db.tx() as conn:
        await conn.execute(
            "UPDATE contacts SET last_seen = ? WHERE public_key = ?", (NOW - 5 * 86400, TWIN)
        )
        await conn.execute(
            "UPDATE contacts SET last_seen = ? WHERE public_key = ?", (NOW - 3 * 3600, GAUGE)
        )
    for k in (SENDER, TWIN, GAUGE, key("ef")):
        await nodemeta.save_meta(k, True, None)
    await nodemeta.save_meta(GAUGE, None, None, 3600)
    await nodemeta.save_meta(R1, None, "not watched")
    async with client() as c:
        body = (await c.get("/api/othex/watch")).json()
    nodes = {n["public_key"]: n for n in body["nodes"]}
    assert set(nodes) == {SENDER, TWIN, GAUGE, key("ef")}
    assert body["quiet"] == 2
    buoy = nodes[SENDER]
    assert buoy["state"] == "ok" and buoy["packets_today"] == 4 and buoy["heard_by_today"] == 3
    assert buoy["last_active"] == NOW - 60  # the contact list heard it later
    assert nodes[TWIN]["state"] == "quiet" and nodes[TWIN]["quiet_after_s"] == 24 * 3600
    gauge = nodes[GAUGE]
    assert gauge["state"] == "quiet" and gauge["quiet_after_set"] == 3600
    assert gauge["quiet_after_s"] == 3600 and gauge["quiet_since"] is None
    assert nodes[key("ef")]["state"] == "unknown" and nodes[key("ef")]["name"] is None


async def test_a_thousand_nodes_at_once(st):
    await four_adverts()
    keys = [R1, *(f"{i:064x}" for i in range(1, 1200))]
    assert (R1, "carried") in await meshstats.today_for(keys)
    await meshstats._unrolled(keys, meshstats._now(), ("2020-01-01", "0"))
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 1000)  # as most builds have it
        conn.execute("CREATE TABLE obs (repeaters_json TEXT)")
        conn.execute("INSERT INTO obs VALUES (?)", (keys[-1],))
        query = f"SELECT COUNT(*) FROM obs WHERE {meshstats._carried(keys)}"
        assert conn.execute(query, keys).fetchone() == (1,)


async def test_today_for_some_nodes_matches_the_whole_day(st):
    await four_adverts()
    await capture(heard(advert("bb", 9), NOW - 100))
    whole = await meshstats.today()
    for keys in ([SENDER], [R1, R2], [GAUGE]):
        part = await meshstats.today_for(keys)
        assert part == {km: s for km, s in whole.items() if km[0] in keys}
    assert (R1, "carried") in await meshstats.today_for([R1])
    assert await meshstats.today_for([]) == {}


async def test_starred_chats_get_their_day_and_the_watch_reads_only_its_nodes(
    st, test_db, monkeypatch
):
    await four_adverts()
    async with test_db.tx() as conn:  # starred in the chat list
        await conn.execute(
            "UPDATE contacts SET favorite = 1 WHERE public_key IN (?, ?)", (SENDER, GAUGE)
        )
    await nodemeta.save_meta(GAUGE, True, None)  # also on the watch list

    async def whole_day():
        raise AssertionError("the watch read the whole day")

    monkeypatch.setattr(meshstats, "today", whole_day)
    async with client() as c:
        body = (await c.get("/api/othex/watch")).json()
    assert [n["public_key"] for n in body["nodes"]] == [GAUGE]
    assert body["chats"] == [{"public_key": SENDER, "packets_today": 4, "heard_by_today": 3}]


async def test_no_favorites_reads_nothing(st, monkeypatch):
    async def no_reads(*_a, **_k):
        raise AssertionError("read with nothing to watch")

    monkeypatch.setattr(meshstats, "today", no_reads)
    monkeypatch.setattr(meshobs, "obs_between", no_reads)
    monkeypatch.setattr(meshwatch, "_last_heard_any", no_reads)
    assert await meshstats.watch_list() == []
    assert await meshwatch.check() == []
    async with client() as c:
        assert (await c.get("/api/othex/watch")).json() == {"nodes": [], "chats": [], "quiet": 0}


# ------------------------------------------------------------- likely route


async def test_likely_route_from_what_was_heard(st):
    await four_adverts()
    async with client() as c:
        body = (await c.get(f"/api/othex/nodes/{SENDER}/likely-route")).json()
    assert body["source"] == "heard" and body["heard"] == 4 and body["days"] == 7
    route = body["route"]
    assert route["path"] == "aa" and route["hops"] == 1 and route["count"] == 2
    assert route["share"] == 0.5 and route["last_at"] == NOW - 1000
    assert route["ambiguous"] is False
    assert route["repeaters"] == [{"prefix": "aa", "public_key": R1, "name": "Swell Relay"}]
    assert [a["path"] for a in body["alternatives"]] == ["", "aabb"]
    assert body["alternatives"][1]["repeaters"][1]["public_key"] == R2


async def test_likely_route_falls_back_to_advert_paths(st, test_db):
    await put(
        test_db,
        "INSERT INTO contact_advert_paths (public_key, path_hex, path_len, first_seen,"
        " last_seen, heard_count) VALUES (?, ?, ?, ?, ?, ?)",
        (GAUGE, "bb", 1, NOW - 900, NOW - 100, 3),
        (GAUGE, "ee", 1, NOW - 900, NOW - 200, 1),
        *((GAUGE, f"0{i}", 1, NOW - 900, NOW - 300, 1) for i in range(1, 5)),  # not shown
        (GAUGE, "aa", 1, NOW - 90 * 86400, NOW - 30 * 86400, 50),  # before the window
    )
    async with client() as c:
        body = (await c.get(f"/api/othex/nodes/{GAUGE}/likely-route")).json()
        none = (await c.get(f"/api/othex/nodes/{TWIN}/likely-route")).json()
    assert body["source"] == "adverts" and body["heard"] == 0
    assert body["route"]["path"] == "bb" and body["route"]["share"] == 0.375  # 3 of 8
    assert body["route"]["repeaters"][0]["public_key"] == R2
    assert body["route"]["ambiguous"] is False
    alt = body["alternatives"][0]
    assert len(body["alternatives"]) == 4 and alt["path"] == "ee" and alt["share"] == 0.125
    assert alt["ambiguous"] is True and alt["repeaters"][0]["public_key"] is None
    assert none == {
        "public_key": TWIN,
        "days": 7,
        "source": "none",
        "heard": 0,
        "route": None,
        "alternatives": [],
    }


# -------------------------------------------------------------- diagnostics


async def test_diagnostics_are_safe_to_share(st, test_db):
    await four_adverts()
    async with test_db.tx() as conn:
        await conn.execute(
            "INSERT INTO messages (type, conversation_key, text, received_at, outgoing)"
            " VALUES ('PRIV', ?, 'meet at the north buoy', ?, 1)",
            (SENDER, NOW),
        )
    async with client() as c:
        body = (await c.get("/api/othex/diagnostics")).json()
    text = json.dumps(body)
    assert not re.search(r"[0-9a-fA-F]{64}", text)
    assert "north buoy" not in text and "Buoy Seven" not in text
    assert "self" not in body  # nothing of our own radio: no key, no position
    assert ME["public_key"][:8] not in text and "-40.3" not in text and "-130.5" not in text
    assert body["contacts"] == {"total": 5, "by_type": {"1": 3, "2": 2}}
    assert body["today"]["heard"] == 4 and body["today"]["hops_p50"] == 1.0
    assert body["today"]["top_carriers"][0] == {"key": R1[:8], "carried": 3}
    assert body["tables"]["observations"]["count"] == 4
    assert body["obs_keep_days"] == 30 and body["capture"]["written"] >= 4
    assert isinstance(body["analyzer_lookups"], bool)


# ----------------------------------------------------------- signal history


async def test_signal_history_carries_advert_sightings(st):
    await four_adverts()
    async with client() as c:
        body = (await c.get(f"/api/othex/nodes/{SENDER}/signal-history")).json()
        relay = (await c.get(f"/api/othex/nodes/{R1}/signal-history")).json()
    assert [a["hops"] for a in body["adverts"]] == [1, 2, 1, 0]
    first = body["adverts"][0]
    assert first == {
        "at": NOW - 3000,
        "hops": 1,
        "route": "flood",
        "snr": 4.0,
        "rssi": -95,
        "last_hop_key": R1,
        "radio_id": None,
    }
    assert body["adverts_truncated"] is False
    assert body["rssi"]["7d"] == {"n": 1, "median": -80.0, "min": -80.0, "max": -80.0}
    assert relay["adverts"] == [] and relay["rssi"]["30d"]["n"] == 2
    assert relay["rssi"]["30d"]["median"] == -97.0
