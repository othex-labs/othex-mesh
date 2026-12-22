"""Analyzer proxy: malformed data, byte cap and overall deadline."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.othex import analyzer

HASH = "c0ffee00c0ffee00"


async def _switch_on() -> bool:
    return True


@pytest.fixture
def respond(monkeypatch):
    """Install a handler; returns a setter for the next response."""
    state: dict = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        return await state["fn"](request)

    analyzer.clear_cache()
    monkeypatch.setattr(analyzer, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(analyzer, "lookups_on", _switch_on)  # the switch ships off

    def set_response(fn):
        state["fn"] = fn

    yield set_response
    analyzer.clear_cache()


def _json(payload):
    # json.dumps (not httpx's encoder) so NaN can be sent, as a sloppy server might.
    body = json.dumps(payload).encode()

    async def fn(request):
        return httpx.Response(200, content=body)

    return fn


@pytest.mark.parametrize(
    "payload",
    [
        [],
        "text",
        {"packet": ["not", "a", "dict"]},
        {"packet": {}, "observations": {"a": 1}},
        {"packet": {}, "observations": 7},
    ],
)
async def test_malformed_packet_answers_unavailable(respond, payload):
    respond(_json(payload))
    result = await analyzer.lookup_packet(HASH)
    assert result["available"] is False
    assert result["observations"] == []


async def test_odd_field_types_are_dropped_not_crashing(respond):
    respond(
        _json(
            {
                "packet": {"observation_count": "lots", "first_seen": {"x": 1}},
                "observation_count": True,
                "observations": [
                    {
                        "observer_name": {"nested": 1},
                        "observer_id": "Hilltop",
                        "snr": "4",
                        "rssi": float("nan"),
                        "path_json": ["aa"],
                        "resolved_path": {"bad": 1},
                        "timestamp": [1],
                    },
                    "junk",
                ],
            }
        )
    )
    result = await analyzer.lookup_packet(HASH)
    assert result["available"] is True
    assert result["observation_count"] == 0
    assert result["first_seen"] is None
    (obs,) = result["observations"]
    assert obs == {
        "observer": "Hilltop",
        "region": None,
        "snr": None,
        "rssi": None,
        "path": None,
        "resolved_path": None,
        "timestamp": None,
    }


async def test_nodes_with_bad_keys_and_shapes(respond):
    respond(
        _json(
            {
                "nodes": [
                    {"public_key": 1234, "name": "Ridge"},
                    {"public_key": "zz<script>", "name": ["x"]},
                    {"public_key": "AA11", "name": "Dock", "lat": "38", "lon": -97.6},
                ]
            }
        )
    )
    result = await analyzer.search_nodes("aa")
    assert result["available"] is True
    keys = [n["public_key"] for n in result["nodes"]]
    assert keys == ["", "", "aa11"]
    assert [n["url"] for n in result["nodes"]][:2] == [None, None]
    assert result["nodes"][1]["name"] is None
    assert result["nodes"][2]["lat"] is None and result["nodes"][2]["lon"] == -97.6

    analyzer.clear_cache()
    respond(_json({"nodes": {"not": "a list"}}))
    assert (await analyzer.search_nodes("aa"))["available"] is False


async def test_declared_oversize_body_is_refused(respond):
    async def fn(request):
        return httpx.Response(
            200,
            content=b"{}",
            headers={"content-length": str(analyzer.MAX_RESPONSE_BYTES + 1)},
        )

    respond(fn)
    assert (await analyzer.lookup_packet(HASH))["available"] is False


async def test_streamed_oversize_body_stops_at_the_cap(respond):
    sent = {"bytes": 0}

    async def body():
        chunk = b" " * 65536
        for _ in range(200):  # 12.5 MiB if fully read
            sent["bytes"] += len(chunk)
            yield chunk

    async def fn(request):
        return httpx.Response(200, content=body())

    respond(fn)
    assert (await analyzer.search_nodes("aa"))["available"] is False
    assert sent["bytes"] <= analyzer.MAX_RESPONSE_BYTES + 2 * 65536


async def test_overall_deadline(respond, monkeypatch):
    monkeypatch.setattr(analyzer, "DEADLINE_SECONDS", 0.2)

    async def trickle():
        yield b'{"nodes": ['
        await asyncio.sleep(5)
        yield b"]}"

    async def fn(request):
        return httpx.Response(200, content=trickle())

    respond(fn)
    loop = asyncio.get_running_loop()
    started = loop.time()
    result = await analyzer.search_nodes("aa")
    assert result["available"] is False
    assert loop.time() - started < 2


async def test_deeply_nested_json_fails_soft(respond):
    async def fn(request):
        return httpx.Response(200, content=b"[" * 200_000 + b"]" * 200_000)

    respond(fn)
    assert (await analyzer.lookup_packet(HASH))["available"] is False


# ── Shape checks and a short "not found" cache ─


@pytest.fixture
def clock(monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(analyzer, "_now", lambda: now["t"])
    return now


def _counting(payload):
    calls = {"n": 0}
    body = json.dumps(payload).encode()

    async def fn(request):
        calls["n"] += 1
        return httpx.Response(200, content=body)

    return fn, calls


@pytest.mark.parametrize(
    "payload", [{}, {"error": "rate limited"}, {"observations": [], "observation_count": 0}]
)
async def test_packet_error_object_is_unavailable_and_not_cached(respond, payload):
    fn, calls = _counting(payload)
    respond(fn)
    assert (await analyzer.lookup_packet(HASH))["available"] is False
    assert (await analyzer.lookup_packet(HASH))["available"] is False
    assert calls["n"] == 2


@pytest.mark.parametrize("payload", [{}, {"error": "rate limited"}, {"nodes": None}])
async def test_nodes_error_object_is_unavailable_and_not_cached(respond, payload):
    fn, calls = _counting(payload)
    respond(fn)
    assert (await analyzer.search_nodes("aa"))["available"] is False
    assert (await analyzer.search_nodes("aa"))["available"] is False
    assert calls["n"] == 2


@pytest.mark.parametrize("packet", [None, {}])
async def test_packet_not_found_is_cached_only_briefly(respond, clock, packet):
    fn, calls = _counting({"packet": packet, "observations": []})
    respond(fn)
    first = await analyzer.lookup_packet(HASH)
    assert first["available"] is True and first["found"] is False
    clock["t"] += analyzer.NEGATIVE_CACHE_SECONDS - 1
    await analyzer.lookup_packet(HASH)
    assert calls["n"] == 1
    clock["t"] += 2
    await analyzer.lookup_packet(HASH)
    assert calls["n"] == 2


async def test_packet_found_is_cached_for_ten_minutes(respond, clock):
    fn, calls = _counting({"packet": {"hash": HASH}, "observations": []})
    respond(fn)
    assert (await analyzer.lookup_packet(HASH))["found"] is True
    clock["t"] += analyzer.CACHE_SECONDS - 1
    await analyzer.lookup_packet(HASH)
    assert calls["n"] == 1


async def test_empty_node_search_is_cached_only_briefly(respond, clock):
    fn, calls = _counting({"nodes": []})
    respond(fn)
    assert (await analyzer.search_nodes("aa")) == {"available": True, "search": "aa", "nodes": []}
    clock["t"] += analyzer.NEGATIVE_CACHE_SECONDS + 1
    await analyzer.search_nodes("aa")
    assert calls["n"] == 2
