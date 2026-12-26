"""Partner payloads based on the bridge's relay fixture."""

import json
from unittest.mock import AsyncMock

import pytest

from salute_mqtt_client import (
    ConfigBlocked,
    ReplyTracker,
    Snapshot,
    State,
    encode_status,
    execute_commands,
    parse_sber_command,
    parse_sber_status_request,
)

RELAY = {
    "id": "switch.lamp",
    "name": "Лампа",
    "room": "Зал",
    "home": "Дом",
    "partner_meta": {"ha_serial_number": "ha-12345678"},
    "model": {"id": "relay", "category": "relay", "features": ["online", "on_off"]},
}
ON = {"key": "on_off", "value": {"type": "BOOL", "bool_value": True}}
COMMAND = {"devices": {"switch.lamp": {"states": [ON]}}}


@pytest.mark.parametrize(
    ("devices", "expected", "ready", "reason"),
    [
        ([], [], True, "empty"),
        ([RELAY], ["switch.lamp"], False, "ready"),
        ([RELAY, RELAY], ["switch.lamp"], True, "duplicate"),
        ([RELAY], ["switch.lamp", "switch.lamp"], True, "duplicate"),
        ([RELAY], ["other"], True, "incomplete"),
        ([RELAY], ["switch.lamp", "other"], True, "incomplete"),
        ([{**RELAY, "model": {}}], ["switch.lamp"], True, "invalid"),
        ([{**RELAY, "name": 0}], ["switch.lamp"], True, "invalid"),
        ([{**RELAY, "partner_meta": {"x": float("nan")}}], ["switch.lamp"], True, "invalid"),
    ],
)
def test_config_barrier(devices, expected, ready, reason):
    with pytest.raises(ConfigBlocked, match=reason):
        Snapshot(devices, expected, ready=ready).encode()


def test_full_and_clear():
    assert json.loads(Snapshot([RELAY], ["switch.lamp"], ready=True).encode()) == {"devices": [RELAY]}
    assert json.loads(Snapshot([], [], ready=True, clear=True).encode()) == {"devices": []}
    with pytest.raises(ConfigBlocked):
        Snapshot([], ["switch.lamp"], ready=True, clear=True).encode()


def test_states_and_events():
    states = [State("switch.lamp", [ON]), State("button.press", [ON], event=True)]
    assert len(json.loads(encode_status(states))["devices"]) == 2
    assert json.loads(encode_status(states, restore=True)) == COMMAND
    assert parse_sber_status_request('{"devices":["switch.lamp"]}') == ["switch.lamp"]
    assert parse_sber_command(json.dumps(COMMAND)) == COMMAND


@pytest.mark.asyncio
async def test_rejection():
    executor = AsyncMock(return_value=False)
    response = await execute_commands(json.dumps({**COMMAND, "request_id": "r1"}), executor)
    executor.assert_awaited_once_with("switch.lamp", COMMAND["devices"]["switch.lamp"])
    assert response.request_id == "r1" and response.rejected == ("switch.lamp",) and not response.accepted


@pytest.mark.asyncio
async def test_reply_tracker():
    tracker = ReplyTracker()
    send = AsyncMock()
    with pytest.raises(TimeoutError):
        await tracker.request(send, timeout=0.01)
    old = send.call_args.args[0]

    async def accept(key):
        assert not tracker.resolve(old, {"accepted": True})
        assert tracker.resolve(key, {"accepted": False})

    assert await tracker.request(accept, timeout=1) == {"accepted": False}

    async def disconnect(key):
        tracker.disconnect()

    with pytest.raises(ConnectionError):
        await tracker.request(disconnect, timeout=1)


def test_bad_json_does_not_log_private_data(caplog):
    assert parse_sber_command('{"password":"secret-private",') == {"devices": {}}
    for entry in ("null", '{"states":false}', '{"states":[1]}'):
        parse_sber_command('{"devices":{"secret-private":' + entry + "}}")
    assert "secret-private" not in caplog.text


@pytest.mark.asyncio
async def test_cancel_preflight_closes_abandoned_connection(monkeypatch):
    import asyncio
    from unittest.mock import MagicMock

    from salute_mqtt_client import MqttClientService, MqttServiceHooks, SberMqttCredentials

    service = MqttClientService(
        credentials=SberMqttCredentials("local", "example", "localhost", 8883),
        hooks=MqttServiceHooks(AsyncMock(), AsyncMock(), AsyncMock()),
        reconnect_min=1,
        reconnect_max=5,
    )
    opened = asyncio.Event()
    started = asyncio.Event()
    closed = asyncio.Event()

    async def connect(*_):
        started.set()
        await opened.wait()

    client = MagicMock()
    client.__aenter__ = AsyncMock(side_effect=connect)
    client.__aexit__ = AsyncMock(side_effect=lambda *_: closed.set())
    monkeypatch.setattr(service, "_create_ssl_context", AsyncMock())
    monkeypatch.setattr(service, "_build_client", lambda _: client)
    async with asyncio.timeout(2):
        pending = asyncio.create_task(service.async_connect(1))
        await started.wait()
        with pytest.raises(RuntimeError):
            await service.async_connect(1)
        with pytest.raises(RuntimeError):
            await service.run()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        opened.set()
        await closed.wait()
        client.__aexit__.assert_awaited_once()
        assert not service.is_connected


def test_strict_c2c_contract_blocks_invalid_before_send():
    bad = {
        **RELAY,
        "model": {
            **RELAY["model"],
            "features": ["online", "source"],
            "category": "tv",
            "allowed_values": {"source": {"type": "ENUM", "enum_values": {"values": ["HDMI1"]}}},
        },
    }
    with pytest.raises(ConfigBlocked):
        Snapshot([bad], ["switch.lamp"], ready=True).encode()
    for value in ("0.205", True):
        state = State("sensor.air", [{"key": "tvoc_float", "value": {"type": "FLOAT", "float_value": value}}])
        with pytest.raises(ValueError):
            encode_status([state])
    valid = State("sensor.air", [{"key": "tvoc_float", "value": {"type": "FLOAT", "float_value": 0.205}}])
    assert json.loads(encode_status([valid])) == {"devices": {"sensor.air": {"states": valid.states}}}
