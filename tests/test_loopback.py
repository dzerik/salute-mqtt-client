"""Real loopback MQTT with an ephemeral private test CA and no outside connections."""

import asyncio
import json
import shutil
import socket
import ssl
import subprocess
from unittest.mock import AsyncMock

import aiomqtt
import pytest

from salute_mqtt_client import (
    ConfigBlocked,
    MqttClientService,
    MqttServiceHooks,
    SberMqttCredentials,
    Snapshot,
    State,
    execute_commands,
    parse_sber_status_request,
)
from salute_mqtt_client.tls import create_ssl_context

from .test_publication import COMMAND, ON, RELAY


@pytest.mark.parametrize("minimum", [ssl.TLSVersion.MINIMUM_SUPPORTED, ssl.TLSVersion.TLSv1_3])
@pytest.mark.parametrize("verify", [True, False])
def test_broker_tls_floor_preserves_stricter_settings(monkeypatch, minimum, verify):
    context = ssl.create_default_context()
    context.minimum_version = minimum
    monkeypatch.setattr(ssl, "create_default_context", lambda: context)

    actual = create_ssl_context(verify=verify)
    assert actual.minimum_version == max(minimum, ssl.TLSVersion.TLSv1_2)
    assert actual.check_hostname is verify
    assert actual.verify_mode == (ssl.CERT_REQUIRED if verify else ssl.CERT_NONE)


def test_deferred_handshake_keeps_socket_for_retry_and_closes_it_on_failure():
    context = create_ssl_context()
    client, peer = socket.socketpair()
    with (
        client,
        peer,
        context.wrap_socket(client, server_hostname="localhost", do_handshake_on_connect=False) as stream,
    ):
        stream.setblocking(False)
        with pytest.raises(ssl.SSLWantReadError):
            stream.do_handshake()
        assert stream.fileno() >= 0
        peer.close()
        with pytest.raises(OSError):
            stream.do_handshake()
        assert stream.fileno() == -1


@pytest.fixture
def broker(tmp_path):
    if not shutil.which("mosquitto") or not shutil.which("openssl"):
        pytest.skip("install mosquitto and openssl for loopback tests")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    cert = tmp_path / "test.crt"
    private = tmp_path / "test.secret"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(private),
            "-out",
            str(cert),
        ],
        capture_output=True,
        check=True,
    )
    config = tmp_path / "broker.conf"
    config.write_text(f"listener {port} 127.0.0.1\nallow_anonymous true\ncertfile {cert}\nkeyfile {private}\n")
    process = subprocess.Popen(["mosquitto", "-c", str(config)])
    try:
        yield port, cert.read_text(), process
    finally:
        process.terminate()
        process.wait(timeout=5)


@pytest.mark.asyncio
async def test_loopback(broker, caplog):
    port, trust, process = broker
    async with asyncio.timeout(10):
        while True:
            assert process.poll() is None
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
            except OSError:
                await asyncio.sleep(0.02)
                continue
            writer.close()
            await writer.wait_closed()
            break
        ready = asyncio.Queue()
        errors = []
        executor = AsyncMock(return_value=False)
        received = asyncio.Queue()
        states = [State("switch.lamp", [ON]), State("button.press", [ON], event=True)]

        async def message(topic, body):
            if topic.endswith("/commands"):
                await received.put(await execute_commands(body, executor))
            elif topic.endswith("/status_request"):
                assert parse_sber_status_request(body) == ["switch.lamp"]
                await service.publish_status("test", states, restore=True)
            elif topic.endswith("/reply"):
                reply = json.loads(body)
                service.replies.resolve(reply["request_id"], reply)

        async def disconnected(err, unexpected):
            errors.append(err)
            return True

        secret = "test-password-hidden"
        login = SberMqttCredentials("test-account-hidden", secret, "127.0.0.1", port, True)
        assert "test-account-hidden" not in repr(login)
        service = MqttClientService(
            credentials=login,
            subscriptions=("test/down/#",),
            hooks=MqttServiceHooks(message, ready.put, disconnected),
            reconnect_min=1,
            reconnect_max=2,
        )
        with pytest.raises((ssl.SSLError, aiomqtt.MqttError)) as denied:
            await service.async_connect(3)
        assert "CERTIFICATE_VERIFY_FAILED" in str(denied.value)
        assert all(secret not in value for value in (str(denied.value), repr(login), caplog.text))
        service.update_trusted_certificate(trust)
        await service.async_connect(3)
        async with aiomqtt.Client("127.0.0.1", port, tls_context=ssl.create_default_context(cadata=trust)) as peer:
            await peer.subscribe("test/up/#")
            task = asyncio.create_task(service.run())
            try:
                await ready.get()
                assert service.is_connected
                for rows, expected in [
                    ([], []),
                    ([RELAY], ["switch.lamp", "missing"]),
                    ([RELAY, RELAY], ["switch.lamp"]),
                    ([{}], ["switch.lamp"]),
                ]:
                    with pytest.raises(ConfigBlocked):
                        await service.publish_config("test", Snapshot(rows, expected, ready=True))
                for snapshot in (
                    Snapshot([RELAY], ["switch.lamp"], ready=True),
                    Snapshot([], [], ready=True, clear=True),
                ):
                    await service.publish_config("test", snapshot)
                    assert json.loads((await anext(peer.messages)).payload) == {"devices": snapshot.devices}
                await service.publish_status("test", states)
                assert len(json.loads((await anext(peer.messages)).payload)["devices"]) == 2

                async def send(key):
                    await service.publish("test/up/probe", key)

                pending = asyncio.create_task(service.replies.request(send, timeout=3))
                stale = (await anext(peer.messages)).payload.decode()
                assert not pending.done()
                service.request_reconnect()
                with pytest.raises(ConnectionError):
                    await pending
                await ready.get()
                assert errors
                pending = asyncio.create_task(service.replies.request(send, timeout=3))
                current = (await anext(peer.messages)).payload.decode()
                for key in (stale, current):
                    await peer.publish("test/down/reply", json.dumps({"request_id": key}))
                assert (await pending)["request_id"] == current
                await peer.publish("test/down/status_request", '{"devices":["switch.lamp"]}')
                assert json.loads((await anext(peer.messages)).payload) == COMMAND
                await peer.publish("test/down/commands", json.dumps({**COMMAND, "request_id": "r2"}))
                response = await received.get()
                assert response.request_id == "r2" and response.rejected == ("switch.lamp",)
                executor.assert_awaited_once()
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(anext(peer.messages), 0.15)
            finally:
                await service.stop()
                await task
            assert not service.is_connected
