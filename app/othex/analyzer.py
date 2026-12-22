"""Othex: read-only proxy to the public MeshCore analyzer (CoreScope).

Looks up how a packet was heard across the wider mesh and finds nodes by key
prefix. Every lookup first checks the "analyzer lookups" switch (Settings >
Mesh analyzer, stored by ``app.othex.meshheard``; it ships off): while it is
off nothing is asked, not even from the cache, and the answer says so
(``lookups_off``) instead of failing. Lookups are GET requests for a packet
hash or a search text only; nothing from our radio is ever sent.

Found results are cached in memory for 10 minutes, "not found" for
30 seconds (a packet may reach the analyzer a moment later); the analyzer
answers an unknown packet with HTTP 404, which is "not found", not a failure.
Any failure
(timeout, HTTP error, bad JSON, an oversized body or an unexpected shape, such
as an error object without the result fields) fails soft and is not cached: an
empty result with available=False, so the UI can say "analyzer unavailable" and
carry on. Bodies are capped at MAX_RESPONSE_BYTES and each lookup has an
overall deadline. A switch-off stops every lookup still on the way before it
answers: one still connecting sends nothing, and it answers ``lookups_off``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import APIRouter, Query

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/analyzer", tags=["othex"])

BASE_URL = "https://analyzer.mc.flmesh.us"
USER_AGENT = "OthexMesh/1.0 (+self-hosted)"
TIMEOUT_SECONDS = 6.0  # per network step (httpx)
DEADLINE_SECONDS = 10.0  # whole request, connect to last byte
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
CACHE_SECONDS = 600
NEGATIVE_CACHE_SECONDS = 30
CACHE_MAX_ENTRIES = 512

_HASH_RE = re.compile(r"^[0-9a-fA-F]{8,64}$")
_SEARCH_RE = re.compile(r"^[0-9A-Za-z _.\-]{1,64}$")
_KEY_RE = re.compile(r"^[0-9a-f]{1,64}$")

LOOKUPS_OFF_DETAIL = "Analyzer lookups are off. Turn them on in Settings > Mesh analyzer."

_cache: dict[str, tuple[float, float, Any]] = {}  # key -> (stored, ttl, value)

# Tests set an httpx.MockTransport here.
_transport: httpx.AsyncBaseTransport | None = None

# Lookups on the way: a switch-off stops them (``stop_lookups``) before it answers.
_in_flight: set[asyncio.Task] = set()
# _get_json's answer for a lookup a switch-off stopped.
STOPPED: Any = object()


def _now() -> float:
    return time.monotonic()


def packet_page_url(packet_hash: str) -> str:
    """The analyzer's own page for a packet (opened in the browser)."""
    return f"{BASE_URL}/#/packets/{packet_hash.lower()}"


def clear_cache() -> None:
    _cache.clear()


def _cache_get(key: str) -> Any | None:
    hit = _cache.get(key)
    if hit is None:
        return None
    if _now() - hit[0] > hit[1]:
        _cache.pop(key, None)
        return None
    return hit[2]


def _cache_put(key: str, value: Any, ttl: float = CACHE_SECONDS) -> None:
    if len(_cache) >= CACHE_MAX_ENTRIES:
        oldest = min(_cache, key=lambda k: _cache[k][0])
        _cache.pop(oldest, None)
    _cache[key] = (_now(), ttl, value)


async def lookups_on() -> bool:
    """The one switch for every analyzer lookup; off when it cannot be read."""
    from app.othex import meshheard

    try:
        return await meshheard.lookups_enabled()
    except Exception:  # noqa: BLE001 - unsure means off
        logger.debug("Othex: analyzer switch unreadable; lookups stay off", exc_info=True)
        return False


def lookups_off_answer(answer: dict) -> dict:
    """``answer`` (an empty result) marked as "lookups are off": nothing was asked."""
    return {
        **answer,
        "available": False,
        "skipped": True,
        "lookups_off": True,
        "detail": LOOKUPS_OFF_DETAIL,
    }


class _TooLarge(Exception):
    pass


# _fetch_json's answer for HTTP 404: the analyzer does not have it (yet).
NOT_FOUND: Any = {"packet": None, "observations": [], "observation_count": 0}


async def _fetch_json(path: str, params: dict | None) -> Any | None:
    async with httpx.AsyncClient(
        base_url=BASE_URL,
        timeout=TIMEOUT_SECONDS,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        },
        follow_redirects=False,
        transport=_transport,
    ) as client:
        async with client.stream("GET", path, params=params) as resp:
            if resp.status_code == 404:
                return NOT_FOUND
            if resp.status_code != 200:
                logger.info("Analyzer %s answered %s", path, resp.status_code)
                return None
            declared = resp.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > MAX_RESPONSE_BYTES:
                raise _TooLarge
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > MAX_RESPONSE_BYTES:
                    raise _TooLarge
    return json.loads(body)


async def _fetch_bounded(path: str, params: dict | None) -> Any | None:
    try:
        return await asyncio.wait_for(_fetch_json(path, params), DEADLINE_SECONDS)
    except (httpx.HTTPError, ValueError, RecursionError, TimeoutError, _TooLarge) as exc:
        logger.info("Analyzer %s unavailable: %s", path, exc.__class__.__name__)
        return None


async def _get_json(path: str, params: dict | None = None) -> Any | None:
    """GET BASE_URL+path. Returns parsed JSON, None on any failure, or STOPPED
    when a switch-off stopped it on the way."""
    task = asyncio.ensure_future(_fetch_bounded(path, params))
    _in_flight.add(task)
    task.add_done_callback(_in_flight.discard)
    try:
        return await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if not task.cancelled() or (current is not None and current.cancelling()):
            raise  # the caller itself was cancelled
        return STOPPED


async def stop_lookups() -> None:
    """Stop every lookup on the way and wait until they are stopped (a switch-off:
    one still connecting never sends its request)."""
    while tasks := [t for t in _in_flight if not t.done()]:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


# The analyzer is a third-party service: keep only the expected JSON types.


def _text(value: Any, limit: int = 200) -> str | None:
    return value[:limit] if isinstance(value, str) else None


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _scalar(value: Any) -> str | int | float | None:
    return _text(value) if isinstance(value, str) else _number(value)


def _count(value: Any) -> int | None:
    number = _number(value)
    return int(number) if number is not None and number >= 0 else None


def _resolved_path(value: Any) -> Any:
    if isinstance(value, str):
        return value[:2000]
    if isinstance(value, list):
        return [_scalar(v) for v in value[:64]]
    return None


def _observation(o: dict) -> dict:
    return {
        "observer": _text(o.get("observer_name")) or _text(o.get("observer_id")),
        "region": _text(o.get("observer_iata")),
        "snr": _number(o.get("snr")),
        "rssi": _number(o.get("rssi")),
        "path": _text(o.get("path_json"), 2000),
        "resolved_path": _resolved_path(o.get("resolved_path")),
        "timestamp": _scalar(o.get("timestamp")),
    }


async def lookup_packet(
    packet_hash: str, *, fresh: bool = False, gate: Callable[[], bool] | None = None
) -> dict:
    """How the wider mesh heard a packet. ``fresh`` skips the cached answer
    (the result is still cached for other callers). ``gate`` is asked right
    before the request, with no wait in between; False sends nothing and
    answers ``{"skipped": True, ...}``. With the lookups switch off nothing is
    asked and the answer also carries ``lookups_off``."""
    h = (packet_hash or "").strip().lower()
    empty = {
        "available": False,
        "hash": h,
        "found": False,
        "observation_count": 0,
        "observations": [],
        "url": None,
    }
    if not _HASH_RE.match(h):
        return {**empty, "available": True, "error": "invalid hash"}
    if not await lookups_on():
        return lookups_off_answer(empty)
    key = f"packet:{h}"
    cached = None if fresh else _cache_get(key)
    if cached is not None:
        return cached
    if gate is not None and not gate():
        return {**empty, "skipped": True}
    data = await _get_json(f"/api/packets/{h}")
    if data is STOPPED:
        return lookups_off_answer(empty)
    # Not cached, so a later try can succeed. "packet" must be there (an
    # object, or null when not found); an error object has no such field.
    if not isinstance(data, dict) or "packet" not in data:
        return empty
    packet = data.get("packet")
    observations = data.get("observations")
    if packet is not None and not isinstance(packet, dict):
        return empty
    if observations is not None and not isinstance(observations, list):
        return empty
    packet = packet or {}
    result = {
        "available": True,
        "hash": h,
        "found": bool(packet),
        "observation_count": _count(data.get("observation_count"))
        or _count(packet.get("observation_count"))
        or 0,
        "first_seen": _scalar(packet.get("first_seen")),
        "observations": [
            _observation(o) for o in (observations or [])[:100] if isinstance(o, dict)
        ],
        "url": packet_page_url(h),
    }
    _cache_put(key, result, CACHE_SECONDS if result["found"] else NEGATIVE_CACHE_SECONDS)
    return result


async def search_nodes(search: str) -> dict:
    q = (search or "").strip()
    empty = {"available": False, "search": q, "nodes": []}
    if not _SEARCH_RE.match(q):
        return {**empty, "available": True, "error": "invalid search"}
    if not await lookups_on():
        return lookups_off_answer(empty)
    key = f"nodes:{q.lower()}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    data = await _get_json("/api/nodes", {"search": q})
    if data is STOPPED:
        return lookups_off_answer(empty)
    # A list, or an object with a "nodes" list; anything else is not cached.
    raw = data.get("nodes") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        return empty
    nodes = []
    for n in raw:
        if not isinstance(n, dict):
            continue
        pk = n.get("public_key")
        pk = pk.lower() if isinstance(pk, str) and _KEY_RE.match(pk.lower()) else ""
        nodes.append(
            {
                "public_key": pk,
                "name": _text(n.get("name")),
                "role": _text(n.get("role")),
                "lat": _number(n.get("lat")),
                "lon": _number(n.get("lon")),
                "last_heard": _scalar(n.get("last_heard")) or _scalar(n.get("last_seen")),
                "url": f"{BASE_URL}/#/nodes/{pk}" if pk else None,
            }
        )
        if len(nodes) >= 50:
            break
    result = {"available": True, "search": q, "nodes": nodes[:50]}
    _cache_put(key, result, CACHE_SECONDS if nodes else NEGATIVE_CACHE_SECONDS)
    return result


@router.get("/packet/{packet_hash}")
async def analyzer_packet(packet_hash: str) -> dict:
    return await lookup_packet(packet_hash)


@router.get("/nodes")
async def analyzer_nodes(search: str = Query("", max_length=64)) -> dict:
    return await search_nodes(search)
