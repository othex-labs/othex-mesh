"""Othex 1.2.0: read-only mesh stats views over what ``meshobs`` keeps.

Every route here is a GET that reads the app's own database: nothing touches
the radio, nothing goes on air and nothing is looked up anywhere. Answers are
cached for ``CACHE_SECONDS``; today's numbers are rolled live from the raw
observations (finished days come from ``othex_stats_daily``).

"Gone quiet" is one rule everywhere (repeater activity, the watch list and the
favorite alerts): silent for more than three times the node's usual gap, and
at least two hours; with no usual gap yet, a day.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import json
import statistics
import time
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.othex import meshobs, msgdelete
from app.othex.nodemeta import KEY_RE
from app.othex.paths import CONTACT_TYPE_REPEATER

router = APIRouter(tags=["othex"])

CACHE_SECONDS = 30.0
CACHE_MAX = 256
QUIET_FACTOR = 3
QUIET_MIN_SECONDS = 2 * 3600
QUIET_UNKNOWN_SECONDS = 24 * 3600  # no usual gap yet
WATCH_GAP_DAYS = 7  # the usual gap of a favorite comes from this many days
WATCH_MAX_DAYS = 31  # the longest quiet time (30 days) and today
DELIVERY_PENDING_SECONDS = 120  # an unacked DM this new may still be acked
TOP_N = 10
ALTERNATIVES = 4
ADVERT_POINTS = 500
NO_PLACE = "unknown"

_cache: dict[tuple, tuple[float, Any]] = {}
_monotonic = time.monotonic  # tests replace it


def reset_cache() -> None:
    _cache.clear()


async def _cached(key: tuple, fn: Callable[[], Awaitable[Any]], fresh: bool = False) -> Any:
    """``fresh`` reads past the cache (and stores what it read)."""
    now = _monotonic()
    hit = _cache.get(key)
    if not fresh and hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    value = await fn()
    hit = _cache.get(key)
    if hit and hit[0] > now:
        return value  # a read started later stored meanwhile: it is the newer one
    if len(_cache) >= CACHE_MAX:
        _cache.pop(next(iter(_cache)))
    _cache[key] = (now, value)
    return value


def clean_key(public_key: str) -> str:
    key = (public_key or "").strip().lower()
    if not KEY_RE.match(key):
        raise HTTPException(status_code=422, detail="A node key is 64 hex characters.")
    return key


def _now() -> int:
    return int(meshobs._now())


async def _fetchall(sql: str, params: tuple = ()) -> list[dict]:
    async def q(conn_db):
        async with conn_db.readonly() as conn:
            async with conn.execute(sql, params) as cur:
                return [dict(r) for r in await cur.fetchall()]

    return await meshobs._with_table(q)


def quiet_threshold(usual_gap: float | None) -> int:
    """Seconds of silence after which a node counts as gone quiet."""
    if not usual_gap:
        return QUIET_UNKNOWN_SECONDS
    return int(max(QUIET_FACTOR * usual_gap, QUIET_MIN_SECONDS))


def _stat(t: tuple | dict | None) -> dict | None:
    if t is None:
        return None
    if isinstance(t, dict):
        return t
    n, p50, lo, hi, avg = t
    return {"n": n, "p50": p50, "min": lo, "max": hi, "avg": avg}


def _summary(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "median": None, "min": None, "max": None}
    return {
        "n": len(values),
        "median": round(float(statistics.median(values)), 2),
        "min": min(values),
        "max": max(values),
    }


# -------------------------------------------------------------- shared reads


async def today() -> dict[tuple[str, str], dict]:
    """Today's rollup (local day so far), (key, metric) -> stat. Cached."""

    async def build():
        day = meshobs.day_of(_now())
        start, _ = meshobs.day_bounds(day)
        rows = await meshobs.obs_between(start, _now() + 1)
        stats = await asyncio.to_thread(meshobs.rollup_rows, rows)
        return {(k, m): _stat((n, p50, lo, hi, avg)) for _d, k, m, n, p50, lo, hi, avg in stats}

    return await _cached(("today",), build)


def _carried(keys: list[str]) -> str:
    """Any of ``keys`` among a row's repeaters. In groups: SQLite takes a chain of at most
    about 1000 ORs, and that many nodes may be favorites."""
    ors = ["repeaters_json LIKE ?"] * len(keys)
    return " OR ".join("(" + " OR ".join(ors[i : i + 100]) + ")" for i in range(0, len(ors), 100))


async def today_for(
    keys: list[str], now: int | None = None, fresh: bool = False
) -> dict[tuple[str, str], dict]:
    """Today's rollup for just these nodes. Only the rows they show up in are read
    (as sender, last hop or repeater, all a node's own numbers come from), not the
    whole day: the watch asks every minute. Cached; ``now`` fixes which day is today
    (the watch reads every part as of one moment, even across midnight)."""
    keys = sorted(set(keys))
    if not keys:
        return {}
    at = _now() if now is None else now

    async def build():
        start, end = meshobs.day_bounds(meshobs.day_of(at))
        marks = ",".join("?" for _ in keys)
        carried = _carried(keys)
        rows = await meshobs.obs_between(
            start,
            min(_now() + 1, end),  # that day only, even when midnight came meanwhile
            f"src_key IN ({marks}) OR last_hop_key IN ({marks}) OR {carried}",
            (*keys, *keys, *(f'%"{k}"%' for k in keys)),
        )
        stats = await asyncio.to_thread(meshobs.rollup_rows, rows)
        wanted = set(keys)
        return {
            (k, m): _stat((n, p50, lo, hi, avg))
            for _d, k, m, n, p50, lo, hi, avg in stats
            if k in wanted
        }

    return await _cached(("today_for", meshobs.day_of(at), *keys), build, fresh)


async def contact_names(fresh: bool = False) -> dict[str, dict]:
    async def build():
        rows = await _fetchall(
            "SELECT public_key, name, type, last_seen, last_advert FROM contacts"
        )
        return {(r["public_key"] or "").lower(): r for r in rows}

    return await _cached(("contacts",), build, fresh)


def _since_day(days: int, now: int | None = None) -> str:
    """The first local day of a window of ``days`` days ending today (or ``now``'s day)."""
    today = meshobs.day_of(_now() if now is None else now)
    d = _dt.date.fromisoformat(today) - _dt.timedelta(days=days - 1)
    return d.isoformat()


async def key_days(key: str, days: int) -> dict[str, dict[str, dict]]:
    """day -> metric -> stat for one key (``*`` = network), today included."""
    out: dict[str, dict[str, dict]] = {}
    for r in await meshobs.daily_rows(key, _since_day(days)):
        out.setdefault(r["day"], {})[r["metric"]] = {
            "n": r["n"],
            "p50": r["p50"],
            "min": r["min"],
            "max": r["max"],
            "avg": r["avg"],
        }
    day = meshobs.day_of(_now())
    live = {m: s for (k, m), s in (await today()).items() if k == key}
    if live:
        out[day] = live
    return dict(sorted(out.items()))


def usual_gap(per_day: dict[str, dict[str, dict]]) -> float | None:
    """The node's usual gap: the median of its daily median gaps."""
    gaps = [m["gap"]["p50"] for m in per_day.values() if m.get("gap", {}).get("p50")]
    return round(float(statistics.median(gaps)), 1) if gaps else None


def last_active(per_day: dict[str, dict[str, dict]]) -> int | None:
    seen = [m["seen"]["max"] for m in per_day.values() if m.get("seen", {}).get("max")]
    return int(max(seen)) if seen else None


def _n(per_day: dict[str, dict[str, dict]], metric: str) -> int:
    return sum(int(m.get(metric, {}).get("n") or 0) for m in per_day.values())


def _named(key: str | None, names: dict[str, dict]) -> dict:
    c = names.get(key or "") or {}
    return {"public_key": key, "name": c.get("name")}


def _repeater_list(row: dict) -> list[str | None]:
    """A row's resolved repeaters in path order (None = a hop nobody matched)."""
    try:
        keys = json.loads(row.get("repeaters_json") or "[]") or []
    except (TypeError, ValueError):
        return []
    return [k if isinstance(k, str) else None for k in keys]


# --------------------------------------------------------------- node stats


async def _delivery(where: str, params: tuple, since_ms: int) -> dict:
    rows = await _fetchall(
        "SELECT message_id, sent_ms, acked_ms, rtt_ms, attempts, hops FROM othex_dm_delivery "
        f"WHERE sent_ms >= ? {where}",
        (since_ms, *params),
    )
    return _delivery_summary(_not_deleted(rows))


def _not_deleted(rows: list[dict]) -> list[dict]:
    """Leave out DMs deleted from the archive (the purge then removes their rows)."""
    return [r for r in rows if not msgdelete.is_deleted(r["message_id"])]


def _delivery_summary(rows: list[dict]) -> dict:
    pending_after = (_now() - DELIVERY_PENDING_SECONDS) * 1000
    done = [r for r in rows if r["acked_ms"] is not None or r["sent_ms"] < pending_after]
    acked = [r for r in done if r["acked_ms"] is not None]
    rtts = [float(r["rtt_ms"]) for r in acked if r["rtt_ms"] is not None]
    return {
        "sent": len(done),
        "acked": len(acked),
        "pending": len(rows) - len(done),
        "rate": round(len(acked) / len(done), 3) if done else None,
        "rtt_p50_ms": round(float(statistics.median(rtts))) if rtts else None,
        "attempts_avg": round(sum(r["attempts"] for r in done) / len(done), 2) if done else None,
    }


@router.get("/nodes/{public_key}/stats")
async def node_stats(public_key: str, days: int = Query(7, ge=1, le=meshobs.DAILY_KEEP_DAYS)):
    """One node over ``days`` days: packets, hops, routes, who carried and heard it."""
    key = clean_key(public_key)
    return await _cached(("node", key, days), lambda: _node_stats(key, days))


async def _node_stats(key: str, days: int) -> dict:
    now = _now()
    names = await contact_names()
    per_day = await key_days(key, days)
    keep = await meshobs.obs_keep_days()
    detail_days = min(days, keep)
    since = now - detail_days * 86400
    sent = await meshobs.obs_between(since, now + 1, "src_key = ?", (key,))
    heard_as_last = await meshobs.obs_between(since, now + 1, "last_hop_key = ?", (key,))
    flood = [float(r["hops"]) for r in sent if r["route"] == "flood" and r["hops"] is not None]
    carriers: dict[str, int] = {}
    hearers: dict[str, int] = {}
    for r in sent:
        for k in set(meshobs._repeaters(r)):
            carriers[k] = carriers.get(k, 0) + 1
        if r.get("last_hop_key"):
            hearers[r["last_hop_key"]] = hearers.get(r["last_hop_key"], 0) + 1
    day_today = meshobs.day_of(now)
    t = per_day.get(day_today, {})
    gap = usual_gap(per_day)
    hops = _summary(flood)
    return {
        "public_key": key,
        "name": (names.get(key) or {}).get("name"),
        "days": days,
        "detail_days": detail_days,
        "today": {
            "heard": int(t.get("heard", {}).get("n") or 0),
            "packets": int(t.get("packets", {}).get("n") or 0),
            "heard_by": int(t.get("heard_by", {}).get("n") or 0),
            "carried": int(t.get("carried", {}).get("n") or 0),
            "hops_median": t.get("hops", {}).get("p50"),
        },
        "daily": [
            {
                "day": day,
                "heard": int(m.get("heard", {}).get("n") or 0),
                "packets": int(m.get("packets", {}).get("n") or 0),
                "hops_p50": m.get("hops", {}).get("p50"),
                "snr_p50": m.get("snr", {}).get("p50"),
                "rssi_p50": m.get("rssi", {}).get("p50"),
                "carried": int(m.get("carried", {}).get("n") or 0),
                "heard_by": int(m.get("heard_by", {}).get("n") or 0),
                "route_changes": int(m.get("route_changes", {}).get("n") or 0),
            }
            for day, m in per_day.items()
        ],
        "hops": {
            "median": hops["median"],
            "best": hops["min"],
            "worst": hops["max"],
            "n": hops["n"],
        },
        "route_changes": _n(per_day, "route_changes"),
        "repeaters": [
            {**_named(k, names), "count": c}
            for k, c in sorted(carriers.items(), key=lambda kv: -kv[1])[:TOP_N]
        ],
        "heard_by": [
            {**_named(k, names), "count": c}
            for k, c in sorted(hearers.items(), key=lambda kv: -kv[1])[:TOP_N]
        ],
        "snr": _summary([float(r["snr"]) for r in heard_as_last if r["snr"] is not None]),
        "rssi": _summary([float(r["rssi"]) for r in heard_as_last if r["rssi"] is not None]),
        "last_active": last_active(per_day),
        "usual_gap_s": gap,
        "delivery": await _delivery("AND contact_key = ?", (key,), (now - days * 86400) * 1000),
    }


# ------------------------------------------------------------ signal history


async def advert_history(key: str, days: int) -> dict:
    """For the signal history: this node's advert sightings and its RSSI as the
    last hop into our radios over 7 and 30 days. Empty before capture starts."""
    now = _now()
    try:
        adverts = await meshobs.obs_between(
            now - days * 86400, now + 1, "src_key = ? AND ptype = 'ADVERT'", (key,)
        )
        last = await meshobs.obs_between(
            now - 30 * 86400, now + 1, "last_hop_key = ? AND rssi IS NOT NULL", (key,)
        )
    except Exception:  # noqa: BLE001 - the signal history works without stats
        return {"adverts": [], "adverts_truncated": False, "rssi": None}
    week = now - 7 * 86400
    return {
        "adverts": [
            {
                "at": r["at"],
                "hops": r["hops"],
                "route": r["route"],
                "snr": r["snr"],
                "rssi": r["rssi"],
                "last_hop_key": r["last_hop_key"],
                "radio_id": r["radio_id"],
            }
            for r in adverts[-ADVERT_POINTS:]
        ],
        "adverts_truncated": len(adverts) > ADVERT_POINTS,
        "rssi": {
            "7d": _summary([float(r["rssi"]) for r in last if r["at"] >= week]),
            "30d": _summary([float(r["rssi"]) for r in last]),
        },
    }


# ------------------------------------------------------------------ network


@router.get("/network/hops")
async def network_hops(hours: int = Query(24, ge=1, le=7 * 24)) -> dict:
    """How many hops packets took to reach us, per hour (flood packets)."""
    return await _cached(("hops", hours), lambda: _network_hops(hours))


def _p50_from_counts(counts: dict[int, int]) -> float | None:
    total = sum(counts.values())
    if not total:
        return None
    values = [h for h, c in sorted(counts.items()) for _ in range(c)]
    return float(statistics.median(values))


async def _network_hops(hours: int) -> dict:
    now = _now()
    start = (now - hours * 3600) // 3600 * 3600
    rows = await _fetchall(
        "SELECT (at / 3600) * 3600 AS hour, hops, COUNT(*) AS n FROM othex_obs "
        "WHERE at >= ? AND route = 'flood' AND hops IS NOT NULL GROUP BY hour, hops",
        (start,),
    )
    by_hour: dict[int, dict[int, int]] = {}
    overall: dict[int, int] = {}
    for r in rows:
        by_hour.setdefault(int(r["hour"]), {})[int(r["hops"])] = int(r["n"])
        overall[int(r["hops"])] = overall.get(int(r["hops"]), 0) + int(r["n"])
    return {
        "hours": hours,
        "start": start,
        "buckets": [
            {
                "hour": h,
                "total": sum(c.values()),
                "hops": {str(k): v for k, v in sorted(c.items())},
                "p50": _p50_from_counts(c),
            }
            for h, c in sorted(by_hour.items())
        ],
        "total": sum(overall.values()),
        "hops": {str(k): v for k, v in sorted(overall.items())},
        "p50": _p50_from_counts(overall),
    }


@router.get("/network/delivery")
async def network_delivery(days: int = Query(30, ge=1, le=meshobs.DM_KEEP_DAYS)) -> dict:
    """Direct-message delivery: how many of our DMs were acked, how fast, by route length."""
    return await _cached(("delivery", days), lambda: _network_delivery(days))


async def _network_delivery(days: int) -> dict:
    rows = await _fetchall(
        "SELECT message_id, sent_ms, acked_ms, rtt_ms, attempts, hops FROM othex_dm_delivery "
        "WHERE sent_ms >= ?",
        ((_now() - days * 86400) * 1000,),
    )
    rows = _not_deleted(rows)
    by_hops: dict[int | None, list[dict]] = {}
    by_day: dict[str, list[dict]] = {}
    for r in rows:
        by_hops.setdefault(r["hops"], []).append(r)
        by_day.setdefault(meshobs.day_of(r["sent_ms"] // 1000), []).append(r)
    return {
        "days": days,
        **_delivery_summary(rows),
        "by_hops": [
            {"hops": h, **_delivery_summary(rs)}
            for h, rs in sorted(by_hops.items(), key=lambda kv: (kv[0] is None, kv[0] or 0))
        ],
        "daily": [
            {
                "day": d,
                **{
                    k: v for k, v in _delivery_summary(rs).items() if k in ("sent", "acked", "rate")
                },
            }
            for d, rs in sorted(by_day.items())
        ],
    }


# ---------------------------------------------------------------- repeaters


@router.get("/repeaters/activity")
async def repeaters_activity(days: int = Query(7, ge=1, le=30)) -> dict:
    """Each repeater: packets it carried, heard as our last hop, SNR trend, gone quiet."""
    return await _cached(("repeaters", days), lambda: _repeaters_activity(days))


async def _activity_for(
    keys: list[str],
    days: int,
    live: dict[tuple[str, str], dict] | None = None,
    now: int | None = None,
) -> dict[str, dict[str, dict[str, dict]]]:
    """Each key's days; today (``now``'s day) comes from ``live`` (default: the
    whole day's rollup)."""
    since = _since_day(days, now)
    out: dict[str, dict[str, dict[str, dict]]] = {k: {} for k in keys}
    if keys:
        marks = ",".join("?" for _ in keys)
        for r in await _fetchall(
            "SELECT day, key, metric, n, p50, min, max, avg FROM othex_stats_daily "
            f"WHERE day >= ? AND key IN ({marks})",
            (since, *keys),
        ):
            out[r["key"]].setdefault(r["day"], {})[r["metric"]] = {
                "n": r["n"],
                "p50": r["p50"],
                "min": r["min"],
                "max": r["max"],
                "avg": r["avg"],
            }
    day = meshobs.day_of(_now() if now is None else now)
    for (k, m), s in (live if live is not None else await today()).items():
        if k in out:
            out[k].setdefault(day, {})[m] = s
    return out


def _quiet(last: int | None, gap: float | None, now: int, after: int | None = None) -> dict:
    threshold = after or quiet_threshold(gap)
    silent = now - last if last is not None else None
    quiet = silent is not None and silent > threshold
    return {
        "last_active": last,
        "usual_gap_s": gap,
        "quiet_after_s": threshold,
        "silent_for_s": silent,
        "quiet": quiet,
    }


async def _repeaters_activity(days: int) -> dict:
    from app.othex import nodemeta

    now = _now()
    # a favorite's own quiet time counts here as it does in the watch list
    after = {m["public_key"]: m["quiet_after"] for m in await nodemeta.list_meta() if m["favorite"]}
    names = await contact_names()
    keys = {k for k, c in names.items() if c.get("type") == CONTACT_TYPE_REPEATER}
    for (k, m), _s in (await today()).items():
        if m == "carried" and k != meshobs.NETWORK_KEY:
            keys.add(k)
    since = _since_day(days)
    for r in await _fetchall(
        "SELECT DISTINCT key FROM othex_stats_daily WHERE day >= ? AND metric = 'carried'",
        (since,),
    ):
        keys.add(r["key"])
    activity = await _activity_for(sorted(keys), days)
    items = []
    for k, per_day in activity.items():
        carried, last_hop = _n(per_day, "carried"), _n(per_day, "last_hop")
        if not carried and not last_hop and not per_day:
            continue
        gap = usual_gap(per_day)
        items.append(
            {
                **_named(k, names),
                "carried": carried,
                "last_hop": last_hop,
                "snr_trend": [
                    {"day": d, "snr": m["snr"]["p50"]} for d, m in per_day.items() if m.get("snr")
                ],
                **_quiet(last_active(per_day), gap, now, after.get(k)),
            }
        )
    items.sort(key=lambda i: (-i["carried"], -i["last_hop"], i["public_key"]))
    return {"days": days, "repeaters": items, "quiet": sum(1 for i in items if i["quiet"])}


# -------------------------------------------------------------------- watch


async def watch_list(fresh: bool = False) -> list[dict]:
    """The favorite nodes with how they are doing (the favorites are the watch list).

    ``fresh`` reads past the cache (the watch check judges quiet on it); finished
    days not rolled yet (the hour after midnight) are read from the raw rows."""
    from app.othex import nodemeta

    favs = [m for m in await nodemeta.list_meta() if m["favorite"]]
    if not favs:
        return []  # nothing to watch: no reads at all
    keys = [m["public_key"] for m in favs]
    # Every part is read as of one moment (a midnight in between would read today's
    # rows for the new day and the daily rows for the old one), and a fresh read
    # never takes a value an older, slower read stored in the cache meanwhile.
    now = _now()
    names = await contact_names(fresh)
    # The last activity is looked for as far back as the longest quiet time (a
    # favorite set to 14 days is judged on 14 days); the usual gap stays a week's.
    longest = max([QUIET_UNKNOWN_SECONDS, *(m.get("quiet_after") or 0 for m in favs)])
    window = max(WATCH_GAP_DAYS, min(-(-longest // 86400) + 1, WATCH_MAX_DAYS))
    # The rollup marks are read before the daily rows: a rollup that finishes in
    # between then shows its day twice (harmless for a last time), never not at all.
    marks = await _rollup_marks()
    activity = await _activity_for(keys, window, await today_for(keys, now, fresh), now)
    unrolled, unrolled_days = await _unrolled(keys, now, marks, _since_day(window, now))
    # Finished days the rollup has not reached yet (the hour after midnight, or days
    # behind after a stop) count for the last time and the usual gap too, from their raw
    # rows: without them a node usually heard every few hours would look quiet.
    for (d, k, metric), stat in unrolled_days.items():
        activity.setdefault(k, {}).setdefault(d, {}).setdefault(metric, stat)
    day = meshobs.day_of(now)
    gap_since = _since_day(WATCH_GAP_DAYS, now)
    out = []
    for m in favs:
        k = m["public_key"]
        per_day = activity.get(k, {})
        c = names.get(k) or {}
        last = max(filter(None, (last_active(per_day), unrolled.get(k))), default=None)
        heard = max(int(c.get("last_seen") or 0), int(c.get("last_advert") or 0)) or None
        if heard and (last is None or heard > last):
            last = heard
        gap = usual_gap({d: v for d, v in per_day.items() if d >= gap_since})
        t = per_day.get(day, {})
        q = _quiet(last, gap, now, m.get("quiet_after"))
        out.append(
            {
                "public_key": k,
                "name": c.get("name"),
                "packets_today": int(t.get("packets", {}).get("n") or 0),
                "heard_by_today": int(t.get("heard_by", {}).get("n") or 0),
                "quiet_after_set": m.get("quiet_after"),
                "quiet_since": m.get("quiet_since"),
                **q,
                "state": _watch_state(last, q["quiet"], m.get("quiet_since")),
            }
        )
    return out


async def _rollup_marks() -> tuple[str | None, str | None]:
    """The last rolled day and the last row id it had seen."""
    return (
        await meshobs._get_setting(meshobs.ROLLED_SETTING),
        await meshobs._get_setting(meshobs.ROLLED_ID_SETTING),
    )


async def _unrolled_last(
    keys: list[str], now: int, marks: tuple[str | None, str | None] | None = None
) -> dict[str, int]:
    return (await _unrolled(keys, now, marks))[0]


async def _unrolled(
    keys: list[str],
    now: int,
    marks: tuple[str | None, str | None] | None = None,
    oldest: str | None = None,
) -> tuple[dict[str, int], dict[tuple[str, str, str], dict]]:
    """Last time each key was seen in finished days that the daily rows do not show
    yet, from the raw rows: days the rollup has not reached (just after midnight,
    before the first rollup, or several days when it fell behind), back to ``oldest``
    (yesterday by default), and rows written after their day was rolled (a packet
    heard before midnight and written just after the rollup). Also those days' own
    numbers ((day, key, metric) -> stat)."""
    today_start, _ = meshobs.day_bounds(meshobs.day_of(now))
    yesterday = meshobs.day_of(today_start - 1)
    first = min(oldest or yesterday, yesterday)
    done, seen = marks if marks is not None else await _rollup_marks()
    places = ",".join("?" for _ in keys)
    carried = _carried(keys)
    match = f"src_key IN ({places}) OR last_hop_key IN ({places}) OR {carried}"
    params = (*keys, *keys, *(f'%"{k}"%' for k in keys))
    rows: list[dict] = []
    days: dict[tuple[str, str, str], dict] = {}
    wanted, out = set(keys), {}
    if not (done and done >= yesterday):
        start = meshobs.day_bounds(first)[0]
        if done:
            start = max(start, meshobs.day_bounds(done)[1])
        day_rows = await meshobs.obs_between(start, today_start, match, params)
        rows += day_rows
        # Whole days only (from a day start to today's): their own numbers.
        for d, k, m, n, p50, lo, hi, avg in await asyncio.to_thread(meshobs.rollup_rows, day_rows):
            if k in wanted and d < meshobs.day_of(today_start):
                stat = _stat((n, p50, lo, hi, avg))
                if stat is not None:
                    days[(d, k, m)] = stat
    if done and seen and seen.isdigit():
        rows += await meshobs.obs_after_id(int(seen), meshobs.day_bounds(done)[1], match, params)
    for r in rows:
        for k in {r.get("src_key"), r.get("last_hop_key"), *meshobs._repeaters(r)} & wanted:
            out[k] = max(out.get(k, 0), int(r["at"]))
    return out, days


def _watch_state(last: int | None, quiet: bool, quiet_since: int | None) -> str:
    """Once marked quiet, a favorite stays quiet until it is heard after the mark."""
    if last is None:
        return "unknown"
    if quiet or (quiet_since and last <= quiet_since):
        return "quiet"
    return "ok"


@router.get("/watch")
async def watch() -> dict:
    """Favorites as a watch list: heard today, usual gap, quiet or not."""

    async def build():
        items = await watch_list()
        return {
            "nodes": items,
            "chats": await _starred_chats({i["public_key"] for i in items}),
            "quiet": sum(1 for i in items if i["state"] == "quiet"),
        }

    return await _cached(("watch",), build)


async def _starred_chats(watched: set[str]) -> list[dict]:
    """Today's numbers for the contacts starred in the chat list that are not on the
    watch list, so every starred chat row has its line (no quiet state or alerts)."""
    rows = await _fetchall("SELECT public_key FROM contacts WHERE favorite = 1")
    keys = sorted({k for r in rows if (k := (r["public_key"] or "").lower())} - watched)
    live = await today_for(keys)
    return [
        {
            "public_key": k,
            "packets_today": int((live.get((k, "packets")) or {}).get("n") or 0),
            "heard_by_today": int((live.get((k, "heard_by")) or {}).get("n") or 0),
        }
        for k in keys
    ]


# ------------------------------------------------------------- likely route


@router.get("/nodes/{public_key}/likely-route")
async def likely_route(public_key: str, days: int = Query(7, ge=1, le=30)) -> dict:
    """The path this node's packets most often take to us, with the alternatives."""
    key = clean_key(public_key)
    return await _cached(("route", key, days), lambda: _likely_route(key, days))


def _route_hops(path_hex: str, hops: int | None, keys: list, names: dict) -> list[dict]:
    from app.othex import paths

    prefixes = paths.split_path(path_hex, hops)
    out = []
    for i, prefix in enumerate(prefixes):
        k = keys[i] if i < len(keys) else None
        out.append({"prefix": prefix, **_named(k, names)})
    return out


async def _likely_route(key: str, days: int) -> dict:
    from app.othex import paths

    now = _now()
    names = await contact_names()
    rows = await meshobs.obs_between(
        now - days * 86400, now + 1, "src_key = ? AND route = 'flood' AND hops IS NOT NULL", (key,)
    )
    groups: dict[tuple[str, int], list[dict]] = {}
    for r in rows:
        groups.setdefault((r["path_hex"] or "", int(r["hops"])), []).append(r)
    ranked = sorted(groups.items(), key=lambda kv: (-len(kv[1]), -kv[1][-1]["at"]))
    total = len(rows)

    def describe(path_hex: str, hops: int, rs: list[dict]) -> dict:
        latest = rs[-1]
        keys = _repeater_list(latest)
        return {
            "path": path_hex,
            "hops": hops,
            "count": len(rs),
            "share": round(len(rs) / total, 3) if total else None,
            "last_at": latest["at"],
            "ambiguous": bool(latest["ambiguous"]),
            "repeaters": _route_hops(path_hex, hops, keys, names),
        }

    if ranked:
        (p, h), rs = ranked[0]
        return {
            "public_key": key,
            "days": days,
            "source": "heard",
            "heard": total,
            "route": describe(p, h, rs),
            "alternatives": [describe(p2, h2, r2) for (p2, h2), r2 in ranked[1 : 1 + ALTERNATIVES]],
        }
    # Nothing captured yet: the advert path heard most often in the window, resolved
    # the usual way. Shares are of every path heard in the window, not just those shown.
    since = now - days * 86400
    adverts = await _fetchall(
        "SELECT path_hex, path_len, heard_count, last_seen FROM contact_advert_paths "
        "WHERE public_key = ? AND last_seen >= ? "
        "ORDER BY heard_count DESC, last_seen DESC LIMIT ?",
        (key, since, 1 + ALTERNATIVES),
    )
    if not adverts:
        return {
            "public_key": key,
            "days": days,
            "source": "none",
            "heard": 0,
            "route": None,
            "alternatives": [],
        }
    contacts = await paths.load_contacts()
    index = paths.PrefixIndex(contacts)
    sender = index.by_key.get(key)
    me = meshobs._me()
    (sums,) = await _fetchall(
        "SELECT SUM(heard_count) AS n FROM contact_advert_paths "
        "WHERE public_key = ? AND last_seen >= ?",
        (key, since),
    )
    total = int(sums["n"] or 0)

    def from_advert(a: dict) -> dict:
        hops = paths.resolve_hops(
            paths.split_path(a["path_hex"], a["path_len"]),
            index.lookup,
            paths._node_summary(sender) if sender else None,
            me,
        )
        return {
            "path": a["path_hex"],
            "hops": a["path_len"],
            "count": int(a["heard_count"] or 0),
            "share": round(int(a["heard_count"] or 0) / total, 3) if total else None,
            "last_at": a["last_seen"],
            "ambiguous": any(h["ambiguous"] or h["public_key"] is None for h in hops),
            "repeaters": [
                {"prefix": h["prefix"], "public_key": h["public_key"], "name": h["name"]}
                for h in hops
            ],
        }

    return {
        "public_key": key,
        "days": days,
        "source": "adverts",
        "heard": 0,
        "route": from_advert(adverts[0]),
        "alternatives": [from_advert(a) for a in adverts[1:]],
    }


# -------------------------------------------------------------- diagnostics


def short_key(key: Any) -> str | None:
    """The first 4 bytes of a key, enough to tell nodes apart in a report."""
    return str(key)[:8].lower() if key else None


def _scrub(value: Any) -> Any:
    from app.othex import logredact

    if isinstance(value, str):
        return logredact.redact(value)
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


@router.get("/diagnostics")
async def diagnostics() -> dict:
    """A support snapshot of the stats store, safe to share: keys cut to 4 bytes,
    nothing of our own radio (no key, no position), no message text, anything
    key-like redacted."""
    return await _cached(("diagnostics",), _diagnostics)


async def _diagnostics() -> dict:
    from app.othex import meshheard

    now = _now()
    names = await contact_names()
    t = await today()
    by_type: dict[str, int] = {}
    for c in names.values():
        by_type[str(c.get("type"))] = by_type.get(str(c.get("type")), 0) + 1

    async def spans(conn_db):
        async with conn_db.readonly() as conn:
            return await meshobs.retention_spans(conn, now)

    top = sorted(
        ((k, s["n"]) for (k, m), s in t.items() if m == "carried" and k != meshobs.NETWORK_KEY),
        key=lambda kv: -kv[1],
    )[:5]
    try:
        lookups = await meshheard.lookups_enabled()
    except Exception:  # noqa: BLE001
        lookups = False
    report = {
        "generated_at": now,
        "capture": meshobs.capture_counts(),
        "tables": await meshobs._with_table(spans),
        "obs_keep_days": await meshobs.obs_keep_days(),
        "analyzer_lookups": lookups,
        "contacts": {"total": len(names), "by_type": by_type},
        "today": {
            "heard": (t.get((meshobs.NETWORK_KEY, "heard")) or {}).get("n", 0),
            "packets": (t.get((meshobs.NETWORK_KEY, "packets")) or {}).get("n", 0),
            "hops_p50": (t.get((meshobs.NETWORK_KEY, "hops")) or {}).get("p50"),
            "snr_p50": (t.get((meshobs.NETWORK_KEY, "snr")) or {}).get("p50"),
            "top_carriers": [{"key": short_key(k), "carried": n} for k, n in top],
        },
    }
    return _scrub(report)
