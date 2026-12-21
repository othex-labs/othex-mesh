"""Contacts on radio: a read-only or protected radio counts what the radio holds.

Database only: the one radio command is the read GET_CONTACT_BY_KEY (30).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from meshcore import EventType
from meshcore.events import Event

from app.config import settings
from app.models import ContactUpsert
from app.othex import radiocontacts, readonly
from app.repository import ContactRepository

A, B, C, D = ("aa" * 32, "bb" * 32, "cc" * 32, "dd" * 32)


def record(key: str, name: str = "", kind: int = 1) -> dict:
    return {
        "public_key": key,
        "type": kind,
        "flags": 0,
        "out_path_hash_mode": -1,
        "out_path_len": -1,
        "out_path": "",
        "adv_name": name or key[:4],
        "last_advert": 1766000000,
        "adv_lat": 0.0,
        "adv_lon": 0.0,
        "lastmod": 1766000000,
    }


@pytest.fixture(autouse=True)
def _fresh():
    radiocontacts.forget()
    radiocontacts.unregister()
    yield
    radiocontacts.forget()
    radiocontacts.unregister()


@pytest.fixture
def protected(monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    monkeypatch.setattr(settings, "othex_protect_radio", True, raising=False)


@pytest.fixture
def read_only(monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", True, raising=False)


class FakeRadio:
    """The radio holds ``held``; counts every command it is sent."""

    def __init__(self, held: dict[str, dict]):
        self.held = held
        self.reads: list[str] = []
        self.meshcore = MagicMock()
        self.meshcore._contacts = {k: dict(v) for k, v in held.items()}
        self.meshcore.commands.get_contact_by_key = AsyncMock(side_effect=self._by_key)

    async def _by_key(self, pubkey: bytes) -> Event:
        key = pubkey.hex()
        self.reads.append(key)
        if key in self.held:
            return Event(EventType.NEXT_CONTACT, dict(self.held[key]))
        return Event(EventType.ERROR, {"error_code": 2})

    @asynccontextmanager
    async def radio_operation(self, name, **kwargs):
        yield self.meshcore


@pytest.fixture
def radio(monkeypatch):
    fake = FakeRadio({})
    monkeypatch.setattr("app.services.radio_runtime.radio_runtime", fake)
    return fake


async def store(key: str, on_radio: bool) -> None:
    await ContactRepository.upsert(ContactUpsert.from_radio_dict(key, record(key), on_radio))


async def flags() -> dict[str, bool]:
    return {c.public_key: bool(c.on_radio) for c in await ContactRepository.get_all()}


async def on_radio_count() -> int | None:
    from app.othex.radioinfo import _contacts_on_radio

    return await _contacts_on_radio()


# ------------------------------------------------------------------ the sync
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["protected", "read_only"])
async def test_listen_sync_counts_exactly_what_the_radio_holds(test_db, request, mode):
    request.getfixturevalue(mode)
    await store(A, True)  # stale: the radio no longer holds it
    await store(C, False)
    mc = MagicMock()
    mc.commands.get_contacts = AsyncMock(
        return_value=Event(EventType.CONTACTS, {B: record(B), D.upper(): record(D)})
    )
    with (
        patch(
            "app.othex.readonly.read_channel_slots",
            new=AsyncMock(return_value={"channels": 0, "failed": []}),
        ),
        patch("app.radio_sync.ensure_default_channels", new=AsyncMock()),
    ):
        result = await readonly.read_only_sync(mc, MagicMock())
    assert result["contacts"] == 2
    assert await flags() == {A: False, B: True, C: False, D: True}
    assert await on_radio_count() == 2
    # nothing but the contact list was asked of the radio
    assert [c[0] for c in mc.commands.method_calls] == ["get_contacts"]


@pytest.mark.asyncio
async def test_a_failed_read_leaves_the_count_alone(test_db, protected):
    await store(A, True)
    await store(C, False)
    mc = MagicMock()
    mc.commands.get_contacts = AsyncMock(return_value=Event(EventType.ERROR, {}))
    with (
        patch(
            "app.othex.readonly.read_channel_slots",
            new=AsyncMock(return_value={"channels": 0, "failed": []}),
        ),
        patch("app.radio_sync.ensure_default_channels", new=AsyncMock()),
    ):
        await readonly.read_only_sync(mc, MagicMock())
    assert await flags() == {A: True, C: False}


@pytest.mark.asyncio
async def test_a_radio_holding_nothing_counts_nothing(test_db):
    await store(A, True)
    assert await radiocontacts.mark_radio_contacts({}) == 0
    assert await flags() == {A: False}


@pytest.mark.asyncio
async def test_a_full_radio_is_counted_in_full(test_db):
    keys = [f"{i:064x}" for i in range(1, 351)]
    for key in keys:
        await store(key, False)
    await store(A, False)
    assert await radiocontacts.mark_radio_contacts(keys) == 350
    assert await on_radio_count() == 350


# ------------------------------------------------------------------ new contacts
def new_contact(key: str, name: str = "Ada") -> Event:
    return Event(EventType.NEW_CONTACT, record(key, name))


@pytest.mark.asyncio
async def test_a_contact_the_radio_added_itself_counts(test_db, protected, radio):
    from app.event_handlers import on_new_contact

    radio.held[B] = record(B, "Bea")
    with patch("app.event_handlers.broadcast_event"):
        await on_new_contact(new_contact(B, "Bea"))
        await on_new_contact(new_contact(C, "Cy"))
    assert await flags() == {B: True, C: False}
    assert radio.reads == [B, C]


@pytest.mark.asyncio
async def test_a_contact_is_read_once_per_window(test_db, protected, radio):
    from app.event_handlers import on_new_contact

    with patch("app.event_handlers.broadcast_event"):
        for _ in range(3):
            await on_new_contact(new_contact(C, "Cy"))
    assert radio.reads == [C]
    assert await flags() == {C: False}


@pytest.mark.asyncio
async def test_a_radio_that_cannot_answer_is_not_counted(test_db, protected, radio, monkeypatch):
    from app.event_handlers import on_new_contact

    radio.meshcore.commands.get_contact_by_key = AsyncMock(side_effect=RuntimeError("gone"))
    with patch("app.event_handlers.broadcast_event"):
        await on_new_contact(new_contact(B))
    assert await flags() == {B: False}
    # an unanswered check is not remembered: the next push asks again
    radio.meshcore.commands.get_contact_by_key = AsyncMock(side_effect=radio._by_key)
    radio.held[B] = record(B)
    with patch("app.event_handlers.broadcast_event"):
        await on_new_contact(new_contact(B))
    assert await flags() == {B: True}


@pytest.mark.asyncio
async def test_an_unanswered_check_keeps_a_counted_contact(test_db, protected, radio):
    from app.event_handlers import on_new_contact

    await store(B, True)
    radio.meshcore.commands.get_contact_by_key = AsyncMock(
        return_value=Event(EventType.ERROR, {"reason": "timeout"})
    )
    with patch("app.event_handlers.broadcast_event"):
        await on_new_contact(new_contact(B))
    assert await flags() == {B: True}
    # the radio says it is gone (not found): no longer counted
    radio.meshcore.commands.get_contact_by_key = AsyncMock(side_effect=radio._by_key)
    with patch("app.event_handlers.broadcast_event"):
        await on_new_contact(new_contact(B))
    assert await flags() == {B: False}


@pytest.mark.asyncio
async def test_a_radio_error_other_than_not_found_is_not_absent(test_db, protected, radio):
    # A timeout comes back as an ERROR event too; only code 2 means "not held".
    radio.meshcore.commands.get_contact_by_key = AsyncMock(
        return_value=Event(EventType.ERROR, {"reason": "timeout"})
    )
    assert await radiocontacts.radio_holds(B) == (None, None)
    radio.meshcore.commands.get_contact_by_key = AsyncMock(side_effect=radio._by_key)
    radio.held[B] = record(B)
    held, _ = await radiocontacts.radio_holds(B)
    assert held is True  # the failed check was not remembered as absent


@pytest.mark.asyncio
async def test_the_base_mode_never_asks_the_radio(test_db, radio, monkeypatch):
    from app.event_handlers import on_new_contact

    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    monkeypatch.setattr(settings, "othex_protect_radio", False, raising=False)
    radio.held[B] = record(B)
    with patch("app.event_handlers.broadcast_event"):
        await on_new_contact(new_contact(B))
    assert radio.reads == []
    assert await flags() == {B: False}


# ------------------------------------------------------------------ adverts
def advert(key: str) -> Event:
    return Event(EventType.ADVERTISEMENT, {"public_key": key})


@pytest.mark.asyncio
async def test_an_advert_from_a_counted_contact_asks_nothing(test_db, protected, radio):
    await store(B, True)
    await radiocontacts.on_advertisement(advert(B))
    assert radio.reads == []


@pytest.mark.asyncio
async def test_an_advert_from_a_stored_contact_the_radio_holds_counts_it(test_db, protected, radio):
    await store(B, False)
    radio.held[B] = record(B)
    with patch("app.websocket.broadcast_event") as sent:
        await radiocontacts.on_advertisement(advert(B))
    assert await flags() == {B: True}
    assert sent.call_args[0][0] == "contact" and sent.call_args[0][1]["on_radio"] is True


@pytest.mark.asyncio
async def test_a_contact_the_radio_just_added_is_stored_and_counted(test_db, protected, radio):
    # Newer firmware: a contact the radio adds itself arrives as a plain advert.
    radio.held[D] = record(D, "Dee")
    with patch("app.event_handlers.broadcast_event"):
        await radiocontacts.on_advertisement(advert(D))
    row = await ContactRepository.get_by_key(D)
    assert row is not None and row.on_radio and row.name == "Dee"
    assert radio.reads == [D]  # the stored copy came from that one read
    assert D in radio.meshcore._contacts


@pytest.mark.asyncio
async def test_an_advert_the_radio_does_not_hold_stores_nothing(test_db, protected, radio):
    await radiocontacts.on_advertisement(advert(D))
    assert await ContactRepository.get_by_key(D) is None


# ------------------------------------------------------------------ overwrites
@pytest.mark.asyncio
async def test_an_overwritten_contact_is_no_longer_counted(test_db, protected, radio):
    await store(A, True)
    await store(B, True)
    radio.meshcore._contacts = {A: record(A), B: record(B)}
    with patch("app.websocket.broadcast_event") as sent:
        await radiocontacts.on_contact_deleted(Event(EventType.CONTACT_DELETED, {"pubkey": A}))
    assert await flags() == {A: False, B: True}
    assert A not in radio.meshcore._contacts  # protected adds now see it is gone
    assert sent.call_args[0][1]["public_key"] == A
    assert radio.reads == []


@pytest.mark.asyncio
async def test_a_contact_added_back_after_an_overwrite_counts_again(test_db, protected, radio):
    await store(A, True)
    with patch("app.websocket.broadcast_event"):
        await radiocontacts.on_contact_deleted(Event(EventType.CONTACT_DELETED, {"pubkey": A}))
        assert await flags() == {A: False}
        radio.held[A] = record(A)  # the radio took it back in within the cache window
        await radiocontacts.on_advertisement(advert(A))
    assert await flags() == {A: True}
    assert radio.reads == [A]


@pytest.mark.asyncio
async def test_bad_keys_are_ignored(test_db, protected, radio):
    await radiocontacts.on_contact_deleted(Event(EventType.CONTACT_DELETED, {"pubkey": "ab"}))
    await radiocontacts.on_advertisement(advert("zz"))
    assert radio.reads == [] and await flags() == {}


# ------------------------------------------------------------------ wiring
class SubMesh:
    def __init__(self):
        self.subs: list[tuple[EventType, MagicMock]] = []

    def subscribe(self, kind, callback):
        sub = MagicMock()
        self.subs.append((kind, sub))
        return sub


def test_listen_modes_subscribe_and_resubscribe(protected):
    mc = SubMesh()
    radiocontacts.register(mc)
    assert [k for k, _ in mc.subs] == [EventType.ADVERTISEMENT, EventType.CONTACT_DELETED]
    first = [s for _, s in mc.subs]
    radiocontacts.register(mc)
    for sub in first:
        sub.unsubscribe.assert_called_once()
    assert len(mc.subs) == 4


def test_the_base_mode_subscribes_nothing(monkeypatch):
    monkeypatch.setattr(settings, "radio_read_only", False, raising=False)
    monkeypatch.setattr(settings, "othex_protect_radio", False, raising=False)
    mc = SubMesh()
    radiocontacts.register(mc)
    assert mc.subs == []


def test_the_check_is_a_read_the_guard_allows():
    assert 30 in readonly.READ_ONLY_COMMANDS
    assert 30 not in readonly.PROTECTED_COMMANDS
