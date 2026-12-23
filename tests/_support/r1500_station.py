"""Independent, minimal AP R1500 LITE output station for client tests."""

from __future__ import annotations

from tests.ha_stubs import FakeClient


def _xor(frame: bytes) -> int:
    value = 0
    for byte in frame:
        value ^= byte
    return value


class R1500Station(FakeClient):
    """Accept only XOR-valid AC/DC output frames and own the output bitmap."""

    def __init__(self, outputs: int = 0x20, *, apply_outputs: bool = True) -> None:
        super().__init__()
        self.outputs = outputs
        self.apply_outputs = apply_outputs

    async def write_gatt_char(
        self, characteristic: object, data: bytes, *, response: bool
    ) -> None:
        del characteristic, response
        frame = bytes(data)
        if (
            len(frame) != 9
            or frame[:7] != bytes((0xA5, 0x65, 0, 0xB1, 1, 1, 0))
            or _xor(frame) != 0
        ):
            raise AssertionError(f"unexpected R1500 command: {frame.hex(' ')}")
        self.writes.append(frame)
        if self.apply_outputs:
            self.outputs = frame[7]
