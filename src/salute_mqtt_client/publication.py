"""Wire payloads independent of entity registries and command executors."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .protocol import parse_sber_command

type Object = dict[str, Any]


class DeviceModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow")
    id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    features: list[str] = Field(min_length=1)
    allowed_values: dict[str, Object] | None = None
    dependencies: dict[str, Object] | None = None


class Device(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow")
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    model: DeviceModel
    home: str | None = None
    room: str | None = None
    parent_id: str | None = None
    partner_meta: Object | None = None


class ConfigBlocked(ValueError):
    """The complete desired export could not be described."""


@dataclass(frozen=True, slots=True)
class Snapshot:
    devices: Sequence[Object]
    expected: Sequence[str]
    ready: bool
    hub: Object | None = None
    clear: bool = False

    def encode(self) -> str:
        if not self.ready:
            raise ConfigBlocked("not ready")
        rows = [*self.devices]
        combined = [self.hub, *rows] if self.hub is not None else rows
        try:
            ids = []
            for row in combined:
                device = Device.model_validate(row)
                if "online" not in device.model.features or not device.id.strip():
                    raise ConfigBlocked("invalid device")
                if set(device.model.allowed_values or {}) - set(device.model.features):
                    raise ConfigBlocked("invalid allowed_values")
                ids.append(device.id)
            payload = json.dumps({"devices": combined}, allow_nan=False)
        except (ValueError, TypeError) as err:
            raise ConfigBlocked("invalid device") from err
        if len(set(ids)) != len(ids) or len(set(self.expected)) != len(self.expected):
            raise ConfigBlocked("duplicate device id")
        if set(ids[int(self.hub is not None) :]) != set(self.expected):
            raise ConfigBlocked("incomplete export")
        if self.clear and rows:
            raise ConfigBlocked("clear requires empty export")
        if not rows and not self.clear:
            raise ConfigBlocked("empty export without explicit clear")
        return payload


@dataclass(frozen=True, slots=True)
class State:
    device_id: str
    states: list[Object]
    event: bool = False


def encode_status(states: Sequence[State], *, restore: bool = False) -> str | None:
    devices = {row.device_id: {"states": row.states} for row in states if not (restore and row.event)}
    return encode_devices(devices) if devices else None


def encode_devices(devices: Object | list[Object]) -> str:
    return json.dumps({"devices": devices}, allow_nan=False)


@dataclass(frozen=True, slots=True)
class CommandResult:
    request_id: str | int | None
    accepted: Object
    rejected: tuple[str, ...]


async def execute_commands(payload: bytes | str, execute: Callable[[str, Object], Awaitable[bool]]) -> CommandResult:
    """Expose failures to the caller. Never echo a rejected state as successful."""
    return await execute_devices(parse_sber_command(payload), execute)


async def execute_devices(command: Object, execute: Callable[[str, Object], Awaitable[bool]]) -> CommandResult:
    """Dispatch an already decoded command after the session guard has admitted it."""
    accepted = {}
    rejected = []
    for device_id, values in command["devices"].items():
        if await execute(device_id, values):
            accepted[device_id] = values
        else:
            rejected.append(device_id)
    return CommandResult(command.get("request_id"), accepted, tuple(rejected))


class ReplyTracker:
    """For exchanges with explicit correlation. A successful publish is only delivery."""

    def __init__(self) -> None:
        self._pending: dict[str, asyncio.Future[Object]] = {}

    async def request(self, send: Callable[[str], Awaitable[None]], *, timeout: float) -> Object:  # noqa: ASYNC109
        key = uuid4().hex
        future: asyncio.Future[Object] = asyncio.get_running_loop().create_future()
        self._pending[key] = future
        try:
            async with asyncio.timeout(timeout):
                await send(key)
                return await future
        finally:
            self._pending.pop(key, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()

    def resolve(self, key: str, reply: Object) -> bool:
        future = self._pending.get(key)
        if future is None or future.done():
            return False
        future.set_result(reply)
        return True

    def disconnect(self) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(ConnectionError("MQTT session ended"))
        self._pending.clear()
