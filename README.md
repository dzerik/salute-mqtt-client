# salute-mqtt-client

[![CI](https://github.com/dzerik/salute-mqtt-client/actions/workflows/ci.yml/badge.svg)](https://github.com/dzerik/salute-mqtt-client/actions/workflows/ci.yml)

An unofficial asyncio client for the Sber Smart Home partner MQTT protocol.
It validates device configurations and status updates against the C2C
catalogue and delivers incoming commands to your callbacks.

## Installation

Use Python 3.13 or later. To connect, you need an authorized partner account,
a broker address and the topic filters assigned to your account.

```bash
python -m pip install salute-mqtt-client
```

## Encode a state update offline

```python
import json

from salute_mqtt_client import State, encode_status

on = {"key": "on_off", "value": {"type": "BOOL", "bool_value": True}}
states = [State("lamp", [on]), State("button", [on], event=True)]

update = json.loads(encode_status(states))
assert update["devices"]["lamp"]["states"] == [on]
restored = json.loads(encode_status(states, restore=True))
assert set(restored["devices"]) == {"lamp"}
```

Use a JSON number for a FLOAT value. An invalid state raises `ValueError`
before publication. Mark one-shot events with `event=True` to avoid repeating
them when restoring state after a disconnect.

## Connect and receive commands

The application supplies the callback functions and owns their logging.
Keep secrets, raw payloads and private topics out of logs.

```python
import asyncio

from salute_mqtt_client import MqttClientService, MqttServiceHooks, SberMqttCredentials


async def serve(login, password, broker, port, subscriptions, on_message, on_connected, on_disconnected, shutdown):
    session = MqttClientService(
        credentials=SberMqttCredentials(login, password, broker, port),
        hooks=MqttServiceHooks(on_message, on_connected, on_disconnected),
        reconnect_min=1,
        reconnect_max=60,
        subscriptions=tuple(subscriptions),
    )
    await session.async_connect(10)
    task = asyncio.create_task(session.run())
    try:
        await shutdown.wait()
    finally:
        await session.stop()
        await task
```

TLS verification is on by default. Supply `trusted_certificate` on
`SberMqttCredentials` for a private trust chain. The optional preflight
`async_connect(10)` opens the connection with a timeout in seconds. A single
`run()` task takes over that connection. Signal an `asyncio.Event` to shut down
the example.

* `on_connected(client)` runs after subscriptions are restored.
* `on_message(topic, payload)` receives a string and bytes. A callback error
  skips the message and the loop continues.
* `on_disconnected(error, unexpected)` returns a boolean. Return `True` to
  retry with backoff or `False` to end the loop.

## Publish safely

The broker treats a configuration as the complete device list. Omitting a
previously published device can remove it and discard its room assignment.
Build `Snapshot(devices, expected, ready=True, hub=hub)` with an independent
list of expected IDs excluding the hub. An incomplete snapshot raises
`ConfigBlocked` during encoding. Use
`await session.publish_config(root_topic, snapshot)` when ready. Clearing the
last device requires empty lists and explicit `clear=True`.

`execute_commands(payload, execute)` separates accepted and rejected commands
and preserves the request ID. Only acknowledge accepted commands. For messages
with a correlation ID, use `session.replies.request(send, timeout=...)` and
resolve the ID through `session.replies.resolve(key, response)`. Pending
requests fail with `ConnectionError` on disconnect.

## Project information

[Changelog](https://github.com/dzerik/salute-mqtt-client/blob/main/CHANGELOG.md) · [Contributing](https://github.com/dzerik/salute-mqtt-client/blob/main/CONTRIBUTING.md) · [Support](https://github.com/dzerik/salute-mqtt-client/blob/main/SUPPORT.md) · [Security](https://github.com/dzerik/salute-mqtt-client/blob/main/SECURITY.md)

Released under the [MIT license](https://github.com/dzerik/salute-mqtt-client/blob/main/LICENSE). See [legal notices](https://github.com/dzerik/salute-mqtt-client/blob/main/LEGAL.md) for attribution.
