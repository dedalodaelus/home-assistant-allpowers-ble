"""Independent R600 station simulator driven only by received wire bytes."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from tests.ha_stubs import FakeCharacteristic, FakeClient

OUTPUT_LIGHT_MASK = 0x20
STATUS_LIGHT_MASK = 0x10


def _xor(frame: bytes) -> int:
    value = 0
    for byte in frame:
        value ^= byte
    return value


def _frame(command: int, payload: bytes) -> bytes:
    body = bytes((0xA5, 0x65, 0, 0, 0, len(payload), command)) + payload
    return body + bytes((_xor(body),))


class R600Station(FakeClient):
    """Apply, delay, contradict, or drop R600 command effects independently."""

    def __init__(
        self,
        *,
        output_flags: int = 0x01,
        settings_flags: int = 0xA3,
        eco_timeout: int = 4,
        apply_commands: bool = True,
        respond_to_poll: bool = True,
        fail_after_receive: bool = False,
        notify_during_write: bool = False,
        disconnect_after_write: bool = False,
    ) -> None:
        super().__init__()
        self.output_flags = output_flags
        self.settings_flags = settings_flags
        self.eco_timeout = eco_timeout
        self.apply_commands = apply_commands
        self.respond_to_poll = respond_to_poll
        self.fail_after_receive = fail_after_receive
        self.notify_during_write = notify_during_write
        self.disconnect_after_write = disconnect_after_write
        self.write_gate: asyncio.Event | None = None
        self.notify_started = asyncio.Event()
        self.command_received = asyncio.Event()
        self.received_commands: list[bytes] = []

    async def start_notify(
        self, characteristic: object, callback: Callable[..., None]
    ) -> None:
        await super().start_notify(characteristic, callback)
        self.notify_started.set()
        self.emit_settings()
        self.emit_status()

    def emit_status(self, flags: int | None = None) -> None:
        """Publish one independently encoded status notification."""
        if flags is not None:
            self.output_flags = flags
        self._emit(_frame(0x01, bytes((self.output_flags, 73, 1, 44, 0, 150, 0, 120))))

    def emit_settings(
        self, flags: int | None = None, eco_timeout: int | None = None
    ) -> None:
        """Publish one independently encoded settings notification."""
        if flags is not None:
            self.settings_flags = flags
        if eco_timeout is not None:
            self.eco_timeout = eco_timeout
        self._emit(
            _frame(0x03, bytes((self.settings_flags, self.eco_timeout, 0, 0, 3, 0x34)))
        )

    def _emit(self, frame: bytes) -> None:
        if self.notification_callback is None:
            raise AssertionError("notification sent before subscription")
        self.notification_callback(FakeCharacteristic(), bytearray(frame))

    async def write_gatt_char(
        self, characteristic: object, data: bytes, *, response: bool
    ) -> None:
        frame = bytes(data)
        if frame.startswith(bytes.fromhex("a565b1000106")):
            await super().write_gatt_char(characteristic, frame, response=response)
            if self.respond_to_poll:
                self.emit_settings()
                self.emit_status()
            return
        if _xor(frame) != 0:
            raise AssertionError("station received a frame with invalid XOR")
        if frame[:5] != bytes.fromhex("a56500b101"):
            raise AssertionError(f"unknown R600 frame: {frame.hex()}")
        self.received_commands.append(frame)
        self.command_received.set()
        await super().write_gatt_char(characteristic, frame, response=response)
        if self.disconnect_after_write:
            self.is_connected = False
        if self.notify_during_write:
            self._apply_command(frame)
        if self.write_gate is not None:
            await self.write_gate.wait()
        if self.fail_after_receive:
            raise OSError("simulated failure after frame receipt")
        if not self.notify_during_write:
            self._apply_command(frame)

    def _apply_command(self, frame: bytes) -> None:
        """Apply one recognized received command and publish resulting state."""
        if not self.apply_commands:
            return
        if len(frame) == 9 and frame[5:7] == b"\x01\x00":
            command_flags = frame[7]
            self.output_flags = (command_flags & ~OUTPUT_LIGHT_MASK) | (
                STATUS_LIGHT_MASK if command_flags & OUTPUT_LIGHT_MASK else 0
            )
            self.emit_status()
        elif len(frame) == 10 and frame[5:7] == b"\x02\x02":
            self.settings_flags = frame[7]
            self.eco_timeout = frame[8]
            self.emit_settings()
        else:
            raise AssertionError(f"unknown R600 command: {frame.hex()}")
