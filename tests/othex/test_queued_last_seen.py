"""A message the radio kept while nothing was connected is not fresh evidence."""

import asyncio
import contextvars
from types import SimpleNamespace

import pytest

from app.event_handlers import on_contact_message
from app.models import ContactUpsert
from app.othex import push_alerts, radios
from app.repository import ContactRepository

KEY = "d4" * 32


def _event(text: str) -> SimpleNamespace:
    return SimpleNamespace(
        payload={
            "public_key": KEY,
            "text": text,
            "sender_timestamp": 1234,
            "txt_type": 0,
            "path_len": 1,
        }
    )


async def _last_seen() -> int | None:
    return (await ContactRepository.get_by_key(KEY)).last_seen


@pytest.fixture
async def contact(test_db):
    await ContactRepository.upsert(ContactUpsert.from_radio_dict(KEY, {"adv_name": "Heron"}))
    assert await _last_seen() is None


@pytest.mark.asyncio
async def test_a_queued_dm_does_not_mark_its_sender_heard(contact):
    with push_alerts.queued_on_radio():
        await on_contact_message(_event("kept on the radio"))
    assert await _last_seen() is None
    await on_contact_message(_event("live"))
    assert await _last_seen() is not None


@pytest.mark.asyncio
async def test_the_librarys_own_handler_task_during_a_drain_counts_as_queued(contact):
    # the library starts its subscriber as a task of its own, outside the drain's block
    with push_alerts.queued_on_radio():
        await asyncio.create_task(
            on_contact_message(_event("handed over during the drain")),
            context=contextvars.Context(),
        )
    assert await _last_seen() is None
    assert not push_alerts.in_queue_drain()


@pytest.mark.asyncio
async def test_a_long_lived_task_is_not_left_marked_after_a_drain(contact):
    # the main radio's poll loop is one task for the whole session: a message it
    # handles while another radio drains must not mark what it handles afterwards
    async def poll_loop():
        draining = asyncio.Event()

        async def other_radio_drain():
            with push_alerts.queued_on_radio():
                draining.set()
                await asyncio.sleep(0.05)

        drain = asyncio.create_task(other_radio_drain(), context=contextvars.Context())
        await draining.wait()
        await on_contact_message(_event("caught by the poll during it"))
        await drain
        assert not push_alerts.in_queue_drain()
        await on_contact_message(_event("live, after the drain"))

    await asyncio.create_task(poll_loop(), context=contextvars.Context())
    assert await _last_seen() is not None


class _Radio:
    """Stands in for the library's radio: keeps what subscribes to it."""

    def __init__(self):
        self.subs: list = []

    def subscribe(self, event_type, callback):
        radio = self

        class _Sub:
            def unsubscribe(self):
                radio.subs.remove(entry)

        entry = (event_type, callback)
        self.subs.append(entry)
        return _Sub()

    def say_queue_empty(self):
        from meshcore import EventType

        for event_type, callback in list(self.subs):
            if event_type == EventType.NO_MORE_MSGS:
                callback(None)


async def _late(coro):
    # the library's handler task, started after the drain's block has ended
    await asyncio.create_task(coro, context=contextvars.Context())


@pytest.mark.asyncio
async def test_a_late_reply_to_a_drain_cut_short_is_still_queued(contact):
    radio = _Radio()
    with push_alerts.queued_on_radio(radio):
        pass  # get_msg timed out: the reply is still on its way
    await _late(on_contact_message(_event("four hours old, two seconds late")))
    assert await _last_seen() is None
    radio.say_queue_empty()  # the queue is all in
    await asyncio.sleep(0)  # closed one loop turn later
    assert radio.subs == []
    await _late(on_contact_message(_event("live")))
    assert await _last_seen() is not None


@pytest.mark.asyncio
async def test_a_drain_that_empties_the_queue_leaves_no_backlog(contact):
    radio = _Radio()
    with push_alerts.queued_on_radio(radio):
        push_alerts.queue_done()
    assert radio.subs == []
    await _late(on_contact_message(_event("live")))
    assert await _last_seen() is not None


@pytest.mark.asyncio
async def test_an_open_backlog_ends_on_its_own(contact, monkeypatch):
    radio = _Radio()
    with push_alerts.queued_on_radio(radio):
        pass
    clock = [push_alerts.time.monotonic() + push_alerts.BACKLOG_OPEN_SECONDS + 1]
    monkeypatch.setattr(push_alerts.time, "monotonic", lambda: clock[0])
    await _late(on_contact_message(_event("live, long after")))
    assert await _last_seen() is not None
    assert radio.subs == []


@pytest.mark.asyncio
async def test_a_secondary_radios_late_reply_is_queued_too():
    radio = _Radio()
    seen = []

    class Link:
        label = "Truck"

        async def _store_dm(self, payload):
            seen.append(push_alerts.in_queue_drain())
            return True

    with push_alerts.queued_on_radio(radio):
        pass
    await _late(radios.SecondaryLink._on_contact_msg(Link(), _event("late")))
    radio.say_queue_empty()
    await asyncio.sleep(0)
    await _late(radios.SecondaryLink._on_contact_msg(Link(), _event("live")))
    assert seen == [True, False]


@pytest.mark.asyncio
async def test_a_late_reply_and_the_empty_queue_in_one_read_is_still_queued():
    # both frames in one serial read: the library queues both events before its
    # dispatcher runs, so the handler's task starts only after "queue empty" is seen
    from meshcore import EventType
    from meshcore.events import Event, EventDispatcher

    dispatcher = EventDispatcher()
    await dispatcher.start()
    seen = []

    async def handler(_event):
        with push_alerts.adopt_running_drain():
            seen.append(push_alerts.in_queue_drain())

    dispatcher.subscribe(EventType.CONTACT_MSG_RECV, handler)
    radio = SimpleNamespace(subscribe=dispatcher.subscribe)
    try:
        with push_alerts.queued_on_radio(radio):
            pass  # get_msg timed out
        await dispatcher.dispatch(Event(EventType.CONTACT_MSG_RECV, {"text": "4 h old"}))
        await dispatcher.dispatch(Event(EventType.NO_MORE_MSGS, {}))
        await asyncio.sleep(0.05)
    finally:
        await dispatcher.stop()
    assert seen == [True]
    assert not push_alerts._backlog_pending()


@pytest.mark.asyncio
async def test_an_open_backlog_ends_on_time_with_no_message_to_look(monkeypatch):
    # a radio that never came back is not kept in memory
    monkeypatch.setattr(push_alerts, "BACKLOG_OPEN_SECONDS", 0)
    radio = _Radio()
    with push_alerts.queued_on_radio(radio):
        pass
    assert id(radio) in push_alerts._backlog_open
    await asyncio.sleep(1.1)
    assert push_alerts._backlog_open == {}
    assert radio.subs == []


@pytest.mark.asyncio
async def test_a_new_drain_closes_the_backlog_an_earlier_one_left():
    radio = _Radio()
    with push_alerts.queued_on_radio(radio):
        pass
    with push_alerts.queued_on_radio(radio):
        assert id(radio) not in push_alerts._backlog_open
        push_alerts.queue_done()
    assert radio.subs == []
