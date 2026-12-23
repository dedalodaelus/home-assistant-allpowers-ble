"""Independent fake AP S700 V2.0 with spontaneous status notifications."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from tests.ha_stubs import FakeCharacteristic, FakeClient


def _xor(frame: bytes) -> int:
    value = 0
    for byte in frame:
        value ^= byte
    return value


def status_frame(
    *, flags: int = 0x09, battery: int = 71, remaining_minutes: int = 11649
) -> bytes:
    """Build an independent literal-shape status notification for the fixture."""
    payload = bytes((flags, battery, 0, 0, 0, 0)) + remaining_minutes.to_bytes(2, "big")
    body = bytes.fromhex("a565b100010801") + payload
    return body + bytes((_xor(body),))


class S700Station(FakeClient):
    """Reject every non-output command and push current status on subscription."""

    def __init__(
        self,
        *,
        flags: int = 0x09,
        emit_initial_status: bool = True,
        apply_outputs: bool = True,
    ) -> None:
        super().__init__()
        self.status_flags = flags
        self.emit_initial_status = emit_initial_status
        self.apply_outputs = apply_outputs
        self.notify_started = asyncio.Event()

    async def start_notify(
        self,
        characteristic: object,
        callback: Callable[..., None],
    ) -> None:
        await super().start_notify(characteristic, callback)
        self.notify_started.set()
        if self.emit_initial_status:
            callback(characteristic, bytearray(status_frame(flags=self.status_flags)))

    def emit_status(self, flags: int | None = None) -> None:
        """Push a spontaneous status notification through the active callback."""
        if self.notification_callback is None:
            raise AssertionError("status emitted before subscription")
        if flags is not None:
            self.status_flags = flags
        self.notification_callback(
            FakeCharacteristic(), bytearray(status_frame(flags=self.status_flags))
        )

    async def write_gatt_char(
        self, characteristic: object, data: bytes, *, response: bool
    ) -> None:
        del response
        frame = bytes(data)
        if (
            len(frame) != 9
            or frame[:7] != bytes.fromhex("a56500b1010100")
            or _xor(frame) != 0
            or not frame[7] & 0x10
            or frame[7] & ~0x3B
        ):
            raise AssertionError(f"unexpected S700 command: {frame.hex(' ')}")
        self.writes.append(frame)
        if self.apply_outputs:
            flags = frame[7]
            self.status_flags = (
                0x08
                | (flags & 0x03)
                | (0x10 if flags & 0x20 else 0)
                | (0x04 if flags & 0x08 else 0)
            )
            if self.notification_callback is None:
                raise AssertionError("output command arrived before subscription")
            self.notification_callback(
                characteristic,
                bytearray(status_frame(flags=self.status_flags)),
            )
