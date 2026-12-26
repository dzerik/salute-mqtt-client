"""Malformed partner messages, partial acceptance and per-session reply isolation."""

import json
from unittest.mock import AsyncMock, call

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

from .test_publication import ON, RELAY


@pytest.mark.parametrize("data", [b"\xff", b"[]", "false", "{}", '{"devices": null}', '{"devices": [1]}'])
def test_invalid_command_envelopes_have_no_executable_devices(data):
    assert parse_sber_command(data) == {"devices": {}}


@pytest.mark.parametrize("data", [b"\xff", b"null", "[]", "{}", '{"devices": {}}', '{"devices": [""]}'])
def test_empty_status_requests(data):
    assert parse_sber_status_request(data) == []


def test_status_preserves_order_of_valid_ids_only():
    assert parse_sber_status_request(b'{"devices":["lamp", 0, null, "fan", false]}') == ["lamp", "fan"]


@pytest.mark.asyncio
async def test_mixed_command_preserves_metadata_and_acknowledges_only_successes():
    envelope = {
        "request_id": "id-7",
        "devices": {
            "invalid": 9,
            "lamp": {"states": [False, ON, "bad"], "extra": 7},
            "fan": {"states": {}},
        },
    }
    execute = AsyncMock(side_effect=[True, False])
    result = await execute_commands(json.dumps(envelope).encode(), execute)
    assert execute.await_args_list == [call("lamp", {"states": [ON], "extra": 7}), call("fan", {"states": []})]
    assert result.request_id == "id-7"
    assert result.accepted == {"lamp": {"states": [ON], "extra": 7}}
    assert result.rejected == ("fan",)


def test_hub_is_included_in_payload_but_not_in_expected_children():
    hub = {**RELAY, "id": "gateway", "name": "Gateway"}
    payload = Snapshot([RELAY], ["switch.lamp"], ready=True, hub=hub).encode()
    assert json.loads(payload) == {"devices": [hub, RELAY]}
    with pytest.raises(ConfigBlocked, match="duplicate"):
        Snapshot([RELAY], ["switch.lamp"], ready=True, hub=RELAY).encode()
    with pytest.raises(ConfigBlocked, match="invalid"):
        Snapshot([{**RELAY, "id": " "}], [" "], ready=True).encode()
    with pytest.raises(ConfigBlocked, match="clear requires empty"):
        Snapshot([RELAY], ["switch.lamp"], ready=True, clear=True).encode()


def test_restore_does_not_send_an_empty_or_event_only_payload():
    assert encode_status([]) is None
    assert encode_status([State("button", [ON], event=True)], restore=True) is None


@pytest.mark.asyncio
async def test_failed_send_cleans_up_and_disconnect_preserves_first_reply():
    tracker = ReplyTracker()
    keys = []

    async def broken(key):
        keys.append(key)
        raise OSError("offline")

    async def reply(key):
        assert key != keys[0]
        assert tracker.resolve(key, {"ok": True})
        assert not tracker.resolve(key, {"ok": False})
        tracker.disconnect()

    with pytest.raises(OSError, match="offline"):
        await tracker.request(broken, timeout=1)
    assert not tracker.resolve(keys[0], {})
    assert await tracker.request(reply, timeout=1) == {"ok": True}
