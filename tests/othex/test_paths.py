"""Othex hop resolution, heard-N-times grouping, graph edges and the analyzer proxy."""

from __future__ import annotations

import json
import time

import httpx
import pytest

from app.othex import analyzer, paths


def key(prefix: str) -> str:
    return (prefix + "0" * 64)[:64]


SENDER = {"public_key": key("5e"), "name": "Acme Base", "type": 1, "lat": 38.50, "lon": -97.60}
ME = {"public_key": key("4d"), "name": "Harbor Desk", "type": 1, "lat": 38.55, "lon": -97.55}

NEAR = {
    "public_key": key("aa11"),
    "name": "Ridge Relay",
    "type": 2,
    "lat": 38.60,
    "lon": -97.60,
    "last_seen": 1000,
}
MID = {
    "public_key": key("aa22"),
    "name": "Bay Relay",
    "type": 2,
    "lat": 39.50,
    "lon": -97.70,
    "last_seen": 3000,
}
FAR = {
    "public_key": key("aa33"),
    "name": "Far Relay",
    "type": 2,
    "lat": 40.70,
    "lon": -74.00,
    "last_seen": 5000,
}
LONELY_FAR = {
    "public_key": key("bb44"),
    "name": "Lonely Relay",
    "type": 2,
    "lat": 47.5,
    "lon": -97.6,
    "last_seen": 100,
}
NO_POS = {
    "public_key": key("cc55"),
    "name": "Unplaced Relay",
    "type": 2,
    "lat": None,
    "lon": None,
    "last_seen": 200,
}
CLIENT_AA = {
    "public_key": key("aa99"),
    "name": "Pocket Client",
    "type": 1,
    "lat": 38.5,
    "lon": -97.6,
    "last_seen": 9000,
}

CONTACTS = [SENDER, NEAR, MID, FAR, LONELY_FAR, NO_POS, CLIENT_AA]


def resolve(prefixes, sender=SENDER, receiver=ME, contacts=CONTACTS):
    index = paths.PrefixIndex(contacts)
    return paths.resolve_hops(prefixes, index.lookup, sender, receiver)


# ------------------------------------------------------------------ geometry


def test_distance_and_invalid_locations():
    d = paths.distance_km({"lat": 38.5, "lon": -97.6}, {"lat": 39.5, "lon": -97.6})
    assert 110 < d < 112
    assert paths.distance_km({"lat": 0, "lon": 0}, {"lat": 39.5, "lon": -97.4}) is None
    assert paths.distance_km({"lat": None, "lon": 1}, {"lat": 39.5, "lon": -97.4}) is None
    assert paths.distance_km(None, {"lat": 39.5, "lon": -97.4}) is None


def test_split_path_widths():
    assert paths.split_path("aabbcc", 3) == ["aa", "bb", "cc"]
    assert paths.split_path("AABBCCDD", 2) == ["aabb", "ccdd"]
    assert paths.split_path("aabbcc", None) == ["aa", "bb", "cc"]
    assert paths.split_path("", 0) == []
    assert paths.split_path("aabbc", 2) == []  # odd length: refuse to guess
    assert paths.split_path("aabbccddeeff00112233", 1) == []  # 10-byte hop is not a thing


# ---------------------------------------------------------------- resolution


def test_unique_prefix_resolves():
    hops = resolve(["aa11"])
    assert hops[0]["public_key"] == NEAR["public_key"]
    assert hops[0]["method"] == "unique"
    assert hops[0]["ambiguous"] is False
    assert 10 < hops[0]["distance_km"] < 12


def test_ambiguous_prefix_prefers_repeater_near_previous_hop():
    hops = resolve(["aa"])
    hop = hops[0]
    assert hop["public_key"] == NEAR["public_key"]
    assert hop["method"] == "nearest_previous"
    assert hop["ambiguous"] is True
    names = [c["name"] for c in hop["candidates"]]
    assert names[0] == "Ridge Relay"
    # Clients never relay, so they are never candidates.
    assert "Pocket Client" not in names


def test_far_candidate_rejected_over_250_km():
    hop = resolve(["aa"])[0]
    far = next(c for c in hop["candidates"] if c["name"] == "Far Relay")
    assert far["rejected"] is True
    assert "250 km" in far["reason"]
    mid = next(c for c in hop["candidates"] if c["name"] == "Bay Relay")
    assert mid["rejected"] is False


def test_only_candidate_over_250_km_leaves_hop_unresolved():
    hop = resolve(["bb"])[0]
    assert hop["public_key"] is None
    assert hop["name"] is None
    assert hop["candidates"][0]["rejected"] is True


def test_last_hop_checked_against_receiver():
    # No sender position: Far Relay can still not be the last hop before us.
    hop = resolve(["aa33"], sender=None)[0]
    assert hop["public_key"] is None
    assert hop["candidates"][0]["reason"].endswith("(over 250 km)")


def test_chain_anchors_on_previous_resolved_hop():
    # Sender far north: Bay Relay is nearer the sender than Ridge Relay.
    north_sender = {**SENDER, "lat": 39.7, "lon": -97.7}
    hops = resolve(["aa", "aa11"], sender=north_sender)
    assert hops[0]["name"] == "Bay Relay"
    assert hops[1]["name"] == "Ridge Relay"
    assert 95 < hops[1]["distance_km"] < 115


def test_unknown_sender_falls_back_to_receiver_side():
    hops = resolve(["aa"], sender=None)
    assert hops[0]["name"] == "Ridge Relay"
    assert hops[0]["method"] == "nearest_next"


def test_no_positions_falls_back_to_most_recent():
    hops = resolve(["aa"], sender=None, receiver=None)
    assert hops[0]["name"] == "Far Relay"
    assert hops[0]["method"] == "most_recent"


def test_unknown_prefix_is_empty_hop():
    hop = resolve(["ff"])[0]
    assert hop["public_key"] is None
    assert hop["candidates"] == []
    assert hop["ambiguous"] is False


# ------------------------------------------------------------- heard N times


def _obs(path, plen, at, snr=None, rssi=None):
    return {"path": path, "path_len": plen, "received_at": at, "snr": snr, "rssi": rssi}


def test_group_paths_heard_n_times():
    groups = paths.group_paths(
        [
            _obs("aa11", 2 // 2, 10, -2.0, -100),
            _obs("aa11", 1, 30, 6.5, -90),
            _obs("aa11", 1, 20, 1.0, -95),
            _obs("bb44aa11", 2, 15, -9.0, -115),
        ]
    )
    assert [g["heard_count"] for g in groups] == [3, 1]
    top = groups[0]
    assert top["first_heard"] == 10 and top["last_heard"] == 30
    assert top["snr"] == 6.5 and top["rssi"] == -90  # latest observation
    assert top["best_snr"] == 6.5


def test_group_paths_uses_the_hash_size_when_the_hop_count_is_missing():
    legacy = {"path": "aa11cc55", "received_at": 5}
    assert paths.group_paths([legacy])[0]["path_len"] == 4  # old rows: 1-byte hops
    assert paths.group_paths([legacy], hash_size=2)[0]["path_len"] == 2
    assert paths.group_paths([legacy], hash_size=3)[0]["path_len"] == 4  # does not divide


def test_group_paths_takes_a_missing_hop_count_from_the_same_path():
    groups = paths.group_paths([_obs("aa11cc55", 2, 10), {"path": "AA11CC55", "received_at": 11}])
    assert [(g["path_len"], g["heard_count"]) for g in groups] == [(2, 2)]
    # two different stored counts for the same bytes: no guess from siblings
    filled = paths.fill_hop_counts(
        [_obs("aa11cc55", 2, 1), _obs("aa11cc55", 4, 2), {"path": "aa11cc55"}], hash_size=2
    )
    assert [f["path_len"] for f in filled] == [2, 4, 2]


def test_fill_hop_counts_leaves_the_input_alone():
    raw = [{"path": "aa11", "received_at": 1}, "junk"]
    filled = paths.fill_hop_counts(raw, hash_size=2)
    assert filled == [{"path": "aa11", "received_at": 1, "path_len": 1}]
    assert "path_len" not in raw[0]


def test_build_path_report_incoming_channel_message():
    message = {
        "id": 7,
        "type": "CHAN",
        "conversation_key": "00" * 16,
        "sender_key": SENDER["public_key"],
        "sender_name": "Acme Base",
        "outgoing": 0,
        "paths": json.dumps(
            [
                _obs("aa", 1, 100, 4.0, -97),
                _obs("aa", 1, 101, 5.5, -95),
                _obs("cc55aa11", 2, 102, -7.0, -112),
            ]
        ),
    }
    report = paths.build_path_report(message, CONTACTS, ME, heard_rows=[], packet_hash="abc")
    assert report["heard_count"] == 3
    assert report["sender"]["name"] == "Acme Base"
    first, second = report["paths"]
    assert first["heard_count"] == 2
    assert first["hops"][0]["name"] == "Ridge Relay"
    assert first["hops"][-1]["snr"] == 5.5
    assert first["complete"] is True
    assert first["total_km"] > 10
    # Second path: a hop without a position breaks the distance chain.
    assert [h["name"] for h in second["hops"]] == ["Unplaced Relay", "Ridge Relay"]
    assert second["hops"][0]["distance_km"] is None
    assert second["complete"] is False


def test_build_path_report_direct_message_and_heard_by():
    message = {
        "id": 8,
        "type": "PRIV",
        "conversation_key": SENDER["public_key"],
        "sender_key": None,
        "outgoing": 0,
        "paths": json.dumps([_obs("", 0, 5, 9.0, -80)]),
    }
    rows = [{"radio": "Garage radio", "path": "aa", "snr": 3.0, "rssi": -99, "heard_at": 6}]
    report = paths.build_path_report(message, CONTACTS, ME, heard_rows=rows)
    assert report["sender"]["name"] == "Acme Base"
    direct = report["paths"][0]
    assert direct["hops"] == []
    assert direct["to_receiver_km"] > 0
    assert report["heard_by"][0]["radio"] == "Garage radio"


def test_bad_paths_json_is_soft():
    report = paths.build_path_report({"id": 1, "paths": "{nope"}, CONTACTS, None)
    assert report["paths"] == []
    assert report["receiver"]["name"] == "This radio"


# ---------------------------------------------------------------- graph


def test_graph_edges_weighted_and_snr_on_last_leg():
    advert_paths = [
        {
            "public_key": SENDER["public_key"],
            "path_hex": "aa11",
            "path_len": 1,
            "heard_count": 4,
            "last_seen": 50,
        },
    ]
    messages = [
        {
            "type": "CHAN",
            "sender_key": SENDER["public_key"],
            "outgoing": 0,
            "paths": json.dumps([_obs("aa11", 1, 60, 8.0), _obs("aa11", 1, 70, 6.0)]),
        },
        {
            "type": "CHAN",
            "sender_key": SENDER["public_key"],
            "outgoing": 1,
            "paths": json.dumps([_obs("aa11", 1, 80, 1.0)]),
        },
    ]
    graph = paths.build_graph(CONTACTS, advert_paths, messages, ME)
    edges = {(e["source"], e["target"]): e for e in graph["edges"]}
    a = edges[(SENDER["public_key"], NEAR["public_key"])]
    b = edges[(NEAR["public_key"], ME["public_key"])]
    assert a["count"] == 6 and b["count"] == 6  # 4 adverts + 2 incoming, echo skipped
    assert a["snr"] is None  # we never measure a remote leg
    assert b["snr"] == 7.0 and b["quality"] == "good"
    assert b["last_heard"] == 70
    assert any(n["is_self"] for n in graph["nodes"])


# ---------------------------------------------- which radio heard it (Othex)

TRUCK_KEY = key("7c")
TRUCK = {"public_key": TRUCK_KEY, "name": "Truck node", "type": 1, "lat": 38.62, "lon": -97.54}


def _row(path, plen, primary, kind="heard", label="Truck radio", pubkey=None, snr=None):
    return {
        "radio": label,
        "kind": kind,
        "path": path,
        "path_len": plen,
        "is_primary": primary,
        "radio_pubkey": pubkey,
        "snr": snr,
        "rssi": None,
        "heard_at": 1,
    }


def _incoming(paths_list):
    return {
        "id": 9,
        "type": "CHAN",
        "sender_key": SENDER["public_key"],
        "sender_name": "Acme Base",
        "outgoing": 0,
        "paths": json.dumps(paths_list),
    }


def test_path_heard_only_by_an_extra_radio_ends_at_that_radio():
    message = _incoming([_obs("aa", 1, 100, 4.0), _obs("aa", 1, 101, 4.5), _obs("cc55", 1, 102)])
    rows = [
        _row("AA", 1, False, pubkey=TRUCK_KEY.upper(), snr=4.0),
        _row("cc55", 1, True, label="Main radio"),
    ]
    report = paths.build_path_report(message, CONTACTS + [TRUCK], ME, heard_rows=rows)
    by_path = {p["path"]: p for p in report["paths"]}
    truck_end = by_path["aa"]["receiver"]
    assert truck_end["public_key"] == TRUCK_KEY and truck_end["name"] == "Truck radio"
    assert truck_end["lat"] == TRUCK["lat"]  # the extra radio's own position
    assert report["receiver"] == truck_end  # the most heard path
    assert by_path["cc55"]["receiver"]["public_key"] == ME["public_key"]
    expected = paths.distance_km(NEAR, TRUCK)
    assert by_path["aa"]["to_receiver_km"] == round(expected, 2)


def test_extra_radio_without_a_known_key_or_place_leaves_the_local_hop_out():
    message = _incoming([_obs("aa", 1, 100), _obs("bb44", 1, 101)])
    rows = [_row("aa", 1, False)]
    report = paths.build_path_report(message, CONTACTS, ME, heard_rows=rows)
    by_path = {p["path"]: p for p in report["paths"]}
    assert by_path["aa"]["receiver"]["name"] == "Truck radio"
    assert by_path["aa"]["receiver"]["public_key"] is None
    assert by_path["aa"]["to_receiver_km"] is None and not by_path["aa"]["complete"]
    # a path no radio row matches is not given to the main radio either
    assert by_path["bb44"]["receiver"]["name"] == "Unknown radio"
    assert by_path["bb44"]["receiver"]["public_key"] is None


def test_heard_row_without_a_hop_count_matches_a_two_byte_path():
    message = _incoming([_obs("aa11cc55", 2, 100, 4.0)])
    rows = [_row("aa11cc55", None, False, pubkey=TRUCK_KEY, snr=4.0)]
    report = paths.build_path_report(message, CONTACTS + [TRUCK], ME, heard_rows=rows)
    assert report["paths"][0]["receiver"]["public_key"] == TRUCK_KEY
    assert [h["name"] for h in report["paths"][0]["hops"]] == ["Ridge Relay", "Unplaced Relay"]
    # a stored count that differs is still a different path
    rows = [_row("aa11cc55", 4, False, pubkey=TRUCK_KEY)]
    report = paths.build_path_report(message, CONTACTS + [TRUCK], ME, heard_rows=rows)
    assert report["paths"][0]["receiver"]["name"] == "Unknown radio"


def test_send_through_an_extra_radio_starts_there():
    message = {"id": 3, "type": "CHAN", "outgoing": 1, "paths": json.dumps([_obs("aa", 1, 5)])}
    rows = [
        _row("", None, False, kind="sent", pubkey=TRUCK_KEY),
        _row("aa", 1, True, label="Main radio"),
    ]
    report = paths.build_path_report(message, CONTACTS + [TRUCK], ME, heard_rows=rows)
    assert report["sender"]["public_key"] == TRUCK_KEY
    assert report["receiver"]["public_key"] == ME["public_key"]
    assert [r["radio"] for r in report["heard_by"]] == ["Main radio"]  # 'sent' is not a hearing


def test_graph_puts_extra_radio_observations_on_that_radio():
    messages = [
        {
            "id": 1,
            "type": "CHAN",
            "sender_key": SENDER["public_key"],
            "outgoing": 0,
            "paths": json.dumps([_obs("aa11", 1, 60, 3.0)]),
        },
        {
            "id": 2,
            "type": "CHAN",
            "sender_key": SENDER["public_key"],
            "outgoing": 0,
            "paths": json.dumps([_obs("aa11", 1, 70, 9.0)]),
        },
    ]
    heard = {
        1: [_row("aa11", 1, False, pubkey=TRUCK_KEY)],
        2: [_row("aa11", 1, False)],  # no key known: no local hop at all
    }
    graph = paths.build_graph(CONTACTS, [], messages, ME, heard)
    edges = {(e["source"], e["target"]): e for e in graph["edges"]}
    assert (NEAR["public_key"], ME["public_key"]) not in edges
    leg = edges[(NEAR["public_key"], TRUCK_KEY)]
    assert leg["count"] == 1 and leg["snr"] == 3.0
    assert edges[(SENDER["public_key"], NEAR["public_key"])]["count"] == 2
    truck = next(n for n in graph["nodes"] if n["public_key"] == TRUCK_KEY)
    assert truck["name"] == "Truck radio" and truck["is_self"] is False
    # without heard-by rows the main radio heard it, as before
    plain = paths.build_graph(CONTACTS, [], messages, ME)
    assert (NEAR["public_key"], ME["public_key"]) in {
        (e["source"], e["target"]) for e in plain["edges"]
    }


def test_snr_quality_bands():
    assert paths.snr_quality(5) == "good"
    assert paths.snr_quality(-5) == "fair"
    assert paths.snr_quality(-5.1) == "poor"
    assert paths.snr_quality(None) == "unknown"


# --------------------------------------------------------------- endpoint


@pytest.fixture
async def path_db(test_db, monkeypatch):
    monkeypatch.setattr(paths, "db", test_db)
    monkeypatch.setattr(paths, "self_node", lambda: dict(ME))
    paths._graph_cache.clear()
    async with test_db.tx() as conn:
        for c in CONTACTS:
            await conn.execute(
                "INSERT INTO contacts (public_key, name, type, lat, lon, last_seen)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (c["public_key"], c["name"], c["type"], c["lat"], c["lon"], c.get("last_seen")),
            )
        await conn.execute(
            "INSERT INTO contact_advert_paths (public_key, path_hex, path_len, first_seen,"
            " last_seen, heard_count) VALUES (?, 'aa11', 1, 1, 9999999999, 3)",
            (SENDER["public_key"],),
        )
        cur = await conn.execute(
            "INSERT INTO messages (type, conversation_key, text, received_at, paths,"
            " outgoing, sender_name, sender_key) VALUES ('CHAN', ?, 'hello', 9999999990, ?,"
            " 0, 'Acme Base', ?)",
            ("00" * 16, json.dumps([_obs("aa", 1, 100, 2.0, -101)]), SENDER["public_key"]),
        )
        mid = cur.lastrowid
        await cur.close()
    yield test_db, mid
    paths._graph_cache.clear()


async def test_message_path_endpoint_without_heard_table(path_db):
    _, mid = path_db
    report = await paths.message_path(mid)
    assert report["message_id"] == mid
    assert report["heard_by"] == []
    assert report["packet_hash"] is None
    assert report["paths"][0]["hops"][0]["name"] == "Ridge Relay"


async def test_message_path_reads_the_hash_size_from_the_stored_packet(path_db):
    test_db, _ = path_db
    async with test_db.tx() as conn:
        cur = await conn.execute(
            "INSERT INTO messages (type, conversation_key, text, received_at, paths,"
            " outgoing, sender_name, sender_key) VALUES ('CHAN', ?, 'two-byte', 9999999991, ?,"
            " 0, 'Acme Base', ?)",
            ("00" * 16, json.dumps([{"path": "aa11cc55", "received_at": 7}]), SENDER["public_key"]),
        )
        mid = cur.lastrowid
        await cur.close()
        # flood group text, path byte 0x42: 2-byte hashes, 2 hops
        packet = bytes.fromhex("1542aa11cc55") + bytes(range(12))
        await conn.execute(
            "INSERT INTO raw_packets (timestamp, data, message_id) VALUES (7, ?, ?)",
            (packet, mid),
        )
    assert await paths._packet_hash_size(mid) == 2
    report = await paths.message_path(mid)
    assert report["paths"][0]["path_len"] == 2
    assert [h["name"] for h in report["paths"][0]["hops"]] == ["Ridge Relay", "Unplaced Relay"]
    assert await paths._packet_hash_size(mid + 1000) is None


async def test_message_path_endpoint_reads_heard_table_when_present(path_db, monkeypatch):
    from app.othex import radio_store

    test_db, mid = path_db
    monkeypatch.setattr(radio_store, "db", test_db)
    await radio_store.ensure_schema()
    garage = await radio_store.add_radio("Garage radio", "tcp", "10.0.0.9", 5000, True)
    await radio_store.record_heard(
        mid, garage["id"], "heard", path="AA", path_len=1, snr=1.5, rssi=-104, heard_at=5
    )
    # the sending radio's own row is not an observation
    await radio_store.record_heard(mid, garage["id"], "sent", heard_at=4)
    report = await paths.message_path(mid)
    # heard only by the garage radio: the path ends there, not at the main radio
    assert report["paths"][0]["receiver"]["name"] == "Garage radio"
    graph = await paths.graph_for(30)
    edges = {(e["source"], e["target"]): e["count"] for e in graph["edges"]}
    assert edges[(NEAR["public_key"], ME["public_key"])] == 3  # the adverts only
    assert edges[(SENDER["public_key"], NEAR["public_key"])] == 4  # adverts + the message
    assert report["heard_by"] == [
        {
            "radio": "Garage radio",
            "path": "aa",
            "path_len": 1,
            "snr": 1.5,
            "rssi": -104,
            "heard_at": 5,
        }
    ]


async def test_message_path_endpoint_404(path_db):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        await paths.message_path(999999)
    assert exc.value.status_code == 404


async def test_node_directory_and_detail(path_db):
    directory = await paths.node_directory(days=30)
    sender = next(n for n in directory if n["public_key"] == SENDER["public_key"])
    assert sender["hops"] == 1
    assert sender["adverts_heard"] == 3
    detail = await paths.node_detail(NEAR["public_key"].upper(), days=30)
    assert detail["contact"]["name"] == "Ridge Relay"
    assert [n["name"] for n in detail["heard_by"]] == ["Harbor Desk"]
    assert [n["name"] for n in detail["hears"]] == ["Acme Base"]


# --------------------------------------------------------------- analyzer


@pytest.fixture
def analyzer_mock(monkeypatch):
    calls: list[httpx.Request] = []
    state = {"mode": "ok"}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if state["mode"] == "timeout":
            raise httpx.ConnectTimeout("slow", request=request)
        if state["mode"] == "500":
            return httpx.Response(500, json={"error": "down"})
        if state["mode"] == "garbage":
            return httpx.Response(200, content=b"<html>not json</html>")
        if request.url.path.startswith("/api/packets/"):
            return httpx.Response(
                200,
                json={
                    "packet": {
                        "hash": "c0ffee00c0ffee00",
                        "observation_count": 2,
                        "first_seen": "2026-12-01T00:00:00Z",
                    },
                    "observation_count": 2,
                    "observations": [
                        {
                            "observer_name": "Hilltop",
                            "observer_iata": "MIA",
                            "snr": 4.5,
                            "rssi": -98,
                            "path_json": '["aa"]',
                            "timestamp": "t1",
                        },
                        {"observer_name": "Dockside", "snr": -3, "rssi": -110},
                    ],
                },
            )
        if request.url.path == "/api/nodes":
            return httpx.Response(
                200,
                json={
                    "nodes": [
                        {
                            "public_key": "AA11" + "0" * 60,
                            "name": "Ridge Relay",
                            "role": "repeater",
                            "lat": 38.6,
                            "lon": -97.6,
                        }
                    ]
                },
            )
        return httpx.Response(404)

    analyzer.clear_cache()
    monkeypatch.setattr(analyzer, "_transport", httpx.MockTransport(handler))
    switch = {"on": True}  # the analyzer lookups switch (it ships off)

    async def lookups_on() -> bool:
        return switch["on"]

    monkeypatch.setattr(analyzer, "lookups_on", lookups_on)
    state["switch"] = switch
    yield calls, state
    analyzer.clear_cache()


async def test_analyzer_packet_lookup_and_user_agent(analyzer_mock):
    calls, _ = analyzer_mock
    result = await analyzer.lookup_packet("C0FFEE00C0FFEE00")
    assert result["available"] is True and result["found"] is True
    assert result["observation_count"] == 2
    assert result["observations"][0]["observer"] == "Hilltop"
    assert result["url"].endswith("#/packets/c0ffee00c0ffee00")
    assert calls[0].url.path == "/api/packets/c0ffee00c0ffee00"
    assert calls[0].headers["user-agent"] == "OthexMesh/1.0 (+self-hosted)"


async def test_analyzer_caches_for_ten_minutes(analyzer_mock, monkeypatch):
    calls, _ = analyzer_mock
    clock = {"t": 1000.0}
    monkeypatch.setattr(analyzer, "_now", lambda: clock["t"])
    await analyzer.search_nodes("aa11")
    await analyzer.search_nodes("AA11")
    assert len(calls) == 1
    clock["t"] += 599
    await analyzer.search_nodes("aa11")
    assert len(calls) == 1
    clock["t"] += 2
    again = await analyzer.search_nodes("aa11")
    assert len(calls) == 2
    assert again["nodes"][0]["public_key"] == "aa11" + "0" * 60
    assert again["nodes"][0]["url"].endswith("#/nodes/aa11" + "0" * 60)


@pytest.mark.parametrize("mode", ["timeout", "500", "garbage"])
async def test_analyzer_fails_soft_and_does_not_cache_failures(analyzer_mock, mode):
    calls, state = analyzer_mock
    state["mode"] = mode
    packet = await analyzer.lookup_packet("c0ffee00c0ffee00")
    nodes = await analyzer.search_nodes("aa")
    assert packet["available"] is False and packet["observations"] == []
    assert nodes == {"available": False, "search": "aa", "nodes": []}
    state["mode"] = "ok"
    assert (await analyzer.lookup_packet("c0ffee00c0ffee00"))["available"] is True
    assert len(calls) == 3


async def test_analyzer_rejects_bad_input_without_calling_out(analyzer_mock):
    calls, _ = analyzer_mock
    assert (await analyzer.lookup_packet("../../etc"))["error"] == "invalid hash"
    assert (await analyzer.search_nodes("a/b?c"))["error"] == "invalid search"
    assert calls == []


async def test_analyzer_switch_off_asks_nothing(analyzer_mock):
    calls, state = analyzer_mock
    assert (await analyzer.lookup_packet("c0ffee00c0ffee00"))["found"] is True
    assert len(calls) == 1
    state["switch"]["on"] = False
    packet = await analyzer.lookup_packet("c0ffee00c0ffee00")  # cached, still not shown
    nodes = await analyzer.search_nodes("aa11")
    for answer in (packet, nodes):
        assert answer["lookups_off"] is True and answer["available"] is False
        assert answer["detail"] == analyzer.LOOKUPS_OFF_DETAIL
    assert packet["observations"] == [] and packet["url"] is None
    assert nodes["nodes"] == []
    assert len(calls) == 1


async def test_analyzer_routes_answer_lookups_off_not_an_error(analyzer_mock):
    from fastapi import FastAPI

    calls, state = analyzer_mock
    state["switch"]["on"] = False
    app = FastAPI()
    app.include_router(analyzer.router, prefix="/api/othex")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/othex/analyzer/packet/c0ffee00c0ffee00")
        n = await c.get("/api/othex/analyzer/nodes", params={"search": "aa"})
    assert r.status_code == 200 and r.json()["lookups_off"] is True
    assert n.status_code == 200 and n.json()["lookups_off"] is True
    assert calls == []


async def test_analyzer_switch_unreadable_means_off(monkeypatch):
    from app.othex import meshheard

    async def broken() -> bool:
        raise RuntimeError("database gone")

    monkeypatch.setattr(meshheard, "lookups_enabled", broken)
    assert await analyzer.lookups_on() is False


async def test_analyzer_switch_ships_off(test_db, monkeypatch):
    from app.othex import meshheard

    monkeypatch.setattr(meshheard, "db", test_db)
    meshheard.reset_cache()
    try:
        assert await analyzer.lookups_on() is False
        await meshheard.set_lookups_enabled(True)
        assert await analyzer.lookups_on() is True
    finally:
        meshheard.reset_cache()


def test_analyzer_timeout_is_six_seconds():
    assert analyzer.TIMEOUT_SECONDS == 6.0
    assert analyzer.CACHE_SECONDS == 600


# ------------------------------------------------------------ signal history


def test_signal_points_last_hop_only():
    messages = [
        # direct from the sender: the sender is the last hop
        {
            "id": 1,
            "type": "CHAN",
            "sender_key": SENDER["public_key"],
            "outgoing": 0,
            "received_at": 50,
            "paths": json.dumps([_obs("", 0, 50, 7.5, -80)]),
        },
        # through Ridge Relay: Ridge Relay is the last hop, not the sender
        {
            "id": 2,
            "type": "CHAN",
            "sender_key": SENDER["public_key"],
            "outgoing": 0,
            "received_at": 40,
            "paths": json.dumps([_obs("aa11", 1, 40, 2.0, -101)]),
        },
        # no reading at all: skipped
        {
            "id": 3,
            "type": "CHAN",
            "sender_key": SENDER["public_key"],
            "outgoing": 0,
            "received_at": 30,
            "paths": json.dumps([_obs("aa11", 1, 30)]),
        },
        # our own message: skipped
        {
            "id": 4,
            "type": "CHAN",
            "sender_key": ME["public_key"],
            "outgoing": 1,
            "received_at": 20,
            "paths": json.dumps([_obs("aa11", 1, 20, 9.0, -70)]),
        },
        {
            "id": 5,
            "type": "CHAN",
            "sender_key": SENDER["public_key"],
            "outgoing": 0,
            "received_at": 10,
            "paths": "not json",
        },
    ]
    near = paths.signal_points(NEAR["public_key"], CONTACTS, messages, ME)
    assert near == [{"at": 40, "snr": 2.0, "rssi": -101, "radio": None}]
    sender = paths.signal_points(SENDER["public_key"].upper(), CONTACTS, messages, ME)
    assert [p["snr"] for p in sender] == [7.5]


def test_signal_points_oldest_first():
    messages = [
        {
            "id": i,
            "type": "CHAN",
            "sender_key": SENDER["public_key"],
            "outgoing": 0,
            "received_at": at,
            "paths": json.dumps([_obs("", 0, at, float(i), -90)]),
        }
        for i, at in ((1, 300), (2, 100), (3, 200))
    ]
    pts = paths.signal_points(SENDER["public_key"], CONTACTS, messages, ME)
    assert [p["at"] for p in pts] == [100, 200, 300]


def test_signal_points_resolve_per_receiving_radio():
    """Two extra radios hear the same ambiguous hop: each resolves on its own."""
    west_relay = {"public_key": key("aa01"), "name": "West Relay", "type": 2}
    east_relay = {"public_key": key("aa02"), "name": "East Relay", "type": 2}
    west_relay.update(lat=38.60, lon=-97.80, last_seen=10)
    east_relay.update(lat=38.60, lon=-97.40, last_seen=10)
    roamer = {"public_key": key("5f"), "name": "Roamer", "type": 1, "lat": None, "lon": None}
    contacts = [roamer, west_relay, east_relay]

    def heard_by(label, lat, lon):
        row = _row("aa", 1, False, label=label)
        row.update(radio_lat=lat, radio_lon=lon)
        return [row]

    messages = [
        {
            "id": i,
            "type": "CHAN",
            "sender_key": roamer["public_key"],
            "outgoing": 0,
            "received_at": at,
            "paths": json.dumps([_obs("aa", 1, at, snr, -90)]),
        }
        for i, at, snr in ((1, 100, 3.0), (2, 200, -4.0))
    ]
    heard = {1: heard_by("West radio", 38.60, -97.82), 2: heard_by("East radio", 38.60, -97.38)}
    west = paths.signal_points(west_relay["public_key"], contacts, messages, ME, heard)
    east = paths.signal_points(east_relay["public_key"], contacts, messages, ME, heard)
    assert [(p["at"], p["radio"]) for p in west] == [(100, "West radio")]
    assert [(p["at"], p["radio"]) for p in east] == [(200, "East radio")]


async def test_signal_history_endpoint(path_db):
    report = await paths.node_signal_history(NEAR["public_key"], days=7)
    assert report["count"] == 1
    assert report["points"][0]["snr"] == 2.0
    assert report["snr_min"] == report["snr_max"] == report["snr_avg"] == 2.0
    assert report["truncated"] is False
    assert report["last_at"] == 100
    # a known node that was never the last hop: empty, not an error
    empty = await paths.node_signal_history(MID["public_key"], days=7)
    assert empty["count"] == 0 and empty["snr_avg"] is None and empty["last_at"] is None


async def test_signal_history_endpoint_404(path_db):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        await paths.node_signal_history(key("ffee"), days=7)
    assert exc.value.status_code == 404


async def test_graph_hours_window(path_db):
    graph = await paths.graph_for(1, hours=6)
    assert graph["hours"] == 6 and graph["days"] == 1
    assert graph["messages_read"] == 1
    assert graph["message_limit"] == paths.GRAPH_MESSAGE_LIMIT
    days = await paths.graph_for(7)
    assert days["hours"] is None and days["days"] == 7


def _two_byte_relays():
    first = {"public_key": key("c3d4"), "name": "Inlet Relay", "type": 2}
    last = {"public_key": key("e5f6"), "name": "Reef Relay", "type": 2}
    decoy = {"public_key": key("f6"), "name": "Shoal Relay", "type": 2}
    for c, lon in ((first, -97.70), (last, -97.65), (decoy, -97.60)):
        c.update(lat=38.52, lon=lon, last_seen=10)
    msg = {
        "id": 1,
        "type": "CHAN",
        "sender_key": SENDER["public_key"],
        "outgoing": 0,
        "received_at": 50,
        "hash_size": 2,  # from the stored packet: two 2-byte hops, not four
        "paths": json.dumps([{"path": "c3d4e5f6", "received_at": 50, "snr": 4.5}]),
    }
    return [SENDER, first, last, decoy], msg


def test_signal_and_graph_split_legacy_paths_by_the_packet_hash_size():
    contacts, msg = _two_byte_relays()
    last, decoy = key("e5f6"), key("f6")
    assert [p["snr"] for p in paths.signal_points(last, contacts, [msg], ME)] == [4.5]
    assert paths.signal_points(decoy, contacts, [msg], ME) == []
    graph = paths.build_graph(contacts, [], [msg], ME)
    edges = {(e["source"], e["target"]) for e in graph["edges"]}
    assert (last, ME["public_key"]) in edges
    assert (key("c3d4"), last) in edges
    assert not any(decoy in e for e in edges)


async def test_graph_reads_read_the_hash_size_from_the_stored_packet(path_db):
    test_db, _ = path_db
    async with test_db.tx() as conn:
        cur = await conn.execute(
            "INSERT INTO messages (type, conversation_key, text, received_at, paths,"
            " outgoing, sender_name, sender_key) VALUES ('CHAN', ?, 'two-byte', ?, ?,"
            " 0, 'Acme Base', ?)",
            (
                "00" * 16,
                int(time.time()) - 60,
                json.dumps([{"path": "aa11cc55", "received_at": 7, "snr": 4.5}]),
                SENDER["public_key"],
            ),
        )
        mid = cur.lastrowid
        await cur.close()
        packet = bytes.fromhex("1542aa11cc55") + bytes(range(12))  # 2-byte hashes, 2 hops
        await conn.execute(
            "INSERT INTO raw_packets (timestamp, data, message_id) VALUES (7, ?, ?)",
            (packet, mid),
        )
    counted = {"id": 0, "paths": json.dumps([{"path": "aa11", "path_len": 1}])}
    msgs = [{"id": mid, "paths": json.dumps([{"path": "aa11cc55"}])}, counted]
    await paths._attach_hash_sizes(msgs)
    assert msgs[0]["hash_size"] == 2 and "hash_size" not in counted  # counted: no lookup
    unplaced = next(c for c in await paths.load_contacts() if c["name"] == "Unplaced Relay")
    report = await paths.node_signal_history(unplaced["public_key"], days=1)
    assert 4.5 in [p["snr"] for p in report["points"]]
