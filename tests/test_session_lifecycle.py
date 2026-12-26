"""MQTT connection lifecycle at the aiomqtt boundary, without an external broker."""

import asyncio
import ssl
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, call

import aiomqtt
import pytest

from salute_mqtt_client import MqttClientService, MqttReconnectRequested, MqttServiceHooks, SberMqttCredentials, State

pytestmark = pytest.mark.asyncio


def connection():
    client = MagicMock()
    client.__aenter__.return_value = client
    client.__aexit__.return_value = False
    client.publish = AsyncMock()
    client.subscribe = AsyncMock()
    return client


def session(monkeypatch, *clients, minimum=1, maximum=2):
    factory = Mock(side_effect=clients)
    monkeypatch.setattr(aiomqtt, "Client", factory)
    hooks = MqttServiceHooks(AsyncMock(), AsyncMock(), AsyncMock(return_value=False))
    service = MqttClientService(
        credentials=SberMqttCredentials("test", "unused", "example.invalid", 8883),
        hooks=hooks,
        subscriptions=("down/#", "status", "down/#"),
        reconnect_min=minimum,
        reconnect_max=maximum,
    )
    return service, hooks, factory


async def test_disconnect_veto_stops_loop_and_allows_explicit_restart(monkeypatch):
    first, second = connection(), connection()
    error = aiomqtt.MqttError("denied")
    first.__aenter__.side_effect = error
    service, hooks, _ = session(monkeypatch, first, second)
    await service.run()
    hooks.on_disconnected.assert_awaited_once_with(error, False)
    assert service.client is None and not service.is_connected
    await service.async_connect(2)
    await service.stop()
    second.__aexit__.assert_awaited_once()


async def test_offline_calls_and_explicit_tls_settings(monkeypatch, caplog):
    client = connection()
    service, hooks, factory = session(monkeypatch, client)
    assert service.client is None and service.queued_inbound_count == 0
    with pytest.raises(RuntimeError, match="Not connected"):
        await service.publish("up", b"test")
    with pytest.raises(RuntimeError, match="Not connected"):
        await service.subscribe("down")
    await service.publish_status("root", [State("button", [], event=True)], restore=True)
    service.update_verify_ssl(False)
    await service.async_connect(2)
    ctx = factory.call_args.kwargs["tls_context"]
    assert ctx.verify_mode == ssl.CERT_NONE and not ctx.check_hostname
    assert "DISABLED" in caplog.text
    with pytest.raises(RuntimeError):
        await service.async_connect(2)
    client.__aexit__.side_effect = aiomqtt.MqttError("already gone")
    await service.stop()
    await service.stop()
    client.__aexit__.assert_awaited_once()
    hooks.on_connected.assert_not_awaited()


async def test_new_tls_settings_discard_pending_connection_before_subscribing(monkeypatch):
    stale, fresh = connection(), connection()
    service, hooks, factory = session(monkeypatch, stale, fresh)
    service.update_verify_ssl(False)
    await service.async_connect(2)
    service.update_verify_ssl(True)
    service.update_backoff_limits(3, 10)
    service.request_reconnect()
    assert service.reconnect_interval == 3
    hooks.on_connected.side_effect = lambda _: service.request_reconnect()

    async def idle():
        await asyncio.Event().wait()
        yield

    fresh.messages.__aiter__.side_effect = idle
    await asyncio.wait_for(service.run(), 3)
    stale.__aexit__.assert_awaited_once()
    stale.subscribe.assert_not_awaited()
    assert factory.call_args.kwargs["tls_context"].verify_mode == ssl.CERT_REQUIRED
    assert fresh.subscribe.await_args_list == [call("down/#"), call("status")]
    hooks.on_connected.assert_awaited_once_with(fresh)
    reason, unexpected = hooks.on_disconnected.await_args.args
    assert isinstance(reason, MqttReconnectRequested) and not unexpected
    fresh.__aexit__.assert_awaited_once()
    assert not service.is_connected and service.client is None


async def test_bad_message_does_not_prevent_later_commands_or_publish(monkeypatch, caplog):
    client = connection()
    service, hooks, _ = session(monkeypatch, client)
    client.messages.__aiter__.return_value = [
        SimpleNamespace(topic="down/set", payload=payload) for payload in [b"bad", b"good", b"after-stop"]
    ]
    client.messages.__len__.return_value = 3

    async def consume(topic, body):
        if body == b"bad":
            raise ValueError("unrecognized")
        await service.publish("up/ack", body)
        await service.stop()

    async def connected(current):
        assert current is client and service.client is client
        assert service.is_connected and service.queued_inbound_count == 3
        await service.subscribe("changes/#")

    hooks.on_message.side_effect = consume
    hooks.on_connected.side_effect = connected
    await asyncio.wait_for(service.run(), 3)
    assert hooks.on_message.await_args_list == [call("down/set", b"bad"), call("down/set", b"good")]
    assert "down/set" not in caplog.text and "unrecognized" not in caplog.text
    assert "on_message" in caplog.text and "ValueError" in caplog.text
    client.publish.assert_awaited_once_with("up/ack", b"good")
    assert client.subscribe.await_args_list == [call("down/#"), call("status"), call("changes/#")]
    assert not service.is_connected and service.queued_inbound_count == 0


async def test_broker_errors_back_off_and_unexpected_failures_are_distinguished(monkeypatch):
    import random

    monkeypatch.setattr(random, "uniform", lambda low, high: low)
    clients = [connection() for _ in range(3)]
    service, hooks, _ = session(monkeypatch, *clients)
    errors = [aiomqtt.MqttError("lost"), aiomqtt.MqttError("busy"), OSError("network")]
    for client, err in zip(clients, errors, strict=True):
        client.__aenter__.side_effect = err
    delays = []

    async def decide(error, unexpected):
        delays.append(service.reconnect_interval)
        return not unexpected

    hooks.on_disconnected.side_effect = decide
    await asyncio.wait_for(service.run(), 5)
    assert delays == [1, 2, 2]
    assert hooks.on_disconnected.await_args_list == [
        call(errors[0], False),
        call(errors[1], False),
        call(errors[2], True),
    ]
    hooks.on_connected.assert_not_awaited()


async def test_failed_disconnect_hook_does_not_end_reconnect_loop(monkeypatch, caplog):
    first, second = connection(), connection()
    service, hooks, _ = session(monkeypatch, first, second, minimum=0)
    error = aiomqtt.MqttError("unable to subscribe")
    first.subscribe.side_effect = error
    second.__aenter__.side_effect = error
    hooks.on_disconnected.side_effect = [ValueError("broken hook"), False]
    await asyncio.wait_for(service.run(), 3)
    assert hooks.on_disconnected.await_count == 2
    assert "broken hook" not in caplog.text
    assert "on_disconnected" in caplog.text and "ValueError" in caplog.text
    hooks.on_connected.assert_not_awaited()
    first.__aexit__.assert_awaited_once()


async def test_cancel_during_message_does_not_reconnect_or_keep_session_busy(monkeypatch):
    client, next_client = connection(), connection()
    service, hooks, _ = session(monkeypatch, client, next_client)
    client.messages.__aiter__.return_value = [SimpleNamespace(topic="in", payload=b"1")]
    hooks.on_message.side_effect = asyncio.CancelledError
    await asyncio.wait_for(service.run(), 3)
    client.__aexit__.assert_awaited_once()
    hooks.on_disconnected.assert_not_awaited()
    await service.async_connect(2)
    await service.stop()
    next_client.__aexit__.assert_awaited_once()


async def test_timed_out_connect_can_fail_late_without_disturbing_next_attempt(monkeypatch):
    late, fresh = connection(), connection()
    service, hooks, _ = session(monkeypatch, late, fresh)
    # Only the broker handshake should count against this deliberately short timeout.
    monkeypatch.setattr(service, "_create_ssl_context", AsyncMock())
    finish = asyncio.Event()
    failed = asyncio.Event()

    async def late_failure(*_):
        await finish.wait()
        failed.set()
        raise aiomqtt.MqttError("denied")

    late.__aenter__.side_effect = late_failure
    async with asyncio.timeout(3):
        with pytest.raises(TimeoutError, match="example.invalid:8883"):
            await service.async_connect(0.01)
        await service.async_connect(1)
        finish.set()
        await failed.wait()
        await service.stop()
    late.__aexit__.assert_not_awaited()
    fresh.__aexit__.assert_awaited_once()
    hooks.on_disconnected.assert_not_awaited()


@pytest.mark.parametrize("initial", [1, 5])
async def test_stable_session_uses_current_minimum_and_closes_preconnected_client(monkeypatch, initial):
    client = connection()
    service, hooks, _ = session(monkeypatch, client, minimum=initial, maximum=10)
    service.update_backoff_limits(1, 10)
    assert service.reconnect_interval == initial
    monkeypatch.setattr("salute_mqtt_client.session.STABLE_SESSION_SECONDS", 0)

    async def stop_after_timer(_):
        # Queue behind the stability timer already armed by the service.
        ready = asyncio.Event()
        asyncio.get_running_loop().call_later(0, ready.set)
        await ready.wait()
        await service.stop()

    hooks.on_connected.side_effect = stop_after_timer
    await service.async_connect(2)
    await asyncio.wait_for(service.run(), 3)
    assert service.reconnect_interval == 1
    hooks.on_connected.assert_awaited_once_with(client)
    hooks.on_disconnected.assert_not_awaited()
    client.__aexit__.assert_awaited_once()


@pytest.mark.parametrize("hook_error", [asyncio.CancelledError, ValueError])
async def test_tls_change_while_subscribing_never_exposes_stale_session(monkeypatch, hook_error):
    stale, fresh = connection(), connection()
    service, hooks, factory = session(monkeypatch, stale, fresh)
    stale.subscribe.side_effect = lambda _: service.request_reconnect()
    hooks.on_disconnected.side_effect = hook_error("aborted")

    async def stop(_):
        await service.stop()

    hooks.on_connected.side_effect = stop
    await asyncio.wait_for(service.run(), 3)
    stale.__aexit__.assert_awaited_once()
    reason, unexpected = hooks.on_disconnected.await_args.args
    assert isinstance(reason, MqttReconnectRequested)
    assert not unexpected
    if hook_error is asyncio.CancelledError:
        hooks.on_connected.assert_not_awaited()
        assert factory.call_count == 1
    else:
        hooks.on_connected.assert_awaited_once_with(fresh)
        fresh.__aexit__.assert_awaited_once()


async def test_requested_retry_interrupts_backoff_after_unexpected_failure(monkeypatch):
    first, second = connection(), connection()
    service, hooks, _ = session(monkeypatch, first, second, minimum=60, maximum=120)
    error = OSError("network")
    first.__aenter__.side_effect = error

    async def retry(*_):
        service.request_reconnect()
        return True

    async def stop(_):
        await service.stop()

    hooks.on_disconnected.side_effect = retry
    hooks.on_connected.side_effect = stop
    await asyncio.wait_for(service.run(), 3)
    hooks.on_disconnected.assert_awaited_once_with(error, True)
    hooks.on_connected.assert_awaited_once_with(second)
    assert service.reconnect_interval == 60


async def test_cancellation_in_broker_error_hook_propagates_and_releases_session(monkeypatch):
    first, second = connection(), connection()
    service, hooks, _ = session(monkeypatch, first, second)
    first.__aenter__.side_effect = aiomqtt.MqttError("unavailable")
    hooks.on_disconnected.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await service.run()
    await service.async_connect(2)
    await service.stop()
    second.__aexit__.assert_awaited_once()
