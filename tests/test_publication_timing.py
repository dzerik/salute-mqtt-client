"""Publication timing and reconnect acknowledgements with a controllable event loop."""

import asyncio
from unittest.mock import AsyncMock, Mock, call

import pytest

from salute_mqtt_client.ack_audit import AckAudit
from salute_mqtt_client.config_publish_gate import ConfigPublishGate
from salute_mqtt_client.reconnect_ack_guard import ReconnectAckGuard

pytestmark = pytest.mark.asyncio


async def test_acknowledgement_ignores_already_queued_timeout_without_cancel_handle():
    loop = Mock()
    loop.call_later.return_value = object()
    expired = Mock()
    guard = ReconnectAckGuard(on_expire=expired)
    guard.activate(1, loop)
    queued_timeout = loop.call_later.call_args.args[1]
    asyncio.get_running_loop().call_soon(queued_timeout)
    guard.acknowledge()
    await asyncio.sleep(0)
    assert not guard.is_awaiting
    expired.assert_not_called()


class Clock:
    """Only implement the public scheduling interface used by the gates."""

    def __init__(self):
        self.now = 0
        self.timers = []

    def time(self):
        return self.now

    def call_later(self, delay, callback):
        handle = asyncio.Handle(callback, (), asyncio.get_running_loop())
        self.timers.append((self.now + delay, handle, callback))
        return handle

    def advance(self, seconds):
        target = self.now + seconds
        while self.timers:
            timer = min(self.timers, key=lambda event: event[0])
            if timer[0] > target:
                break
            self.timers.remove(timer)
            self.now, handle, callback = timer
            if not handle.cancelled():
                callback()
        self.now = target


async def test_reconnect_replaces_pending_guard_and_ack_suppresses_expiration():
    clock = Clock()
    expired = Mock()
    guard = ReconnectAckGuard(on_expire=expired)
    assert not guard.is_awaiting and not guard.is_deadline_exceeded
    guard.activate(4, clock)
    clock.advance(3)
    guard.activate(4, clock)
    clock.advance(1)
    assert guard.is_awaiting
    expired.assert_not_called()
    guard.acknowledge()
    guard.acknowledge()
    clock.advance(4)
    assert not guard.is_awaiting
    expired.assert_not_called()
    guard.activate(1, clock)
    clock.advance(1)
    expired.assert_called_once_with()
    assert not guard.timeout_check()
    guard.clear()
    guard = ReconnectAckGuard()
    guard.activate(1, clock)
    clock.advance(1)
    assert not guard.is_awaiting


async def test_deadline_handled_synchronously_is_not_reported_again_by_timer():
    clock = Clock()
    expired = Mock()
    guard = ReconnectAckGuard(on_expire=expired)
    guard.activate(0, clock)
    assert guard.is_deadline_exceeded
    assert guard.timeout_check()
    clock.advance(0)
    assert not guard.is_awaiting and not guard.timeout_check()
    expired.assert_not_called()


async def test_ack_and_audit_have_independent_deadlines_and_cancel_together():
    clock = Clock()
    events = []
    audit = AckAudit(
        clock,
        grace_timeout=4,
        audit_delay=1,
        on_audit=lambda: events.append("audit"),
        on_guard_expired=lambda: events.append("expired"),
    )
    audit.activate_post_connect()
    assert audit.is_awaiting and not audit.timeout_check()
    audit.schedule_audit()
    audit.set_audit_delay(3)
    audit.schedule_audit()
    clock.advance(2)
    assert events == []
    audit.acknowledge()
    clock.advance(3)
    assert events == ["audit"]
    audit.activate_post_connect()
    clock.advance(4)
    assert events == ["audit", "expired"] and not audit.is_awaiting
    audit.activate_post_connect()
    audit.schedule_audit()
    audit.cancel()
    audit.cancel()
    clock.advance(10)
    assert events == ["audit", "expired"]


class Publication:
    def __init__(self, *, known=True, max_wait=5):
        self.clock = Clock()
        self.ready = set()
        self.jobs = []
        self.send = AsyncMock(return_value=True)
        self.gate = ConfigPublishGate(
            loop=self.clock,
            settle_delay=2,
            max_wait=max_wait,
            get_enabled_entity_ids=lambda: ["lamp"],
            get_ready_entity_ids=lambda: self.ready,
            get_cloud_known_ids=lambda: frozenset({"lamp"} if known else set()),
            publish=self.send,
            create_task=self.create_task,
        )

    def create_task(self, coro, *, name):
        task = asyncio.create_task(coro, name=name)
        self.jobs.append(task)
        return task


async def test_known_device_waits_for_readiness_but_repeated_changes_cannot_extend_deadline(caplog):
    publication = Publication()
    gate = publication.gate
    gate.request("reconnect")
    publication.clock.advance(2)
    assert gate.has_pending and not publication.jobs
    gate.request("rename")
    publication.clock.advance(2)
    assert gate.has_pending and not publication.jobs
    gate.request("change")
    publication.clock.advance(1)
    assert not gate.has_pending
    await asyncio.gather(*publication.jobs)
    publication.send.assert_awaited_once_with()
    assert "lamp" in caplog.text


async def test_new_device_does_not_block_known_snapshot_and_is_coalesced():
    publication = Publication(known=False)
    gate = publication.gate
    assert await gate.wait_until_ready()
    gate.update_delays(settle_delay=3, max_wait=10)
    gate.request("added")
    publication.clock.advance(2)
    gate.request("changed")
    publication.clock.advance(2)
    assert gate.has_pending and not publication.jobs
    publication.clock.advance(1)
    await asyncio.gather(*publication.jobs)
    publication.send.assert_awaited_once_with()


async def test_ready_event_releases_waiter_and_cancels_pending_timer():
    publication = Publication()
    gate = publication.gate
    gate.request("loading")
    waiter = asyncio.create_task(gate.wait_until_ready())
    await asyncio.sleep(0)
    assert not waiter.done()
    publication.ready.add("lamp")
    gate.request("loaded")
    assert await asyncio.wait_for(waiter, 1)
    assert not gate.has_pending
    publication.clock.advance(10)
    await asyncio.gather(*publication.jobs)
    publication.send.assert_awaited_once_with()


async def test_timeout_and_explicit_flush_do_not_leave_delayed_publications(caplog):
    publication = Publication(max_wait=0)
    gate = publication.gate
    assert not await gate.wait_until_ready()
    assert "lamp" in caplog.text
    gate.request("pending")
    publication.send.return_value = False
    assert not await gate.publish_when_ready()
    gate.request("pending")
    publication.send.return_value = True
    assert await gate.flush_now()
    gate.request("cancel")
    gate.cancel()
    publication.clock.advance(10)
    assert not publication.jobs and not gate.has_pending
    assert publication.send.await_args_list == [call(), call(force=True)]
