"""Which contacts the radio holds, on a read-only or protected radio.

The core app's contact sync stores every contact it reads with on_radio=0,
because in its own mode on_radio means "loaded onto the radio by us". A
listen-mode radio keeps its own list, so here on_radio means "the radio holds
it", and the Radio page counts those ("Contacts on radio 312 of 350").

Database only: nothing here writes to the radio. The one radio command used is
the read GET_CONTACT_BY_KEY (30), allowed in both listen modes.

  * after a successful listen-mode contact read, exactly the keys the radio
    returned are on_radio=1 and every other contact 0;
  * NEW_ADVERT (a new contact the radio heard) is checked with a read: older
    firmware sends it for a contact it just added on its own (auto-add),
    newer firmware only for one it did not add;
  * ADVERT for a contact we do not count yet (newer firmware's push for a
    contact the radio just added) is checked the same way and stored;
  * CONTACT_DELETED (the radio replaced its oldest contact when full) clears it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from meshcore import EventType

from app.othex import readonly

if TYPE_CHECKING:
    from meshcore.events import Event

logger = logging.getLogger(__name__)

# A read's answer is kept this long per key, so a node that adverts often is
# not looked up on every advert.
CHECK_CACHE_SECS = 600
# How long a check may wait for the radio (it may be busy with a long read).
CHECK_TIMEOUT_SECS = 15.0
_CHUNK = 500
# The firmware's answer to GET_CONTACT_BY_KEY for a key it does not hold.
ERR_CODE_NOT_FOUND = 2

_checked: dict[str, tuple[float, bool]] = {}
_subs: list[Any] = []


def _remember(key: str, held: bool) -> None:
    _checked[key] = (time.monotonic(), held)
    if len(_checked) > 5000:
        cutoff = time.monotonic() - CHECK_CACHE_SECS
        for k in [k for k, (at, _) in _checked.items() if at < cutoff]:
            _checked.pop(k, None)


def _cached(key: str) -> bool | None:
    hit = _checked.get(key)
    if hit is None or time.monotonic() - hit[0] > CHECK_CACHE_SECS:
        return None
    return hit[1]


def forget() -> None:
    """Drop every remembered check (a new radio, or tests)."""
    _checked.clear()


async def mark_radio_contacts(keys: Iterable[str]) -> int:
    """on_radio=1 for exactly these keys and 0 for every other contact, in one
    transaction. Returns how many contacts are now counted."""
    from app.repository import contacts as contacts_repo

    held = sorted({str(k).lower() for k in keys if k})
    forget()
    for key in held:
        _remember(key, True)
    async with contacts_repo.db.tx() as conn:
        async with conn.execute("UPDATE contacts SET on_radio = 0 WHERE on_radio != 0"):
            pass
        for i in range(0, len(held), _CHUNK):
            part = held[i : i + _CHUNK]
            marks = ",".join("?" * len(part))
            async with conn.execute(
                f"UPDATE contacts SET on_radio = 1 WHERE public_key IN ({marks})", part
            ):
                pass
        async with conn.execute("SELECT COUNT(*) FROM contacts WHERE on_radio = 1") as cur:
            row = await cur.fetchone()
    return int(row[0]) if row else 0


async def set_on_radio(key: str, held: bool) -> bool:
    """Set one contact's flag. True when a stored contact changed."""
    from app.repository import contacts as contacts_repo

    key = key.lower()
    _remember(key, held)
    async with contacts_repo.db.tx() as conn:
        async with conn.execute(
            "UPDATE contacts SET on_radio = ? WHERE public_key = ? AND IFNULL(on_radio, -1) != ?",
            (int(held), key, int(held)),
        ) as cur:
            return (cur.rowcount or 0) > 0


async def _read_contact(key: str) -> dict | None | bool:
    """The radio's own record of this key (dict), None when it does not hold
    it, False when it could not be asked."""
    from app.services.radio_runtime import radio_runtime

    async def ask() -> dict | None | bool:
        async with radio_runtime.radio_operation("othex_contact_check") as mc:
            res = await mc.commands.get_contact_by_key(bytes.fromhex(key))
        if res is None:
            return False
        if res.type == EventType.ERROR:
            # Only the radio's "not found" (2) means it does not hold the key;
            # a timeout or any other error means it could not be asked.
            payload = res.payload if isinstance(res.payload, dict) else {}
            return None if payload.get("error_code") == ERR_CODE_NOT_FOUND else False
        payload = res.payload if isinstance(res.payload, dict) else {}
        return payload if str(payload.get("public_key", "")).lower() == key else False

    try:
        return await asyncio.wait_for(ask(), CHECK_TIMEOUT_SECS)
    except Exception as exc:
        logger.debug("Othex: contact check for %s skipped: %s", key[:12], exc)
        return False


async def radio_holds(key: str) -> tuple[bool | None, dict | None]:
    """(held, the radio's record): held is None when the radio could not be asked."""
    key = key.lower()
    cached = _cached(key)
    if cached is not None:
        return cached, None
    found = await _read_contact(key)
    if found is False:
        return None, None
    _remember(key, found is not None)
    _track(key, found if isinstance(found, dict) else None)
    return found is not None, found if isinstance(found, dict) else None


def _track(key: str, record: dict | None) -> None:
    """Keep the library's contact list (what protected mode checks before an
    add) in step with what the radio holds."""
    from app.services.radio_runtime import radio_runtime

    contacts = getattr(getattr(radio_runtime, "meshcore", None), "_contacts", None)
    if not isinstance(contacts, dict):
        return
    if record is None:
        contacts.pop(key, None)
    else:
        contacts[key] = {**contacts.get(key, {}), **record}


async def new_contact_on_radio(key: str) -> bool | None:
    """For the base NEW_CONTACT handler: does the radio hold this new contact
    (it added it on its own)? None when the radio could not be asked."""
    held, _ = await radio_holds(key)
    return held


# ------------------------------------------------------------------ events


async def on_advertisement(event: Event) -> None:
    """A radio contact adverted. Newer firmware also sends this (not NEW_ADVERT)
    for a contact it has just added, so one we do not count yet is checked."""
    from app.repository import ContactRepository

    key = str((event.payload or {}).get("public_key", "")).lower()
    if len(key) != 64:
        return
    row = await ContactRepository.get_by_key(key)
    if row is not None and row.on_radio:
        return
    held, record = await radio_holds(key)
    if not held:
        return
    if record is None or row is not None:
        if await set_on_radio(key, True):
            await _broadcast(key)
        return
    # A contact the radio added that we have never stored: the base handler
    # stores it (the check above is remembered, so it counts it on the radio).
    from meshcore.events import Event as MeshEvent

    from app.event_handlers import on_new_contact

    await on_new_contact(MeshEvent(EventType.NEW_CONTACT, record))


async def on_contact_deleted(event: Event) -> None:
    """The radio replaced this contact (overwrite oldest when full)."""
    key = str((event.payload or {}).get("pubkey", "")).lower()
    if len(key) != 64:
        return
    _track(key, None)
    if await set_on_radio(key, False):
        await _broadcast(key)
    # Not remembered: if the radio adds it back, its next advert is checked.
    _checked.pop(key, None)


async def _broadcast(key: str) -> None:
    from app.repository import ContactRepository
    from app.websocket import broadcast_event

    row = await ContactRepository.get_by_key(key)
    if row is not None:
        broadcast_event("contact", row.model_dump())


def register(mc) -> None:
    """Subscribe on a listen-mode radio (again after a reconnect)."""
    unregister()
    if not readonly.listen_sync_enabled():
        return
    _subs.append(mc.subscribe(EventType.ADVERTISEMENT, on_advertisement))
    _subs.append(mc.subscribe(EventType.CONTACT_DELETED, on_contact_deleted))


def unregister() -> None:
    while _subs:
        sub = _subs.pop()
        try:
            sub.unsubscribe()
        except Exception:
            pass
