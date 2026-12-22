"""Othex: alerts on a closed app or a dark screen (Web Push).

The core app pushes only the conversations on its one global push list, so a
subscribed device stays quiet until someone adds conversations there. Othex
adds per-device rules on top of that list:

- DMs and mentions of our radio's name ("@[name]") alert;
- in mode "all", every other channel or room message alerts too;
- each device keeps its own mode and its own muted conversations. The page
  sends them from that device's "Sounds and alerts" settings
  (``PUT /api/othex/alerts/device``), keyed by the push endpoint;
- the core app's channel mute still silences a channel everywhere, and the core app's
  own push list keeps working as before.

Othex 1.2.0: a device can also opt in to watch alerts (``nodes``): a favorite
node that went quiet, and the same node heard again (``app.othex.meshwatch``
decides; ``send_node_alert`` sends). Off unless the device turns it on.

A device without saved rules (it has not opened the app since alerts came in)
gets DMs and mentions only; the app saves its rules on the next open. Muting a
conversation on a device also silences the core app's push list there. Blocked
senders and our own messages never alert.

Messages the radio kept while nothing was connected (drained on connect) are
marked ``othex_backfill``: the page does not chime for them, and only DMs and
mentions among them push.

Delivery: pushes carry a TTL (a phone in deep sleep still gets them when it
wakes) and ``Urgency: high`` so the push service does not hold them back.
Channel chatter gets a short TTL and a per-channel ``Topic``, so a backlog
for an offline phone collapses to the newest message per channel. The Topic
is a keyed hash: push services see it unencrypted, and a channel's key is its
secret.

The service worker (``frontend/public/sw.js``) shows the notification. It
stays quiet while the app is on screen, because the page plays its own chime
there.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import hashlib
import hmac
import json
import logging
import re
import time
import weakref
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, StrictBool, field_validator

from app.database import db  # tests patch app.othex.push_alerts.db

logger = logging.getLogger(__name__)

MODES = ("all", "important")
DEFAULT_MODE = "all"  # what a device's settings page starts with
UNSAVED_MODE = "important"  # a subscribed device that has not saved rules yet
MAX_MUTED = 500
MAX_ENDPOINT = 2048
_STATE_KEY = re.compile(r"^(channel-[0-9a-fA-F]{32}|contact-[0-9a-fA-F]{8,64})$")

DM_TTL = 6 * 3600
CHANNEL_TTL = 10 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS othex_push_device (
    endpoint TEXT PRIMARY KEY,
    mode TEXT NOT NULL DEFAULT 'all',
    muted TEXT NOT NULL DEFAULT '[]',
    updated_at INTEGER NOT NULL,
    nodes INTEGER NOT NULL DEFAULT 0
)
"""
NODE_TTL = 3600  # a watch alert an hour old is old news

_schema_ready: weakref.WeakSet = weakref.WeakSet()  # databases that have the table


async def ensure_schema() -> None:
    if db in _schema_ready:
        return
    async with db.tx() as conn:
        await conn.execute(SCHEMA)
        async with conn.execute("PRAGMA table_info(othex_push_device)") as cur:
            have = {r[1] for r in await cur.fetchall()}
        if "nodes" not in have:  # a table made before 1.2.0
            await conn.execute(
                "ALTER TABLE othex_push_device ADD COLUMN nodes INTEGER NOT NULL DEFAULT 0"
            )
    _schema_ready.add(db)


# ------------------------------------------------------------------ queued on the radio

_queue_drain: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "othex_queue_drain", default=False
)


_draining = 0  # queue drains running now, on any radio
# A drain cut short (a reply slower than its timeout, an error) leaves the rest of the
# queue to come later: that radio's backlog stays open until it says the queue is empty
# (NO_MORE_MSGS), or at most BACKLOG_OPEN_SECONDS.
BACKLOG_OPEN_SECONDS = 300
_backlog_open: dict[int, tuple[float, object]] = {}  # id(radio) -> (until, subscription)
_drain_done: contextvars.ContextVar[list[bool] | None] = contextvars.ContextVar(
    "othex_drain_done", default=None
)


@contextlib.contextmanager
def queued_on_radio(mc=None):
    """Messages stored inside this block were kept on the radio while nothing was connected.

    With the radio (``mc``) given, a drain that ends without ``queue_done()`` keeps
    that radio's backlog open (see ``adopt_running_drain``)."""
    global _draining
    if mc is not None:
        _close_backlog(mc)  # this drain reads what an earlier one left
    token = _queue_drain.set(True)
    done = [False]
    done_token = _drain_done.set(done)
    _draining += 1
    try:
        yield
    finally:
        _draining -= 1
        _drain_done.reset(done_token)
        _queue_drain.reset(token)
        if mc is not None:
            _close_backlog(mc)
            if not done[0]:
                _open_backlog(mc)


def queue_done() -> None:
    """Called by a drain when nothing more of the queue will come: the radio said it is
    empty, or reading it was stopped (the rest stays on the radio)."""
    done = _drain_done.get()
    if done is not None:
        done[0] = True


def _open_backlog(mc) -> None:
    from meshcore import EventType

    key = id(mc)
    sub = None
    with contextlib.suppress(Exception):
        # one loop turn later: a late message dispatched just before it has had its
        # handler task created but not yet started, and that task must still see it open
        sub = mc.subscribe(
            EventType.NO_MORE_MSGS,
            lambda _e: asyncio.get_running_loop().call_soon(_close_backlog, mc),
        )
    _backlog_open[key] = (time.monotonic() + BACKLOG_OPEN_SECONDS, sub)
    with contextlib.suppress(RuntimeError):
        # ends on time even when no message comes to look (a radio that never came back)
        asyncio.get_running_loop().call_later(BACKLOG_OPEN_SECONDS + 1, _backlog_pending)


def _close_backlog(mc) -> None:
    _, sub = _backlog_open.pop(id(mc), (0.0, None))
    if sub is not None:
        with contextlib.suppress(Exception):
            sub.unsubscribe()


def _backlog_pending() -> bool:
    now = time.monotonic()
    for key, (until, sub) in list(_backlog_open.items()):
        if until <= now:
            _backlog_open.pop(key, None)
            if sub is not None:
                with contextlib.suppress(Exception):
                    sub.unsubscribe()
    return bool(_backlog_open)


def in_queue_drain() -> bool:
    return _queue_drain.get()


@contextlib.contextmanager
def adopt_running_drain():
    """Around the library's message handlers: the library runs them as tasks of their
    own, outside the drain's block, so a message handed over while a drain runs, or
    while a drain cut short left a radio's backlog open, is marked as queued (for that
    one call; the caller's task is left as it was)."""
    queued = _draining or _backlog_pending()
    token = _queue_drain.set(True) if queued and not _queue_drain.get() else None
    try:
        yield
    finally:
        if token is not None:
            _queue_drain.reset(token)


# ------------------------------------------------------------------ who we are


def radio_name() -> str | None:
    """The primary radio's own node name (None while it is not known)."""
    try:
        from app.services.radio_runtime import radio_runtime

        mc = radio_runtime.meshcore
        info = getattr(mc, "self_info", None) if mc is not None else None
        name = info.get("name") if isinstance(info, dict) else None
        return name or None
    except Exception:  # noqa: BLE001
        return None


def _trim_symbols(name: str) -> str:
    """The name without leading or trailing emoji and symbols ("⚡️Rowan" -> "Rowan")."""
    start, end = 0, len(name)
    while start < end and not name[start].isalnum():
        start += 1
    while end > start and not name[end - 1].isalnum():
        end -= 1
    return name[start:end]


def name_variants(name: str | None) -> set[str]:
    if not name or not name.strip():
        return set()
    full = name.strip()
    return {v.lower() for v in (full, _trim_symbols(full)) if v}


def mentions_me(text: str | None, name: str | None) -> bool:
    """True when ``text`` holds "@[our name]" (also without the name's emoji).

    The closing bracket must end the mention: "@[Pat]West]" names someone else.
    Same rule as the page (frontend/src/othex/sound/policy.ts).
    """
    if not text:
        return False
    lowered = text.lower()
    for v in name_variants(name):
        if re.search(r"@\[" + re.escape(v) + r"\](?![^\W_]|\])", lowered):
            return True
    return False


def same_name(a: str | None, b: str | None) -> bool:
    return bool(a and b and a.strip().lower() == b.strip().lower())


# ------------------------------------------------------------------ classify


Kind = Literal["dm", "mention", "channel", "room"]


def state_key(data: dict) -> str:
    prefix = "contact" if data.get("type") == "PRIV" else "channel"
    return f"{prefix}-{data.get('conversation_key', '')}"


def classify(data: dict, my_name: str | None, *, is_room: bool = False) -> Kind | None:
    """What kind of alert a message event is, or None for no alert at all."""
    if data.get("outgoing"):
        return None
    if data.get("type") == "CHAN":
        # another of our radios heard our own channel send: not a new message
        if same_name(data.get("sender_name"), my_name):
            return None
        return "mention" if mentions_me(data.get("text"), my_name) else "channel"
    if data.get("type") == "PRIV":
        if is_room:
            return "mention" if mentions_me(data.get("text"), my_name) else "room"
        return "dm"
    return None


async def kind_of(data: dict) -> Kind | None:
    is_room = False
    if data.get("type") == "PRIV" and data.get("conversation_key"):
        try:
            from app.models import CONTACT_TYPE_ROOM
            from app.repository.contacts import ContactRepository

            contact = await ContactRepository.get_by_key(str(data["conversation_key"]))
            is_room = contact is not None and contact.type == CONTACT_TYPE_ROOM
        except Exception:  # noqa: BLE001
            logger.debug("Othex push: contact lookup failed", exc_info=True)
    return classify(data, radio_name(), is_room=is_room)


def device_wants(kind: Kind | None, key: str, prefs: dict | None) -> bool:
    if kind is None:
        return False
    prefs = prefs or {}
    if key in set(prefs.get("muted") or ()):
        return False
    if (prefs.get("mode") or UNSAVED_MODE) == "important":
        return kind in ("dm", "mention")
    return True


async def is_blocked(data: dict) -> bool:
    """The operator blocked the sender (same lists as the chat view)."""
    try:
        from app.repository.settings import AppSettingsRepository

        settings = await AppSettingsRepository.get()
    except Exception:  # noqa: BLE001
        logger.debug("Othex push: could not read the block lists", exc_info=True)
        return True  # unsure: no alert rather than a blocked sender's text on a lock screen
    keys = {k.lower() for k in settings.blocked_keys or ()}
    names = set(settings.blocked_names or ())
    if keys:
        sender_key = str(data.get("sender_key") or "").lower()
        if sender_key and sender_key in keys:
            return True
        if data.get("type") == "PRIV" and str(data.get("conversation_key", "")).lower() in keys:
            return True
    return bool(names and data.get("sender_name") and data["sender_name"] in names)


# ------------------------------------------------------------------ device rules


def _parse_muted(raw: Any) -> list[str]:
    try:
        items = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    if not isinstance(items, list):
        return []
    return [k for k in items if isinstance(k, str) and _STATE_KEY.match(k)][:MAX_MUTED]


async def load_device_prefs() -> dict[str, dict] | None:
    """Each device's saved rules by endpoint; None when they cannot be read."""
    try:
        await ensure_schema()
        async with db.readonly() as conn:
            async with conn.execute("SELECT endpoint, mode, muted FROM othex_push_device") as cur:
                rows = await cur.fetchall()
    except Exception:  # noqa: BLE001
        logger.debug("Othex push: could not read device rules", exc_info=True)
        return None
    out: dict[str, dict] = {}
    for row in rows:
        mode = row["mode"] if row["mode"] in MODES else UNSAVED_MODE
        out[row["endpoint"]] = {"mode": mode, "muted": _parse_muted(row["muted"])}
    return out


async def select_targets(
    data: dict, subs: list[dict], *, core_wanted: bool, kind: Kind | None
) -> list[dict]:
    """The subscriptions that should get this message.

    Blocked senders and echoes of our own channel sends never alert. A device's
    muted conversations stay quiet even when the core app's push list has them.
    """
    if kind is None and data.get("type") == "CHAN":
        return []  # our own channel message, heard back
    if await is_blocked(data):
        return []
    if data.get("othex_backfill") and kind not in ("dm", "mention"):
        return []  # kept on the radio while nothing was connected: personal messages only
    prefs = await load_device_prefs()
    if prefs is None:
        return list(subs) if core_wanted else []  # never widen alerts on a read error
    key = state_key(data)
    out = []
    for sub in subs:
        device = prefs.get(sub.get("endpoint", ""))
        if device is not None and key in set(device["muted"]):
            continue
        if core_wanted or device_wants(kind, key, device):
            out.append(sub)
    return out


# ------------------------------------------------------------------ payload


def channel_ref(key: str) -> str:
    """A short stand-in for a channel key: "ref-" + 8 hex of SHA-256 over the key.

    Notifications are kept by the system, and a channel key is the channel's
    secret, so tags and links carry the ref. The app maps it back on click
    (frontend/src/othex/channelRef.ts makes the same ref).
    """
    return "ref-" + hashlib.sha256(key.upper().encode()).hexdigest()[:8]


def _hide_channel_key(payload: dict, data: dict) -> None:
    key = str(data.get("conversation_key") or "")
    if data.get("type") == "PRIV" or not key:
        return
    ref = channel_ref(key)
    for field in ("tag", "url_hash"):
        value = payload.get(field)
        if isinstance(value, str):
            payload[field] = re.sub(re.escape(key), ref, value, flags=re.IGNORECASE)


def build_payload(data: dict, core_payload: str, kind: Kind | None) -> str:
    """The core app's payload plus the alert kind (the service worker picks sound and tag by it)."""
    try:
        payload = json.loads(core_payload)
    except ValueError:
        payload = {}
    payload["kind"] = kind or "channel"
    _hide_channel_key(payload, data)
    if kind == "mention":
        sender = data.get("sender_name") or "Someone"
        where = data.get("channel_name") or "a channel"
        payload["title"] = f"{sender} mentioned you in {where}"
    return json.dumps(payload)


def topic_for(conversation_key: str, secret: str) -> str:
    """A Web Push Topic for one conversation that does not reveal its key.

    Push services see the Topic unencrypted, and a channel key is the channel's
    secret, so the Topic is an HMAC keyed with the server's VAPID private key
    (22 base64url characters; the limit is 32).
    """
    digest = hmac.new(
        secret.encode(), b"othex-topic:" + conversation_key.lower().encode(), hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(digest[:16]).decode().rstrip("=")


def send_options(data: dict, kind: Kind | None, secret: str | None = None) -> dict:
    """TTL and headers for one message push."""
    if kind in ("dm", "mention"):
        return {"ttl": DM_TTL, "headers": {"Urgency": "high"}}
    headers: dict[str, str] = {"Urgency": "high"}
    key = str(data.get("conversation_key") or "")
    if key and secret:
        headers["Topic"] = topic_for(key, secret)
    return {"ttl": CHANNEL_TTL, "headers": headers}


# ------------------------------------------------------------------ watch alerts


async def node_alert_endpoints() -> set[str]:
    """Endpoints of the devices that turned watch alerts on (none on a read error)."""
    try:
        await ensure_schema()
        async with db.readonly() as conn:
            async with conn.execute(
                "SELECT endpoint FROM othex_push_device WHERE nodes = 1"
            ) as cur:
                return {r["endpoint"] for r in await cur.fetchall()}
    except Exception:  # noqa: BLE001
        logger.debug("Othex push: could not read watch alert devices", exc_info=True)
        return set()


def _span(seconds: int | float | None) -> str:
    s = int(seconds or 0)
    if s >= 2 * 86400:
        return f"{s // 86400} days"
    if s >= 2 * 3600:
        return f"{s // 3600} h"
    return f"{max(1, s // 60)} min"


def node_payload(event: dict) -> str:
    """The push for one watch change: ``event`` is what meshwatch broadcasts."""
    key = str(event.get("public_key") or "").lower()
    name = event.get("name") or f"Node {key[:8]}"
    if event.get("state") == "quiet":
        title = f"{name} went quiet"
        body = f"Not heard for {_span(event.get('silent_for_s'))}"
        if event.get("usual_gap_s"):
            body += f" (usually every {_span(event['usual_gap_s'])})"
        body += "."
    else:
        title = f"{name} is back"
        body = f"Heard again; it had gone quiet {_span(event.get('quiet_for_s'))} ago."
    return json.dumps(
        {
            "title": title,
            "body": body,
            "tag": f"othex-node-{key[:8]}",
            "url_hash": f"#othex/node/{key}",
            "kind": "node",
        }
    )


async def send_node_alert(event: dict) -> int:
    """Push one watch change to the devices that want it. Returns pushes accepted."""
    from app.push.manager import get_vapid_private_key, push_manager
    from app.repository.push_subscriptions import PushSubscriptionRepository

    wanted = await node_alert_endpoints()
    if not wanted:
        return 0
    try:
        subs = [s for s in await PushSubscriptionRepository.get_all() if s["endpoint"] in wanted]
    except Exception:  # noqa: BLE001
        logger.debug("Othex push: could not load subscriptions", exc_info=True)
        return 0
    vapid_key = get_vapid_private_key()
    if not subs or not vapid_key:
        return 0
    payload = node_payload(event)
    options = {"ttl": NODE_TTL, "headers": {"Urgency": "normal"}}
    results = await asyncio.gather(
        *(push_manager._send_one(sub, payload, vapid_key, options) for sub in subs),
        return_exceptions=True,
    )
    ok = [r.sub_id for r in results if not isinstance(r, BaseException) and r.success]
    gone = [r.sub_id for r in results if not isinstance(r, BaseException) and r.expired]
    failed = [
        r.sub_id
        for r in results
        if not isinstance(r, BaseException) and not r.success and not r.expired
    ]
    try:
        await PushSubscriptionRepository.batch_record_outcomes(ok, failed, gone)
    except Exception:  # noqa: BLE001
        logger.debug("Othex push: could not record watch alert outcomes", exc_info=True)
    return len(ok)


# ------------------------------------------------------------------ API


router = APIRouter(prefix="/alerts", tags=["othex"])


class DeviceRules(BaseModel):
    endpoint: str = Field(min_length=1, max_length=MAX_ENDPOINT)
    mode: Literal["all", "important"] = DEFAULT_MODE
    muted: list[str] = Field(default_factory=list, max_length=MAX_MUTED)
    # 1.2.0 watch alerts; left out = keep what the device has (off for a new one)
    nodes: StrictBool | None = None

    @field_validator("muted")
    @classmethod
    def _known_conversations(cls, value: list[str]) -> list[str]:
        bad = [k for k in value if not _STATE_KEY.match(k)]
        if bad:
            raise ValueError(f"not a conversation: {bad[0][:80]}")
        return value


class DeviceRef(BaseModel):
    endpoint: str = Field(min_length=1, max_length=MAX_ENDPOINT)


async def _subscription(endpoint: str) -> dict | None:
    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT id, endpoint, p256dh, auth FROM push_subscriptions WHERE endpoint = ?",
            (endpoint,),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row is not None else None


@router.put("/device")
async def put_device_rules(body: DeviceRules) -> dict:
    """Save this device's alert rules. The device must already be subscribed."""
    if await _subscription(body.endpoint) is None:
        raise HTTPException(status_code=404, detail="This device is not set up for alerts.")
    muted = _parse_muted(body.muted)
    await ensure_schema()
    nodes = None if body.nodes is None else int(body.nodes)
    async with db.tx() as conn:
        await conn.execute(
            "INSERT INTO othex_push_device (endpoint, mode, muted, updated_at, nodes) "
            "VALUES (?, ?, ?, ?, COALESCE(?, 0)) "
            "ON CONFLICT(endpoint) DO UPDATE SET mode = excluded.mode, muted = excluded.muted, "
            "updated_at = excluded.updated_at, nodes = COALESCE(?, othex_push_device.nodes)",
            (body.endpoint, body.mode, json.dumps(muted), int(time.time()), nodes, nodes),
        )
        async with conn.execute(
            "SELECT nodes FROM othex_push_device WHERE endpoint = ?", (body.endpoint,)
        ) as cur:
            row = await cur.fetchone()
        # rules of devices that were removed since
        await conn.execute(
            "DELETE FROM othex_push_device WHERE endpoint NOT IN (SELECT endpoint FROM push_subscriptions)"
        )
    return {"mode": body.mode, "muted": len(muted), "nodes": bool(row and row["nodes"])}


@router.post("/test")
async def test_device_alert(body: DeviceRef) -> dict:
    """Send one test alert to this device (shown even while the app is open)."""
    from pywebpush import WebPushException

    from app.push.send import send_push
    from app.push.vapid import get_vapid_claims, get_vapid_private_key

    sub = await _subscription(body.endpoint)
    if sub is None:
        raise HTTPException(status_code=404, detail="This device is not set up for alerts.")
    vapid_key = get_vapid_private_key()
    if not vapid_key:
        raise HTTPException(status_code=423, detail="Alerts are still starting. Try again.")
    payload = json.dumps(
        {
            "title": "Othex Mesh",
            "body": "Alerts work on this device.",
            "tag": "othex-test",
            "url_hash": "",
            "kind": "test",
        }
    )
    try:
        async with asyncio.timeout(15):
            await send_push(
                subscription_info={
                    "endpoint": sub["endpoint"],
                    "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]},
                },
                payload=payload,
                vapid_private_key=vapid_key,
                vapid_claims=get_vapid_claims(),
                ttl=120,
                headers={"Urgency": "high"},
            )
    except TimeoutError:
        raise HTTPException(status_code=504, detail="The push service did not answer.") from None
    except WebPushException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", 0)
        logger.info("Othex test alert refused by the push service (HTTP %s)", status)
        raise HTTPException(
            status_code=502,
            detail="The push service refused the alert. Turn alerts off and on again on this device.",
        ) from None
    except Exception as exc:  # noqa: BLE001
        # the class only: network errors can hold the endpoint URL, a device credential
        logger.warning("Othex test alert failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=502, detail="The alert could not be sent.") from None
    return {"status": "sent"}
