"""Othex bot API: /api/othex/bot/*.

None of these routes transmits. Replies only ever leave through the engine's
send worker, which re-checks the full authorization (switches, read-only mode,
MESHCORE_DISABLE_BOTS, command and conversation toggles, bans, allow-lists and
quiet hours) right before every transmission.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.othex.bot import policy, registry, store
from app.othex.bot.config import (
    KEY_FILE_ENV,
    BotSettings,
    ChannelRule,
    key_file_path,
    llm_base_url,
)
from app.othex.bot.engine import engine
from app.othex.bot.llm import key_file_status
from app.othex.bot.policy import Context
from app.othex.bot.split import MAX_PARTS, MAX_PAYLOAD_BYTES, prefix_bytes

router = APIRouter(prefix="/othex/bot", tags=["othex"])

QR_NOTE = "Scan the code with a MeshCore app, or paste the link."
_MISSING = object()


def revision(s: BotSettings) -> str:
    """A short fingerprint of the saved settings; any change gives a new one."""
    return hashlib.sha256(s.model_dump_json().encode()).hexdigest()[:16]


def _server_tz() -> str:
    try:
        return time.tzname[0] or ""
    except Exception:  # noqa: BLE001
        return ""


def channel_link(name: str, key_hex: str) -> str:
    """Official MeshCore channel share link (as the MeshCore apps use)."""
    return f"meshcore://channel/add?name={quote(name, safe='-_.')}&secret={key_hex.lower()}"


async def _status(s: BotSettings) -> dict[str, Any]:
    env = engine.bots_disabled()
    key_path = key_file_path()
    pc = s.private_channel
    wall = engine.wall()
    paused = policy.paused_reason(s, wall)
    nxt = policy.next_quiet_change(s, wall)
    return {
        "read_only": engine.read_only(),
        "bots_disabled": env,
        "radio_name": engine.radio_name(),
        "llm_url": llm_base_url(),
        # Only whether a key is configured; the path is operator config (env only).
        "key_file": {
            "status": await key_file_status(key_path),
            "source": "env" if key_path else "none",
            "env_name": KEY_FILE_ENV,
        },
        "limits": {"max_bytes": MAX_PAYLOAD_BYTES, "max_parts": MAX_PARTS},
        "private_channel": {
            "name": pc.name,
            "key_hex": pc.key_hex,
            "link": channel_link(pc.name, pc.key_hex) if pc.key_hex else "",
            "qr": None,
            "qr_note": QR_NOTE,
        },
        "will_reply": bool(s.enabled and not env and not engine.read_only() and not paused),
        "revision": revision(s),
        "protect_radio": _protect_on(),
        "own_radios": len(await engine.own_radios()),
        "channels_off_radio": [
            key
            for key, rule in s.channels.items()
            if rule.enabled and engine.protected_block(_chan_ctx(key))
        ],
        "paused": {
            "active": bool(paused),
            "until": s.paused_until if paused else 0,
            "reason": paused,
        },
        "quiet": {
            "active": policy.in_quiet_hours(s, policy.local_now(s, wall)),
            "next_change_at": int(nxt[0]) if nxt else None,
            "next_quiet": nxt[1] if nxt else None,
        },
        "server_timezone": _server_tz(),
        "now": int(wall),
        "commands": registry.describe(),
    }


def _protect_on() -> bool:
    try:
        from app.othex import readonly

        return bool(readonly.protect_enabled())
    except Exception:  # noqa: BLE001
        return False


def _chan_ctx(key: str) -> Context:
    return Context(
        text="",
        is_dm=False,
        sender_name=None,
        sender_key=None,
        channel_key=key.upper(),
        channel_name=None,
    )


@router.get("/settings")
async def get_settings() -> dict:
    s = await engine.get_settings()
    return {"settings": s.model_dump(), "status": await _status(s)}


class _Conflict(Exception):
    def __init__(self, conflicts: list[dict], current: BotSettings) -> None:
        super().__init__("conflict")
        self.conflicts = conflicts
        self.current = current


@router.patch("/settings")
async def patch_settings(body: dict[str, Any]) -> dict:
    """Save some settings.

    With ``_base`` (the values the page's edits were made on, per field) a
    save is merged three ways: a field the page did not change keeps the
    current value, changes on both sides to different fields are kept, and the
    same field changed differently on both sides is a conflict (409 with both
    values) and nothing is saved. ``_base_revision`` is the revision the page
    last saw; the merge runs even when it is current, because a page keeps the
    older base of a field it has not saved yet. Without ``_base`` the patch is
    applied as is (older clients).
    """
    # Read, merge and save under the engine's settings lock (one step), so a
    # concurrent save cannot undo a switch-off.
    try:
        new = await engine.update_settings(lambda s: _apply(s, body))
    except _Conflict as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "conflict": True,
                "message": "These settings were changed somewhere else since you opened them.",
                "revision": revision(exc.current),
                "settings": exc.current.model_dump(),
                "status": await _status(exc.current),
                "conflicts": exc.conflicts,
            },
        ) from None
    return {"settings": new.model_dump(), "status": await _status(new)}


def _apply(s: BotSettings, body: dict[str, Any]) -> BotSettings:
    body = dict(body)
    base_rev = body.pop("_base_revision", None)
    base = body.pop("_base", None)
    if not isinstance(base, dict):
        if base_rev is None or base_rev == revision(s):
            return _merge(s, body)
        base = {}
    merged_body, conflicts = three_way(s.model_dump(), base, body)
    if conflicts:
        raise _Conflict(conflicts, s)
    return _merge(s, merged_body)


def three_way(
    theirs_all: dict[str, Any], base_all: dict[str, Any], mine_all: dict[str, Any]
) -> tuple[dict[str, Any], list[dict]]:
    """Merge my changed keys onto the current settings, field by field.

    Dict settings (limits, quiet, llm, commands, onboarding, channels) are
    compared per field (per channel); lists and plain values as a whole. A
    field I did not change keeps the current value; a field only I changed
    takes mine; a field changed on both sides to different values conflicts.
    """
    out: dict[str, Any] = {}
    conflicts: list[dict] = []

    def one(path: str, b: Any, m: Any, t: Any) -> Any:
        if m == t:
            return m
        if b is _MISSING and t is _MISSING:
            return m  # added on my side only (a channel switched on first time)
        if b is not _MISSING and m == b:
            return t  # I did not change it: keep theirs
        if b is not _MISSING and t == b:
            return m  # only I changed it
        conflicts.append(
            {
                "path": path,
                "base": None if b is _MISSING else b,
                "mine": None if m is _MISSING else m,
                "theirs": None if t is _MISSING else t,
            }
        )
        return m

    for key, mine in mine_all.items():
        theirs = theirs_all.get(key, _MISSING)
        if theirs is _MISSING:
            out[key] = mine  # not a setting: _merge refuses it with a 400
            continue
        b = base_all.get(key, _MISSING)
        if isinstance(mine, dict) and isinstance(theirs, dict):
            bd = b if isinstance(b, dict) else {}
            result: dict[str, Any] = {}
            whole = key == "channels"
            subkeys = list(dict.fromkeys([*theirs, *mine, *(bd if whole else ())]))
            for sub in subkeys:
                bv = bd.get(sub, _MISSING) if isinstance(b, dict) else _MISSING
                mv = mine.get(sub, theirs.get(sub, _MISSING) if not whole else _MISSING)
                tv = theirs.get(sub, _MISSING)
                if whole and sub not in mine and sub not in bd:
                    mv = tv  # added on the other side only
                v = one(f"{key}.{sub}", bv, mv, tv)
                if v is not _MISSING:
                    result[sub] = v
            out[key] = result
        else:
            v = one(key, b, mine, theirs)
            if v is not _MISSING:
                out[key] = v
    return out, conflicts


def _merge(s: BotSettings, body: dict[str, Any]) -> BotSettings:
    merged = s.model_dump()
    for key, value in body.items():
        if key not in merged:
            raise HTTPException(status_code=400, detail=f"unknown setting: {key}")
        if key == "private_channel":
            raise HTTPException(
                status_code=400, detail="use the generate route for the private channel"
            )
        if key == "llm" and isinstance(value, dict) and "key_file" in value:
            if str(value.get("key_file") or "").strip():
                raise HTTPException(
                    status_code=400,
                    detail=f"the key file is set on the server with {KEY_FILE_ENV}",
                )
            value = {k: v for k, v in value.items() if k != "key_file"}
        if isinstance(merged[key], dict) and isinstance(value, dict) and key != "channels":
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    try:
        return BotSettings.model_validate(merged)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ()))
        raise HTTPException(status_code=400, detail=f"{where}: {first.get('msg')}") from None


# MeshCore keeps a channel name in 32 bytes with a closing zero: 31 bytes of
# UTF-8 (app/othex/chanradio.py refuses longer names on Put on radio).
CHANNEL_NAME_MAX_BYTES = 31


class GenerateChannel(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=31)

    @field_validator("name")
    @classmethod
    def _fits_a_radio_slot(cls, value: str | None) -> str | None:
        if value is not None and len(value.strip().encode("utf-8")) > CHANNEL_NAME_MAX_BYTES:
            raise ValueError(
                f"name is too long for a radio slot (at most {CHANNEL_NAME_MAX_BYTES} bytes)"
            )
        return value


@router.post("/private-channel/generate")
async def generate_private_channel(body: GenerateChannel | None = None) -> dict:
    """New random 16-byte key for the private bot channel.

    Stored in the database only (so incoming packets decrypt); nothing is
    sent to the radio. The old key stops working for the bot.
    """
    from app.repository import ChannelRepository

    async def change(s: BotSettings) -> BotSettings:
        name = (body.name if body and body.name else s.private_channel.name).strip()
        if not name or name.startswith("#"):
            raise HTTPException(
                status_code=400, detail="private channel name must not start with #"
            )
        key_hex = secrets.token_bytes(16).hex()
        old = s.private_channel.key_hex.upper()
        channels = dict(s.channels)
        if old:
            channels.pop(old, None)
        channels[key_hex.upper()] = ChannelRule(enabled=True)
        await ChannelRepository.upsert(key=key_hex.upper(), name=name, is_hashtag=False)
        return s.model_copy(
            update={
                "private_channel": s.private_channel.model_copy(
                    update={"name": name, "key_hex": key_hex}
                ),
                "channels": channels,
            }
        )

    # Generate, store and publish under the settings lock (one step).
    new = await engine.update_settings(change)
    return {"settings": new.model_dump(), "status": await _status(new)}


@router.get("/log")
async def get_log(
    after: int = Query(0, ge=0),
    before: int | None = Query(None, ge=0),
    limit: int = Query(200, ge=1, le=500),
    kind: str = Query("", max_length=80),
) -> dict:
    """Activity entries (saved in the database, capped and pruned)."""
    kinds = [k for k in (p.strip() for p in kind.split(",")) if k in store.LOG_KINDS]
    entries = await engine.log_query(after=after, before=before, limit=limit, kinds=kinds or None)
    return {"entries": entries, "now": int(engine.wall()), "kinds": list(store.LOG_KINDS)}


@router.get("/commands")
async def get_commands(days: int = Query(7, ge=1, le=90)) -> dict:
    """The command registry with today's per-command counts."""
    s = await engine.get_settings()
    today = engine.day(s)
    stats = await store.command_stats(today)
    empty = {"heard": 0, "answered": 0, "skipped": 0, "failed": 0}
    return {
        "day": today,
        "commands": [
            {**c, "on": registry.is_on(s.commands, c["name"]), "today": stats.get(c["name"], empty)}
            for c in registry.describe()
        ],
        "days": await store.command_days(days),
    }


@router.get("/totals")
async def get_totals(days: int = Query(7, ge=1, le=90)) -> dict:
    s = await engine.get_settings()
    rows = await store.daily_totals(days)
    today = engine.day(s)
    current = next((r for r in rows if r["day"] == today), None) or {
        "day": today,
        "triggers": 0,
        "replies": 0,
        "llm_calls": 0,
        "tokens_in": 0,
        "tokens_out": 0,
        "cost": 0.0,
    }
    outcomes = await store.command_days(days)
    today_out = next((r for r in outcomes if r["day"] == today), None)
    for key in ("answered", "skipped", "failed"):
        current[key] = int(today_out[key]) if today_out else 0
    return {
        "today": current,
        "days": rows,
        "outcomes": outcomes,
        "price_note": "Cost uses your price per 1M tokens (0 by default; OpenCode Go is a "
        "flat subscription, so per-token cost is only an estimate).",
    }


class TestRequest(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    sender: str = Field(default="Test User", max_length=40)
    sender_key: str | None = Field(default=None, max_length=64)
    # Channel key (32 hex) or channel name; empty or "dm" = direct message.
    channel: str = ""
    use_llm: bool = False
    hops: int | None = Field(default=None, ge=0, le=64)
    snr: float | None = None
    # Unsaved settings from the page (the draft simulation). Applied over the
    # saved settings for this one run; nothing is saved or transmitted.
    settings: dict[str, Any] | None = None


class TestModelRequest(BaseModel):
    model: str = Field(default="", max_length=120)


@router.post("/test-model")
async def test_model(body: TestModelRequest) -> dict:
    """One no-transmit LLM call with the given model: OK or the provider's error."""
    return await engine.test_model(body.model)


@router.post("/test")
async def test_console(body: TestRequest) -> dict:
    """What the bot WOULD reply. Never transmits anything."""
    from app.repository import ChannelRepository

    is_dm = body.channel.strip().lower() in ("", "dm")
    channel_key = None
    channel_name = None
    if not is_dm:
        raw = body.channel.strip()
        if len(raw) == 32 and all(c in "0123456789abcdefABCDEF" for c in raw):
            channel_key = raw.upper()
            found = await ChannelRepository.get_by_key(channel_key)
            channel_name = found.name if found else None
        else:
            for ch in await ChannelRepository.get_all():
                if ch.name.lower() == raw.lower():
                    channel_key, channel_name = ch.key.upper(), ch.name
                    break
            if channel_key is None:
                raise HTTPException(status_code=404, detail=f"no channel named {raw}")
    paths = None
    if body.hops is not None or body.snr is not None:
        hops = body.hops or 0
        paths = [
            {
                "path": "".join(f"{0xA1 + i:02x}" for i in range(hops)),
                "path_len": hops,
                "snr": body.snr,
            }
        ]
    sender_key = (body.sender_key or "").strip().lower() or None
    ctx = Context(
        text=body.text,
        is_dm=is_dm,
        sender_name=body.sender,
        sender_key=sender_key,
        channel_key=channel_key,
        channel_name=channel_name,
        paths=paths,
    )
    ctx.own_radio = await engine._own_radio(ctx)  # judged like a real message
    draft = None
    if body.settings is not None:
        patch = {
            k: v
            for k, v in body.settings.items()
            if k not in ("private_channel", "_base", "_base_revision")
        }
        if isinstance(patch.get("llm"), dict):
            patch["llm"] = {k: v for k, v in patch["llm"].items() if k != "key_file"}
        draft = _merge(await engine.get_settings(), patch)
    result = await engine.dry_run(ctx, use_llm=body.use_llm, settings=draft)
    result["where"] = "DM" if is_dm else store.channel_label(channel_name, channel_key)
    result["prefix_bytes"] = prefix_bytes(engine.radio_name(), is_channel=not is_dm)
    return result
