"""Othex: hop resolution for message paths, plus the who-hears-whom graph.

Every hop in a MeshCore path is only a 1-3 byte prefix of a repeater's public
key, so one prefix can match several repeaters. We pick the most plausible one
the way meshcore-open's hop resolver does:

  * candidates are repeaters whose key starts with the prefix;
  * a candidate more than MAX_HOP_KM from a known neighbour on the path (the
    previous hop, the sender, the next hop or our own radio for the last hop)
    is rejected: no LoRa hop is that long;
  * among the rest we prefer the repeater nearest the previous hop; when the
    previous hop has no position we fall back to the next hop, then to the most
    recently heard candidate.

Edges for the network graph come from advert paths (contact_advert_paths) and
message paths, weighted by how often each path was heard.
"""

from __future__ import annotations

import json
import logging
import math
import time
from collections.abc import Callable, Iterable
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app import database as _database
from app.path_utils import calculate_packet_hash, parse_packet_envelope

logger = logging.getLogger(__name__)

router = APIRouter(tags=["othex"])

MAX_HOP_KM = 250.0
CONTACT_TYPE_REPEATER = 2
GRAPH_CACHE_SECONDS = 30
GRAPH_MESSAGE_LIMIT = 20000

# Tests swap this for an in-memory Database.
db = None


def _db():
    return db if db is not None else _database.db


# --------------------------------------------------------------------- geometry


def valid_location(lat: Any, lon: Any) -> bool:
    if lat is None or lon is None:
        return False
    try:
        lat_f, lon_f = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    if lat_f == 0.0 and lon_f == 0.0:
        return False
    return -90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0


def distance_km(a: dict | None, b: dict | None) -> float | None:
    if not a or not b:
        return None
    if not valid_location(a.get("lat"), a.get("lon")) or not valid_location(
        b.get("lat"), b.get("lon")
    ):
        return None
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(h)))


# ------------------------------------------------------------------------ paths


def split_path(path_hex: str | None, hop_count: int | None = None) -> list[str]:
    """Split a hex path into hop prefixes (lowercase). hop_count None = 1-byte hops."""
    path_hex = (path_hex or "").strip().lower()
    if not path_hex:
        return []
    if hop_count is None or hop_count <= 0:
        if hop_count == 0:
            return []
        width = 2
    else:
        if len(path_hex) % hop_count:
            return []
        width = len(path_hex) // hop_count
        if width not in (2, 4, 6):
            return []
    return [path_hex[i : i + width] for i in range(0, len(path_hex), width)]


class PrefixIndex:
    """Repeaters indexed by lowercase key prefix (1-3 bytes)."""

    def __init__(self, contacts: Iterable[dict]):
        self.by_key: dict[str, dict] = {}
        self._by_prefix: dict[str, list[dict]] = {}
        for c in contacts:
            key = (c.get("public_key") or "").lower()
            if not key:
                continue
            self.by_key[key] = c
            if c.get("type") != CONTACT_TYPE_REPEATER:
                continue
            for width in (2, 4, 6):
                self._by_prefix.setdefault(key[:width], []).append(c)

    def lookup(self, prefix: str) -> list[dict]:
        return list(self._by_prefix.get(prefix.lower(), []))


def _node_summary(c: dict) -> dict:
    return {
        "public_key": c.get("public_key"),
        "name": c.get("name"),
        "type": c.get("type"),
        "lat": c.get("lat") if valid_location(c.get("lat"), c.get("lon")) else None,
        "lon": c.get("lon") if valid_location(c.get("lat"), c.get("lon")) else None,
        "last_heard": c.get("last_seen") or c.get("last_advert"),
    }


def _recency(c: dict) -> int:
    return int(c.get("last_seen") or c.get("last_advert") or 0)


def _pick(
    candidates: list[dict],
    prev: dict | None,
    nxt: dict | None,
) -> tuple[dict | None, str | None, list[dict]]:
    """Choose one candidate. Returns (chosen, method, annotated candidates)."""
    annotated = []
    for c in candidates:
        d_prev = distance_km(prev, c)
        d_next = distance_km(c, nxt)
        reason = None
        if d_prev is not None and d_prev > MAX_HOP_KM:
            reason = f"{d_prev:.0f} km from the previous hop (over {MAX_HOP_KM:.0f} km)"
        elif d_next is not None and d_next > MAX_HOP_KM:
            reason = f"{d_next:.0f} km from the next hop (over {MAX_HOP_KM:.0f} km)"
        annotated.append(
            {
                **_node_summary(c),
                "distance_prev_km": None if d_prev is None else round(d_prev, 2),
                "distance_next_km": None if d_next is None else round(d_next, 2),
                "rejected": reason is not None,
                "reason": reason,
            }
        )

    viable = [a for a in annotated if not a["rejected"]]
    if not viable:
        return None, None, annotated

    near_prev = sorted(
        (a for a in viable if a["distance_prev_km"] is not None),
        key=lambda a: a["distance_prev_km"],
    )
    near_next = sorted(
        (a for a in viable if a["distance_next_km"] is not None),
        key=lambda a: a["distance_next_km"],
    )
    if len(viable) == 1:
        chosen, method = viable[0], "unique"
    elif near_prev:
        chosen, method = near_prev[0], "nearest_previous"
    elif near_next:
        chosen, method = near_next[0], "nearest_next"
    else:
        chosen = max(viable, key=lambda a: a["last_heard"] or 0)
        method = "most_recent"

    # Present the chosen one first, then the other viable ones, then rejected.
    order = (
        [chosen] + [a for a in viable if a is not chosen] + [a for a in annotated if a["rejected"]]
    )
    return chosen, method, order


def resolve_hops(
    prefixes: list[str],
    lookup: Callable[[str], list[dict]],
    sender: dict | None = None,
    receiver: dict | None = None,
) -> list[dict]:
    """Resolve hop prefixes into repeaters.

    Pass 1 walks from the sender forward, anchoring each hop on the previous
    one. Pass 2 walks back from our radio and re-decides any hop that had no
    positioned previous hop, anchoring it on the next one instead.
    """
    n = len(prefixes)
    cands = [lookup(p) for p in prefixes]
    chosen: list[dict | None] = [None] * n
    methods: list[str | None] = [None] * n
    annotated: list[list[dict]] = [[] for _ in range(n)]
    anchored_prev = [False] * n

    prev = sender if sender and valid_location(sender.get("lat"), sender.get("lon")) else None
    for i in range(n):
        nxt = receiver if i == n - 1 else None
        chosen[i], methods[i], annotated[i] = _pick(cands[i], prev, nxt)
        anchored_prev[i] = prev is not None
        pick = chosen[i]
        if pick and pick["lat"] is not None and methods[i] != "most_recent":
            prev = pick
        else:
            prev = None

    nxt = (
        receiver if receiver and valid_location(receiver.get("lat"), receiver.get("lon")) else None
    )
    for i in range(n - 1, -1, -1):
        if not anchored_prev[i] and nxt is not None:
            chosen[i], methods[i], annotated[i] = _pick(cands[i], None, nxt)
            if methods[i] == "nearest_previous":  # cannot happen without prev; keep it honest
                methods[i] = "nearest_next"
        pick = chosen[i]
        if pick and pick["lat"] is not None and methods[i] != "most_recent":
            nxt = pick
        else:
            nxt = None

    hops = []
    prev_point = sender if sender and valid_location(sender.get("lat"), sender.get("lon")) else None
    for i, prefix in enumerate(prefixes):
        c = chosen[i]
        dist = distance_km(prev_point, c) if c else None
        viable = [a for a in annotated[i] if not a["rejected"]]
        hops.append(
            {
                "index": i,
                "prefix": prefix,
                "public_key": c["public_key"] if c else None,
                "name": c["name"] if c else None,
                "lat": c["lat"] if c else None,
                "lon": c["lon"] if c else None,
                "last_heard": c["last_heard"] if c else None,
                "method": methods[i],
                "ambiguous": len(viable) > 1,
                "distance_km": None if dist is None else round(dist, 2),
                "snr": None,
                "rssi": None,
                "candidates": annotated[i],
            }
        )
        prev_point = c if c and c["lat"] is not None else None
    return hops


# --------------------------------------------------------------------- DB reads


async def _fetchall(sql: str, params: tuple = ()) -> list[dict]:
    async with _db().readonly() as conn:
        async with conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def _table_exists(name: str) -> bool:
    rows = await _fetchall(
        "SELECT name FROM sqlite_master WHERE type='table' AND name = ?", (name,)
    )
    return bool(rows)


async def load_contacts() -> list[dict]:
    return await _fetchall(
        "SELECT public_key, name, type, lat, lon, last_seen, last_advert, first_seen,"
        " direct_path_len FROM contacts"
    )


def self_node() -> dict | None:
    """Our own radio (public key, name, position), if connected."""
    try:
        from app.services.radio_runtime import radio_runtime

        mc = getattr(radio_runtime, "meshcore", None) or getattr(radio_runtime, "_meshcore", None)
        info = getattr(mc, "self_info", None) if mc else None
        if not info:
            return None
        return {
            "public_key": (info.get("public_key") or "").lower() or None,
            "name": info.get("name") or "This radio",
            "type": 1,
            "lat": info.get("adv_lat"),
            "lon": info.get("adv_lon"),
        }
    except Exception:  # noqa: BLE001 - informational only
        return None


def _endpoint(c: dict | None, fallback_name: str, key: str | None = None) -> dict:
    if c:
        out = _node_summary(c)
        return out
    return {
        "public_key": key,
        "name": fallback_name,
        "type": None,
        "lat": None,
        "lon": None,
        "last_heard": None,
    }


# Othex: which of the profile's radios observed a path. A path heard only by an
# extra radio ends at that radio, never at the main one; when nobody can be
# matched the local end is unknown and left out.
def _path_key(path: Any, path_len: Any) -> tuple[str, int | None]:
    """(hex, hop count); the count is None when it was not stored."""
    path_hex = (path or "").lower()
    return path_hex, path_len if isinstance(path_len, int) else None


def _same_path(a: tuple[str, int | None], b: tuple[str, int | None]) -> bool:
    # Othex 1.2.0: an unstored hop count matches any count for the same bytes;
    # guessing 1-byte hops split 2- and 3-byte paths from their heard-by rows.
    return a[0] == b[0] and (a[1] is None or b[1] is None or a[1] == b[1])


def hop_count_for(path_hex: str, hash_size: Any = None) -> int:
    """Hop count of a path stored without one: by the packet's hash size when
    known, else the legacy 1-byte hops."""
    if isinstance(hash_size, int) and hash_size in (1, 2, 3):
        width = hash_size * 2
        if len(path_hex) % width == 0:
            return len(path_hex) // width
    return len(path_hex) // 2


def fill_hop_counts(paths: list[dict], hash_size: Any = None) -> list[dict]:
    """Othex 1.2.0: copies of ``paths`` with every missing path_len filled in.

    A missing count comes from another observation of the same bytes that has
    one, else from the packet's hash size, else the legacy 1-byte hops.
    """
    known: dict[str, set[int]] = {}
    for p in paths:
        if isinstance(p, dict) and isinstance(p.get("path_len"), int):
            known.setdefault((p.get("path") or "").lower(), set()).add(p["path_len"])
    out = []
    for p in paths:
        if not isinstance(p, dict):
            continue
        if isinstance(p.get("path_len"), int):
            out.append(p)
            continue
        path_hex = (p.get("path") or "").lower()
        sibling = known.get(path_hex)
        if sibling and len(sibling) == 1:
            count = next(iter(sibling))
        else:
            count = hop_count_for(path_hex, hash_size)
        out.append({**p, "path_len": count})
    return out


def _observer(rows: list[dict] | None, path_hex: str, hop_count: Any) -> tuple[str, dict | None]:
    """('primary' | 'radio' | 'unknown', matching heard-by row) for one path.

    Rows without radio attribution (no ``is_primary``), or no rows at all, mean
    a single-radio setup where the main radio heard everything.
    """
    attributed = [r for r in rows or [] if "is_primary" in r and r.get("kind") != "sent"]
    if not attributed:
        return "primary", None
    want = _path_key(path_hex, hop_count)
    matches = [
        r for r in attributed if _same_path(_path_key(r.get("path"), r.get("path_len")), want)
    ]
    for r in matches:
        if r.get("is_primary"):
            return "primary", r
    if matches:
        return "radio", matches[0]
    return "unknown", None


def _radio_endpoint(row: dict, index: PrefixIndex) -> dict:
    """An extra radio of this profile as a path endpoint."""
    key = (row.get("radio_pubkey") or "").lower() or None
    c = index.by_key.get(key) if key else None
    out = _node_summary(c) if c else _endpoint(None, row.get("radio") or "Other radio", key)
    if out.get("lat") is None and valid_location(row.get("radio_lat"), row.get("radio_lon")):
        out["lat"], out["lon"] = row["radio_lat"], row["radio_lon"]
    if row.get("radio"):
        out["name"] = row["radio"]
    return out


def _local_end(
    rows: list[dict] | None, path_hex: str, hop_count: Any, me: dict | None, index: PrefixIndex
) -> dict:
    who, row = _observer(rows, path_hex, hop_count)
    if who == "primary":
        return dict(me) if me else _endpoint(None, "This radio")
    if who == "radio" and row is not None:
        return _radio_endpoint(row, index)
    return _endpoint(None, "Unknown radio")


def group_paths(paths: list[dict], hash_size: int | None = None) -> list[dict]:
    """Group raw path observations by (path, hop count): heard N times."""
    groups: dict[tuple[str, int | None], dict] = {}
    for p in fill_hop_counts(paths, hash_size):
        path_hex = (p.get("path") or "").lower()
        hop_count = p.get("path_len")
        key = (path_hex, hop_count)
        g = groups.get(key)
        at = p.get("received_at")
        if g is None:
            g = groups[key] = {
                "path": path_hex,
                "path_len": hop_count,
                "heard_count": 0,
                "first_heard": at,
                "last_heard": at,
                "snr": p.get("snr"),
                "rssi": p.get("rssi"),
                "best_snr": p.get("snr"),
            }
        g["heard_count"] += 1
        if at is not None:
            if g["first_heard"] is None or at < g["first_heard"]:
                g["first_heard"] = at
            if g["last_heard"] is None or at >= g["last_heard"]:
                g["last_heard"] = at
                if p.get("snr") is not None:
                    g["snr"] = p.get("snr")
                if p.get("rssi") is not None:
                    g["rssi"] = p.get("rssi")
        snr = p.get("snr")
        if snr is not None and (g["best_snr"] is None or snr > g["best_snr"]):
            g["best_snr"] = snr
    return sorted(groups.values(), key=lambda g: (-g["heard_count"], g["path_len"] or 0))


def build_path_report(
    message: dict,
    contacts: list[dict],
    me: dict | None,
    heard_rows: list[dict] | None = None,
    packet_hash: str | None = None,
    hash_size: int | None = None,
) -> dict:
    index = PrefixIndex(contacts)
    outgoing = bool(message.get("outgoing"))
    sender_key = None
    # Othex: a send through an extra radio starts at that radio
    sent_by = next(
        (r for r in heard_rows or [] if r.get("kind") == "sent" and "is_primary" in r), None
    )
    if outgoing and sent_by is not None and not sent_by.get("is_primary"):
        sender = _radio_endpoint(sent_by, index)
    elif outgoing:
        sender = dict(me) if me else _endpoint(None, "This radio")
    else:
        if message.get("type") == "PRIV":
            sender_key = (
                message.get("sender_key") or message.get("conversation_key") or ""
            ).lower()
        else:
            sender_key = (message.get("sender_key") or "").lower() or None
        c = index.by_key.get(sender_key) if sender_key else None
        sender = _endpoint(c, message.get("sender_name") or "Unknown sender", sender_key)
    default_receiver = dict(me) if me else _endpoint(None, "This radio")

    raw_paths: list[dict] = []
    try:
        raw_paths = json.loads(message.get("paths") or "[]") or []
    except (TypeError, ValueError):
        raw_paths = []

    out_paths = []
    for g in group_paths(raw_paths if isinstance(raw_paths, list) else [], hash_size):
        # Othex: the path ends at the radio that heard it
        receiver = _local_end(heard_rows, g["path"], g["path_len"], me, index)
        prefixes = split_path(g["path"], g["path_len"])
        hops = resolve_hops(prefixes, index.lookup, sender, receiver)
        if hops:
            hops[-1]["snr"] = g["snr"]
            hops[-1]["rssi"] = g["rssi"]
        last_point = None
        if hops:
            h = hops[-1]
            last_point = h if h["lat"] is not None else None
        else:
            last_point = sender
        to_receiver = distance_km(last_point, receiver)
        legs = [h["distance_km"] for h in hops] + [to_receiver]
        total = sum(d for d in legs if d is not None) if any(d is not None for d in legs) else None
        out_paths.append(
            {
                **g,
                "hops": hops,
                "receiver": receiver,
                "to_receiver_km": None if to_receiver is None else round(to_receiver, 2),
                "total_km": None if total is None else round(total, 2),
                "complete": all(d is not None for d in legs),
            }
        )
    # Othex: the report's receiver is the one of the most heard path
    receiver = out_paths[0]["receiver"] if out_paths else default_receiver

    heard_by = []
    for row in heard_rows or []:
        if row.get("kind") == "sent":  # the sending radio, not a hearing
            continue
        heard_by.append(
            {
                "radio": row.get("radio") or row.get("radio_name") or row.get("radio_id"),
                "path": row.get("path") or row.get("path_hex"),
                "path_len": row.get("path_len"),
                "snr": row.get("snr"),
                "rssi": row.get("rssi"),
                "heard_at": row.get("heard_at") or row.get("received_at") or row.get("timestamp"),
            }
        )

    return {
        "message_id": message.get("id"),
        "outgoing": outgoing,
        "sender": sender,
        "receiver": receiver,
        "packet_hash": packet_hash,
        "paths": out_paths,
        "heard_count": sum(p["heard_count"] for p in out_paths),
        "heard_by": heard_by,
    }


async def _message_heard_rows(message_id: int) -> list[dict]:
    """Multi-radio heard-by rows, when that table exists (another module owns it)."""
    try:
        if not await _table_exists("othex_message_heard"):
            return []
        if not await _table_exists("othex_radios"):
            return await _fetchall(
                "SELECT * FROM othex_message_heard WHERE message_id = ? AND kind != 'sent' "
                "ORDER BY rowid",
                (message_id,),
            )
        # named by the radio's label rather than its number; 'sent' rows mark the
        # sending radio (the report skips them as hearings). Othex: which radio
        # heard each path decides where that path ends.
        rows = await _fetchall(
            "SELECT h.*, COALESCE(r.label, 'Removed radio') AS radio, "
            "COALESCE(r.is_primary, 0) AS is_primary, "
            "COALESCE(h.radio_pubkey, r.pubkey) AS radio_pubkey "
            "FROM othex_message_heard h LEFT JOIN othex_radios r ON r.id = h.radio_id "
            "WHERE h.message_id = ? ORDER BY h.rowid",
            (message_id,),
        )
        _add_radio_positions(rows)
        return rows
    except Exception as exc:  # noqa: BLE001 - optional enrichment
        logger.debug("othex_message_heard read failed: %s", exc)
        return []


def _add_radio_positions(rows: list[dict]) -> None:
    """Othex: the live advertised position of each extra radio, when connected."""
    try:
        from app.othex.radios import manager
    except Exception:  # noqa: BLE001 - informational only
        return
    for row in rows:
        if row.get("is_primary"):
            continue
        radio_id = row.get("radio_id")
        link = manager.links.get(radio_id) if radio_id is not None else None
        info = getattr(getattr(link, "mc", None), "self_info", None) if link else None
        if isinstance(info, dict):
            row["radio_lat"], row["radio_lon"] = info.get("adv_lat"), info.get("adv_lon")


async def _packet_hash_for(message_id: int) -> str | None:
    rows = await _fetchall(
        "SELECT data FROM raw_packets WHERE message_id = ? ORDER BY id LIMIT 1", (message_id,)
    )
    if not rows or not rows[0].get("data"):
        # Othex 1.1.7: our own channel send nobody echoed: rebuild its hash.
        from app.othex.meshheard import own_send_hash

        sent = await _fetchall(
            "SELECT type, outgoing, conversation_key, sender_timestamp, text, sender_name "
            "FROM messages WHERE id = ?",
            (message_id,),
        )
        return own_send_hash(sent[0]) if sent else None
    h = calculate_packet_hash(bytes(rows[0]["data"]))
    return None if h == "0" * 16 else h.lower()


async def _attach_hash_sizes(messages: list[dict]) -> None:
    """Othex 1.2.0: sets ``hash_size`` on messages whose stored paths lack a hop
    count, from their stored packet, so legacy multi-byte paths split right."""

    def legacy(m: dict) -> bool:
        try:
            entries = json.loads(m.get("paths") or "[]") or []
        except (TypeError, ValueError):
            return False
        return isinstance(entries, list) and any(
            isinstance(p, dict) and not isinstance(p.get("path_len"), int) for p in entries
        )

    wanted = [m["id"] for m in messages if m.get("id") is not None and legacy(m)]
    sizes: dict[int, int] = {}
    for i in range(0, len(wanted), 500):
        chunk = wanted[i : i + 500]
        marks = ",".join("?" for _ in chunk)
        rows = await _fetchall(
            f"SELECT message_id, data FROM raw_packets WHERE message_id IN ({marks}) ORDER BY id",
            tuple(chunk),
        )
        for r in rows:
            mid = int(r["message_id"])
            if mid in sizes or not r.get("data"):
                continue
            envelope = parse_packet_envelope(bytes(r["data"]))
            if envelope is not None:
                sizes[mid] = envelope.hash_size
    for m in messages:
        if m.get("id") in sizes:
            m["hash_size"] = sizes[m["id"]]


async def _packet_hash_size(message_id: int) -> int | None:
    """Othex 1.2.0: bytes per hop of the message's stored packet, when there is one."""
    rows = await _fetchall(
        "SELECT data FROM raw_packets WHERE message_id = ? ORDER BY id LIMIT 1", (message_id,)
    )
    if not rows or not rows[0].get("data"):
        return None
    envelope = parse_packet_envelope(bytes(rows[0]["data"]))
    return envelope.hash_size if envelope is not None else None


@router.get("/messages/{message_id}/path")
async def message_path(message_id: int) -> dict:
    rows = await _fetchall("SELECT * FROM messages WHERE id = ?", (message_id,))
    if not rows:
        raise HTTPException(status_code=404, detail="Message not found")
    contacts = await load_contacts()
    return build_path_report(
        rows[0],
        contacts,
        self_node(),
        heard_rows=await _message_heard_rows(message_id),
        packet_hash=await _packet_hash_for(message_id),
        hash_size=await _packet_hash_size(message_id),
    )


# ------------------------------------------------------------------------ graph


def _chain_edges(chain: list[str | None]) -> list[tuple[str, str]]:
    """Consecutive (heard, hearer) pairs; unknown hops break the chain."""
    edges = []
    for a, b in zip(chain, chain[1:], strict=False):
        if a and b and a != b:
            edges.append((a, b))
    return edges


def build_graph(
    contacts: list[dict],
    advert_paths: list[dict],
    messages: list[dict],
    me: dict | None,
    heard: dict[int, list[dict]] | None = None,
) -> dict:
    """Directed who-hears-whom graph. Edge a->b means b heard a.

    Othex: ``heard`` maps message id to its heard-by rows; a message path heard
    only by an extra radio ends at that radio (or nowhere when unknown).
    """
    index = PrefixIndex(contacts)
    me_key = (me or {}).get("public_key")
    edges: dict[tuple[str, str], dict] = {}
    resolved_cache: dict[tuple, list[dict]] = {}
    own_radios: dict[str, dict] = {}

    def add(
        chain: list[str | None],
        count: int,
        last: int | None,
        snr: float | None,
        local_key: str | None = me_key,
    ):
        pairs = _chain_edges(chain)
        for i, (a, b) in enumerate(pairs):
            e = edges.get((a, b))
            if e is None:
                e = edges[(a, b)] = {
                    "source": a,
                    "target": b,
                    "count": 0,
                    "last_heard": None,
                    "snr_sum": 0.0,
                    "snr_n": 0,
                }
            e["count"] += count
            if last is not None and (e["last_heard"] is None or last > e["last_heard"]):
                e["last_heard"] = last
            # SNR is only measured by our radio, so only the final leg gets it.
            if snr is not None and local_key and b == local_key and i == len(pairs) - 1:
                e["snr_sum"] += float(snr) * count
                e["snr_n"] += count

    def chain_for(
        sender_key: str | None,
        path_hex: str,
        hop_count: int | None,
        receiver: dict | None = me,
    ) -> list[str | None]:
        local_key = (receiver or {}).get("public_key") if receiver else None
        cache_key = (sender_key, path_hex, hop_count, local_key)
        hops = resolved_cache.get(cache_key)
        if hops is None:
            sender = index.by_key.get(sender_key) if sender_key else None
            if sender_key and sender_key == me_key:
                sender = me
            hops = resolve_hops(
                split_path(path_hex, hop_count),
                index.lookup,
                _node_summary(sender) if sender else None,
                receiver,
            )
            resolved_cache[cache_key] = hops
        return [sender_key] + [h["public_key"] for h in hops] + [local_key]

    for ap in advert_paths:
        key = (ap.get("public_key") or "").lower()
        add(
            chain_for(key, ap.get("path_hex") or "", ap.get("path_len")),
            int(ap.get("heard_count") or 1),
            ap.get("last_seen"),
            None,
        )

    for m in messages:
        try:
            paths = json.loads(m.get("paths") or "[]") or []
        except (TypeError, ValueError):
            continue
        if m.get("outgoing"):
            continue  # echoes of our own sends: the chain ends where it started
        if m.get("type") == "PRIV":
            sender_key = (m.get("sender_key") or m.get("conversation_key") or "").lower()
        else:
            sender_key = (m.get("sender_key") or "").lower() or None
        msg_id = m.get("id")
        rows = (heard or {}).get(msg_id) if msg_id is not None else None
        for p in fill_hop_counts(paths if isinstance(paths, list) else [], m.get("hash_size")):
            hop_count = p.get("path_len")
            path_hex = (p.get("path") or "").lower()
            # Othex: end the chain at the radio that heard this path
            receiver = _graph_end(rows, path_hex, hop_count, me, index, own_radios)
            chain = chain_for(sender_key, path_hex, hop_count, receiver)
            local_key = (receiver or {}).get("public_key")
            add(chain, 1, p.get("received_at"), p.get("snr"), local_key)

    node_keys = {k for e in edges for k in (e[0], e[1])}
    nodes = []
    for k in sorted(node_keys):
        if k == me_key and me:
            nodes.append({**_node_summary(me), "is_self": True})
            continue
        c = index.by_key.get(k)
        if k in own_radios:  # Othex: an extra radio of this profile, by its label
            nodes.append({**own_radios[k], "is_self": False})
        elif c:
            nodes.append({**_node_summary(c), "is_self": False})
        else:
            nodes.append({**_endpoint(None, k[:12], k), "is_self": False})

    edge_list = []
    for e in edges.values():
        snr = round(e["snr_sum"] / e["snr_n"], 1) if e["snr_n"] else None
        edge_list.append(
            {
                "source": e["source"],
                "target": e["target"],
                "count": e["count"],
                "last_heard": e["last_heard"],
                "snr": snr,
                "quality": snr_quality(snr),
            }
        )
    edge_list.sort(key=lambda e: -e["count"])
    return {"self_key": me_key, "nodes": nodes, "edges": edge_list}


def _graph_end(
    rows: list[dict] | None,
    path_hex: str,
    hop_count: Any,
    me: dict | None,
    index: PrefixIndex,
    own_radios: dict[str, dict],
) -> dict | None:
    """Othex: the local end of one message path; None when it is not known."""
    who, row = _observer(rows, path_hex, hop_count)
    if who == "primary":
        return me
    if who == "radio" and row is not None:
        end = _radio_endpoint(row, index)
        if end.get("public_key"):
            own_radios[end["public_key"]] = end
            return end
    return None


def snr_quality(snr: float | None) -> str:
    if snr is None:
        return "unknown"
    if snr >= 5:
        return "good"
    if snr >= -5:
        return "fair"
    return "poor"


_graph_cache: dict[tuple[str, int], tuple[float, dict]] = {}


async def graph_for(days: int, hours: int | None = None) -> dict:
    """Graph for the last ``days`` days, or the last ``hours`` hours when given."""
    now = time.time()
    cache_key = ("h", hours) if hours else ("d", days)
    hit = _graph_cache.get(cache_key)
    if hit and now - hit[0] < GRAPH_CACHE_SECONDS:
        return hit[1]
    window = hours * 3600 if hours else days * 86400
    since = int(now) - window
    contacts = await load_contacts()
    advert_paths = await _fetchall(
        "SELECT public_key, path_hex, path_len, heard_count, last_seen"
        " FROM contact_advert_paths WHERE last_seen >= ?",
        (since,),
    )
    messages = await _fetchall(
        "SELECT id, type, conversation_key, sender_key, outgoing, paths FROM messages"
        " WHERE received_at >= ? AND paths IS NOT NULL ORDER BY received_at DESC LIMIT ?",
        (since, GRAPH_MESSAGE_LIMIT),
    )
    await _attach_hash_sizes(messages)
    heard = await _graph_heard_rows(since)
    graph = build_graph(contacts, advert_paths, messages, self_node(), heard)
    graph["days"] = days if not hours else max(1, math.ceil(hours / 24))
    graph["hours"] = hours
    # Othex: say how much was read, so the UI can label counts as estimates.
    # Advert path counts are lifetime totals for paths last heard in the window.
    graph["messages_read"] = len(messages)
    graph["message_limit"] = GRAPH_MESSAGE_LIMIT
    _graph_cache[cache_key] = (now, graph)
    return graph


async def _graph_heard_rows(since: int) -> dict[int, list[dict]]:
    """Othex: heard-by rows (with the hearing radio) for messages in the window."""
    try:
        if not await _table_exists("othex_message_heard") or not await _table_exists(
            "othex_radios"
        ):
            return {}
        rows = await _fetchall(
            "SELECT h.message_id, h.radio_id, h.kind, h.path, h.path_len, "
            "COALESCE(r.label, 'Removed radio') AS radio, "
            "COALESCE(r.is_primary, 0) AS is_primary, "
            "COALESCE(h.radio_pubkey, r.pubkey) AS radio_pubkey "
            "FROM othex_message_heard h JOIN messages m ON m.id = h.message_id "
            "LEFT JOIN othex_radios r ON r.id = h.radio_id "
            "WHERE m.received_at >= ? AND h.kind != 'sent' ORDER BY h.id",
            (since,),
        )
    except Exception as exc:  # noqa: BLE001 - optional enrichment
        logger.debug("othex_message_heard read failed: %s", exc)
        return {}
    _add_radio_positions(rows)
    out: dict[int, list[dict]] = {}
    for r in rows:
        out.setdefault(int(r["message_id"]), []).append(r)
    return out


@router.get("/network/graph")
async def network_graph(
    days: int = Query(7, ge=1, le=90),
    hours: int | None = Query(None, ge=1, le=90 * 24),
) -> dict:
    return await graph_for(days, hours)


@router.get("/nodes/{public_key}")
async def node_detail(public_key: str, days: int = Query(30, ge=1, le=90)) -> dict:
    key = public_key.strip().lower()
    rows = await _fetchall("SELECT * FROM contacts WHERE public_key = ?", (key,))
    if not rows:
        raise HTTPException(status_code=404, detail="Node not found")
    contact = rows[0]
    contacts = await load_contacts()
    index = PrefixIndex(contacts)
    me = self_node()
    advert_rows = await _fetchall(
        "SELECT path_hex, path_len, heard_count, first_seen, last_seen"
        " FROM contact_advert_paths WHERE public_key = ? ORDER BY last_seen DESC",
        (key,),
    )
    sender = _node_summary(contact)
    advert_paths = [
        {
            **r,
            "hops": resolve_hops(
                split_path(r["path_hex"], r["path_len"]), index.lookup, sender, me
            ),
        }
        for r in advert_rows
    ]
    graph = await graph_for(days)
    names = {n["public_key"]: n for n in graph["nodes"]}
    heard_by = [
        {**names.get(e["target"], {"public_key": e["target"]}), **_edge_stats(e)}
        for e in graph["edges"]
        if e["source"] == key
    ]
    hears = [
        {**names.get(e["source"], {"public_key": e["source"]}), **_edge_stats(e)}
        for e in graph["edges"]
        if e["target"] == key
    ]
    return {
        "contact": contact,
        "advert_paths": advert_paths,
        "heard_by": heard_by,
        "hears": hears,
        "days": days,
    }


def _edge_stats(e: dict) -> dict:
    return {
        "count": e["count"],
        "last_heard": e["last_heard"],
        "snr": e["snr"],
        "quality": e["quality"],
    }


@router.get("/nodes")
async def node_directory(days: int = Query(30, ge=1, le=90)) -> list[dict]:
    """Every known node with hops (shortest advert path) and our last-leg SNR."""
    contacts = await load_contacts()
    hop_rows = await _fetchall(
        "SELECT public_key, MIN(path_len) AS hops, SUM(heard_count) AS adverts"
        " FROM contact_advert_paths GROUP BY public_key"
    )
    hops = {r["public_key"]: r for r in hop_rows}
    graph = await graph_for(days)
    me_key = graph.get("self_key")
    snr: dict[str, float] = {}
    for e in graph["edges"]:
        if e["target"] == me_key and e["snr"] is not None:
            snr[e["source"]] = e["snr"]
    out = []
    for c in contacts:
        key = c["public_key"]
        h = hops.get(key)
        hop_count = h["hops"] if h else None
        if hop_count is None and c.get("direct_path_len") is not None and c["direct_path_len"] >= 0:
            hop_count = c["direct_path_len"]
        out.append(
            {
                **_node_summary(c),
                "first_seen": c.get("first_seen"),
                "last_advert": c.get("last_advert"),
                "hops": hop_count,
                "adverts_heard": h["adverts"] if h else 0,
                "snr": snr.get(key),
            }
        )
    out.sort(key=lambda n: -(n["last_heard"] or 0))
    return out


# --------------------------------------------------------------- signal history

SIGNAL_HISTORY_MAX_POINTS = 500


def signal_points(
    key: str,
    contacts: list[dict],
    messages: list[dict],
    me: dict | None,
    heard: dict[int, list[dict]] | None = None,
) -> list[dict]:
    """Stored observations of ``key`` as the last hop into one of our radios.

    The same rule as the directory's SNR: a message path whose final leg (the
    sender for a direct path, else the last resolved repeater) is this node.
    Only that final leg is measured by our radio. Oldest first.
    """
    key = key.lower()
    index = PrefixIndex(contacts)
    me_key = (me or {}).get("public_key")
    cache: dict[tuple, str | None] = {}
    out: list[dict] = []
    for m in messages:
        if m.get("outgoing"):
            continue
        try:
            paths = json.loads(m.get("paths") or "[]") or []
        except (TypeError, ValueError):
            continue
        if m.get("type") == "PRIV":
            sender_key = (m.get("sender_key") or m.get("conversation_key") or "").lower()
        else:
            sender_key = (m.get("sender_key") or "").lower() or None
        msg_id = m.get("id")
        rows = (heard or {}).get(msg_id) if msg_id is not None else None
        for p in fill_hop_counts(paths if isinstance(paths, list) else [], m.get("hash_size")):
            snr, rssi = p.get("snr"), p.get("rssi")
            if snr is None and rssi is None:
                continue
            path_hex = (p.get("path") or "").lower()
            hop_count = p.get("path_len")
            who, row = _observer(rows, path_hex, hop_count)
            if who == "unknown":
                continue
            receiver = me if who == "primary" else _radio_endpoint(row or {}, index)
            # The last hop depends on which radio heard it: key on that radio too.
            ck = (
                sender_key,
                path_hex,
                hop_count,
                who,
                receiver.get("public_key") if receiver else None,
                receiver.get("name") if receiver else None,
                receiver.get("lat") if receiver else None,
                receiver.get("lon") if receiver else None,
            )
            if ck not in cache:
                prefixes = split_path(path_hex, hop_count)
                if not prefixes:
                    cache[ck] = sender_key
                else:
                    sender = index.by_key.get(sender_key) if sender_key else None
                    if sender_key and sender_key == me_key:
                        sender = me
                    hops = resolve_hops(
                        prefixes,
                        index.lookup,
                        _node_summary(sender) if sender else None,
                        receiver,
                    )
                    cache[ck] = hops[-1]["public_key"] if hops else None
            if cache[ck] != key:
                continue
            radio = None
            if who == "radio" and row is not None:
                radio = row.get("radio")
            out.append(
                {
                    "at": p.get("received_at") or m.get("received_at"),
                    "snr": snr,
                    "rssi": rssi,
                    "radio": radio,
                }
            )
    out.sort(key=lambda r: r["at"] or 0)
    return out


@router.get("/nodes/{public_key}/signal-history")
async def node_signal_history(public_key: str, days: int = Query(7, ge=1, le=90)) -> dict:
    """Read-only: SNR/RSSI of this node as heard by our radios, from stored paths."""
    key = public_key.strip().lower()
    rows = await _fetchall("SELECT public_key FROM contacts WHERE public_key = ?", (key,))
    if not rows:
        raise HTTPException(status_code=404, detail="Node not found")
    since = int(time.time()) - days * 86400
    contacts = await load_contacts()
    messages = await _fetchall(
        "SELECT id, type, conversation_key, sender_key, outgoing, paths, received_at"
        " FROM messages WHERE received_at >= ? AND paths IS NOT NULL"
        " ORDER BY received_at DESC LIMIT ?",
        (since, GRAPH_MESSAGE_LIMIT),
    )
    await _attach_hash_sizes(messages)
    heard = await _graph_heard_rows(since)
    points = signal_points(key, contacts, messages, self_node(), heard)
    truncated = len(points) > SIGNAL_HISTORY_MAX_POINTS
    if truncated:
        points = points[-SIGNAL_HISTORY_MAX_POINTS:]
    snrs = [p["snr"] for p in points if p["snr"] is not None]
    return {
        "public_key": key,
        "days": days,
        "points": points,
        "count": len(points),
        "truncated": truncated or len(messages) >= GRAPH_MESSAGE_LIMIT,
        "snr_min": min(snrs) if snrs else None,
        "snr_max": max(snrs) if snrs else None,
        "snr_avg": round(sum(snrs) / len(snrs), 1) if snrs else None,
        "last_at": points[-1]["at"] if points else None,
        # Othex 1.2.0: advert sightings and RSSI over 7/30 days, from the stats store
        **await _advert_history(key, days),
    }


async def _advert_history(key: str, days: int) -> dict:
    from app.othex import meshstats

    return await meshstats.advert_history(key, days)
