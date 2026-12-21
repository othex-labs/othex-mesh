"""Othex API for multi-radio profiles (mounted under /api/othex).

Radio list and profile edits are server configuration, not transmits, so they
stay available in read-only mode. The send routes under /api/othex/radios/send/
transmit and are on the read-only block list in app/othex/hooks.py.
"""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from app.othex import radio_store as store
from app.othex.radios import manager, record_heard, same_endpoint

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/othex", tags=["othex"])

SEPARATE_KEYS_NOTE = (
    "Each radio keeps its own keys. Contacts see every radio as a separate node "
    "unless you give the radios the same identity yourself; Othex never changes keys."
)


class ProfileUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=32)

    @field_validator("name")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Name cannot be empty")
        return v


class RadioCreate(BaseModel):
    label: str = Field(min_length=1, max_length=40)
    transport: str = Field(default="tcp", pattern="^(tcp|serial|ble)$")
    address: str = Field(min_length=1, max_length=200)
    port: int | None = Field(default=None, ge=1, le=65535)
    enabled: bool = True


class RadioUpdate(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=40)
    transport: str | None = Field(default=None, pattern="^(tcp|serial|ble)$")
    address: str | None = Field(default=None, min_length=1, max_length=200)
    port: int | None = Field(default=None, ge=1, le=65535)
    enabled: bool | None = None


class RadioSendDirect(BaseModel):
    destination: str = Field(min_length=1)
    text: str = Field(min_length=1)
    radio_id: int | None = None


class RadioSendChannel(BaseModel):
    channel_key: str = Field(min_length=32, max_length=32)
    text: str = Field(min_length=1)
    radio_id: int | None = None
    flood_scope_override: str | None = None


async def _validate_source(
    transport: str, address: str, port: int | None, skip_id: int | None = None
) -> None:
    if transport == "ble":
        raise HTTPException(
            status_code=422,
            detail="Bluetooth radios join through a radio link: add the link's TCP address instead.",
        )
    if transport == "tcp" and port is None:
        raise HTTPException(status_code=422, detail="A TCP radio needs a port")
    # a radio link serves one client at a time: a second connection would kick the first
    for row in await store.list_radios():
        if row["id"] == skip_id or not row.get("address"):
            continue
        if same_endpoint(row, {"transport": transport, "address": address, "port": port}):
            raise HTTPException(
                status_code=409, detail=f"That radio is already in the list as {row['label']}"
            )


@router.get("/radios")
async def list_radios() -> dict:
    from app.othex import readonly

    radios = await manager.list_status()  # first: it may name the profile from the main radio
    return {
        "profile": await store.get_profile(),
        "radios": radios,
        "read_only": readonly.enabled(),
        "note": SEPARATE_KEYS_NOTE,
    }


@router.post("/radios")
async def add_radio(body: RadioCreate) -> dict:
    port = body.port if body.transport == "tcp" else None
    await _validate_source(body.transport, body.address, port)
    return await manager.add(
        body.label.strip(), body.transport, body.address.strip(), port, body.enabled
    )


@router.patch("/radios/{radio_id}")
async def update_radio(radio_id: int, body: RadioUpdate) -> dict:
    row = await store.get_radio(radio_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such radio in this profile")
    fields = body.model_dump(exclude_unset=True)
    if row["is_primary"] and set(fields) - {"label"}:
        raise HTTPException(
            status_code=409,
            detail="The main radio's connection is set in the server settings; only its label can change here.",
        )
    # also when switching a radio on: it may share a connection that is in use now
    if any(k in fields for k in ("transport", "address", "port")) or (
        fields.get("enabled") is True and not row["is_primary"]
    ):
        transport = fields.get("transport", row["transport"])
        address = fields.get("address", row["address"]) or ""
        port = fields.get("port", row["port"]) if transport == "tcp" else None
        if any(k in fields for k in ("transport", "address", "port")):
            fields["port"] = port
        await _validate_source(transport, address, port, skip_id=radio_id)
    if "label" in fields and fields["label"] is not None:
        fields["label"] = fields["label"].strip()
    return await manager.update(radio_id, **fields)


@router.delete("/radios/{radio_id}")
async def remove_radio(radio_id: int) -> dict:
    row = await store.get_radio(radio_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such radio in this profile")
    if row["is_primary"]:
        raise HTTPException(
            status_code=409,
            detail="The main radio is set in the server settings and cannot be removed here.",
        )
    await manager.remove(radio_id)
    return {"removed": radio_id}


@router.get("/profile")
async def get_profile() -> dict:
    return await store.get_profile()


@router.patch("/profile")
async def update_profile(body: ProfileUpdate) -> dict:
    return await store.set_profile_name(body.name)


@router.get("/messages/{message_id}/heard")
async def message_heard(message_id: int) -> list[dict]:
    return (await store.heard_for_messages([message_id]))[message_id]


@router.get("/radios/heard")
async def heard_batch(ids: str = Query(default="", max_length=4000)) -> dict:
    """Heard-by rows for many messages at once (the chat view asks per screen)."""
    try:
        wanted = sorted({int(x) for x in ids.split(",") if x.strip()})[:200]
    except ValueError:
        raise HTTPException(status_code=400, detail="ids must be numbers") from None
    data = await store.heard_for_messages(wanted)
    return {str(k): v for k, v in data.items()}


@router.get("/radios/pick")
async def pick_radio(contact: str | None = None, channel: str | None = None) -> dict:
    """Which radio 'Best radio (auto)' would use right now.

    With ``channel`` (a channel key) the radios holding that channel in a slot
    rank first, and the answer says where it sits:
    ``{radio_id, label, in_slot, slot, holders: [{radio_id, label, slot}]}``.
    """
    try:
        if contact:
            radio_id = await manager.pick_for_dm(contact)
        else:
            radio_id = manager.pick_for_channel(channel_key=channel)
    except HTTPException as exc:
        return {"radio_id": None, "detail": exc.detail}
    out: dict = {"radio_id": radio_id}
    if channel and not contact:
        labels = {r["id"]: r.get("label") for r in await store.list_radios()}
        holders = []
        for rid in manager.rank_for_channel(channel):
            slot = manager.channel_slot_of(rid, channel)
            if slot is not None:
                holders.append({"radio_id": rid, "label": labels.get(rid), "slot": slot})
        slot = manager.channel_slot_of(radio_id, channel)
        out.update(
            label=labels.get(radio_id),
            in_slot=slot is not None,
            slot=slot,
            holders=holders,
        )
        if slot is None:
            out["detail"] = "No online radio holds this channel in a slot"
    return out


async def _record_sent(message_id: int, radio_id: int) -> None:
    """Note which radio (and which radio identity) sent a message.

    The message is already on air and stored; a failure here must not turn the
    send into an error the user would retry (and transmit twice).
    """
    try:
        await record_heard(
            message_id,
            radio_id,
            "sent",
            heard_at=int(time.time()),
            radio_pubkey=manager.connected_pubkey(radio_id),
        )
    except Exception:
        logger.exception("Othex: message %s sent, but its radio could not be noted", message_id)


@router.post("/radios/send/direct")
async def send_direct(body: RadioSendDirect):
    from app.event_handlers import track_pending_ack
    from app.repository import (
        AmbiguousPublicKeyPrefixError,
        ContactRepository,
        MessageRepository,
    )
    from app.services.message_send import send_direct_message_to_contact
    from app.websocket import broadcast_event

    try:
        contact = await ContactRepository.get_by_key_or_prefix(body.destination)
    except AmbiguousPublicKeyPrefixError:
        raise HTTPException(status_code=409, detail="Use the contact's full public key") from None
    if contact is None:
        raise HTTPException(status_code=404, detail="Contact not found")
    if len(contact.public_key) < 64:
        raise HTTPException(status_code=409, detail="The contact's full key is not known yet")
    radio_id = await manager.pick_for_dm(contact.public_key, body.radio_id)
    runtime = manager.runtime_for(radio_id)
    runtime.require_connected()
    message = await send_direct_message_to_contact(
        contact=await manager.contact_for_radio(contact, radio_id),
        text=body.text,
        radio_manager=runtime,
        broadcast_fn=broadcast_event,
        track_pending_ack_fn=track_pending_ack,
        now_fn=time.time,
        message_repository=MessageRepository,
        contact_repository=ContactRepository,
    )
    await _record_sent(message.id, radio_id)
    return message


@router.post("/radios/send/channel")
async def send_channel(body: RadioSendChannel):
    from app.repository import ChannelRepository, MessageRepository
    from app.services.message_send import SCOPE_UNSET, send_channel_message_to_channel
    from app.websocket import broadcast_error, broadcast_event

    channel = await ChannelRepository.get_by_key(body.channel_key)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")
    try:
        key_bytes = bytes.fromhex(body.channel_key)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid channel key") from None
    radio_id = manager.pick_for_channel(body.radio_id, body.channel_key)
    runtime = manager.runtime_for(radio_id)
    runtime.require_connected()
    message = await send_channel_message_to_channel(
        channel=channel,
        channel_key_upper=body.channel_key.upper(),
        key_bytes=key_bytes,
        text=body.text,
        radio_manager=runtime,
        broadcast_fn=broadcast_event,
        error_broadcast_fn=broadcast_error,
        now_fn=time.time,
        temp_radio_slot=0,
        flood_scope_override=(
            SCOPE_UNSET if body.flood_scope_override is None else body.flood_scope_override
        ),
        message_repository=MessageRepository,
    )
    await _record_sent(message.id, radio_id)
    return message


RESEND_WINDOW_SECONDS = 30
IDENTITY_CHANGED = (
    "The radio connected now has a different identity than the one that sent this "
    "message, so it is not resent. Send it again as a new message instead."
)


@router.post("/radios/send/resend/{message_id}")
async def resend_channel(message_id: int, new_timestamp: bool = Query(default=False)):
    """Resend a channel message from the radio that sent it (the core app's checks and service)."""
    from app.repository import ChannelRepository, MessageRepository
    from app.services.message_send import resend_channel_message_record
    from app.websocket import broadcast_error, broadcast_event

    msg = await MessageRepository.get_by_id(message_id)
    if not msg:
        raise HTTPException(status_code=404, detail="Message not found")
    if not msg.outgoing:
        raise HTTPException(status_code=400, detail="Can only resend outgoing messages")
    if msg.type != "CHAN":
        raise HTTPException(status_code=400, detail="Can only resend channel messages")
    if msg.sender_timestamp is None:
        raise HTTPException(status_code=400, detail="Message has no timestamp")
    if not new_timestamp and int(time.time()) - msg.sender_timestamp > RESEND_WINDOW_SECONDS:
        raise HTTPException(status_code=400, detail="Resend window has expired (30 seconds)")
    channel = await ChannelRepository.get_by_key(msg.conversation_key)
    if not channel:
        raise HTTPException(status_code=404, detail=f"Channel {msg.conversation_key} not found")
    sent_by = await store.sent_record(message_id)
    radio_id = sent_by["radio_id"] if sent_by is not None else manager.primary_id
    if radio_id is None or (radio_id != manager.primary_id and radio_id not in manager.links):
        raise HTTPException(
            status_code=409, detail="The radio that sent this message is no longer in the profile"
        )
    radio_id = manager.pick_for_channel(radio_id)  # 423 when that radio is offline
    runtime = manager.runtime_for(radio_id)
    runtime.require_connected()
    sent_key = sent_by["radio_pubkey"] if sent_by is not None else None
    if sent_key is not None and manager.connected_pubkey(radio_id) != sent_key.lower():
        # the same radio entry now reaches a radio with another identity (replaced
        # radio, new endpoint or switched port): a resend would come from someone else
        raise HTTPException(status_code=409, detail=IDENTITY_CHANGED)
    result = await resend_channel_message_record(
        message=msg,
        channel=channel,
        new_timestamp=new_timestamp,
        radio_manager=runtime,
        broadcast_fn=broadcast_event,
        error_broadcast_fn=broadcast_error,
        now_fn=time.time,
        temp_radio_slot=0,
        message_repository=MessageRepository,
    )
    if result.message_id != message_id:
        await _record_sent(result.message_id, radio_id)
    return result


def install(app: FastAPI) -> None:
    """Mount the routes and run the radio manager inside the app's lifespan."""
    app.include_router(router, prefix="/api")
    from app.othex.radios import install_serial_no_reset

    try:
        install_serial_no_reset()
    except Exception:
        # extra serial radios then refuse to open in read-only and protected modes
        # (see SecondaryLink._build); the main radio's port is opened by the core app
        logger.exception("Othex radios: could not install the read-only serial opener")
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan_with_radios(a):
        async with inner(a) as state:
            try:
                await manager.start()
            except Exception:
                logger.exception("Othex radios: could not start the extra radio manager")
            try:
                yield state
            finally:
                await manager.stop()

    app.router.lifespan_context = lifespan_with_radios  # pyright: ignore[reportAttributeAccessIssue]
