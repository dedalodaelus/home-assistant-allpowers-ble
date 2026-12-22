"""Production-client transaction tests against an independent R600 station model."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import pytest

from custom_components.allpowers_ble.client import AllpowersBLEClient, NotConnectedError
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import StateUnavailableError, WorkMode
from tests._support.bleak_types import (
    require_bleak_characteristic,
    require_bleak_client,
)
from tests.ha_stubs import FakeBleakError, FakeCharacteristic, FakeClient
from tests.helpers import FakeHass, settings, status

CommandGroup = Literal["output", "settings"]


@dataclass(frozen=True)
class StationState:
    """Device-side values, independent of the client's decoded snapshots."""

    output_bits: int = 0x20
    setting_bits: int = 0xA0
    eco_timeout: int = 2


@dataclass(frozen=True)
class CommandOutcome:
    """One scripted station decision for the next command."""

    apply: bool = True
    confirm: bool = True
    fail_after_send: bool = False
    fail_bleak_after_send: bool = False
    disconnect_after_send: bool = False


class StationClient(AllpowersBLEClient):
    """Client with deterministic test seams for station transaction scenarios."""

    test_clock: Callable[[], float] | None = None

    def _schedule_status_refresh(self) -> None:
        """Keep this transaction test independent of delayed runtime polling."""

    def _loop_time(self) -> float:
        if self.test_clock is not None:
            return self.test_clock()
        return super()._loop_time()


def _xor(data: bytes) -> int:
    """Independent test-side checksum oracle."""
    value = 0
    for byte in data:
        value ^= byte
    return value


def _notification(command: int, payload: bytes) -> bytes:
    """Encode a station notification with the test-side XOR oracle."""
    frame = bytes((0xA5, 0x65, 0, 0, 0, len(payload), command)) + payload
    return frame + bytes((_xor(frame),))


class StatefulStation(FakeClient):
    """A minimal R600 peer that consumes actual writes and owns its state."""

    def __init__(self) -> None:
        super().__init__()
        self.state = StationState()
        self.outcomes: deque[CommandOutcome] = deque()
        self.command_vectors: list[bytes] = []

    def _apply_command(self, data: bytes) -> CommandGroup:
        """Validate and independently interpret the supported command vectors."""
        assert _xor(data) == 0, "client emitted an invalid XOR command vector"
        if data[:7] == bytes((0xA5, 0x65, 0, 0xB1, 1, 1, 0)):
            assert len(data) == 9
            self.command_vectors.append(data)
            return "output"
        if data[:7] == bytes((0xA5, 0x65, 0, 0xB1, 1, 2, 2)):
            assert len(data) == 10
            self.command_vectors.append(data)
            return "settings"
        raise AssertionError(f"unexpected GATT command: {data.hex(' ')}")

    def _apply(self, data: bytes, kind: CommandGroup) -> None:
        if kind == "output":
            # The golden bitmap uses DC=0x01, AC=0x02, light=0x20.
            self.state = StationState(
                output_bits=data[7],
                setting_bits=self.state.setting_bits,
                eco_timeout=self.state.eco_timeout,
            )
            return

        # Replace documented ECO/mode/car bits and retain all other bits.
        known_mask = 0x17
        self.state = StationState(
            output_bits=self.state.output_bits,
            setting_bits=(self.state.setting_bits & ~known_mask)
            | (data[7] & known_mask),
            eco_timeout=data[8],
        )

    def _status_frame(self) -> bytes:
        bits = self.state.output_bits
        status_flags = (bits & 0x03) | ((bits & 0x20) >> 1)
        payload = bytes((status_flags, 73, 1, 44, 0, 150, 0, 120))
        return _notification(0x01, payload)

    def _settings_frame(self) -> bytes:
        return _notification(
            0x03,
            bytes((self.state.setting_bits, self.state.eco_timeout, 0, 0, 3, 0x34)),
        )

    def publish(
        self,
        kind: CommandGroup,
        *,
        callback: Callable[..., None] | None = None,
    ) -> None:
        """Deliver a current device-state notification through GATT callback."""
        receiver = callback or self.notification_callback
        assert receiver is not None
        frame = self._status_frame() if kind == "output" else self._settings_frame()
        receiver(FakeCharacteristic(), bytearray(frame))

    async def write_gatt_char(
        self,
        characteristic: object,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        del characteristic
        kind = self._apply_command(bytes(data))
        outcome = self.outcomes.popleft() if self.outcomes else CommandOutcome()
        # The peer may have received and applied bytes even if the transport
        # reports failure. Keep the write visible as an ambiguous transmission.
        self.writes.append(bytes(data))
        self.write_responses.append(response)
        if outcome.apply:
            self._apply(bytes(data), kind)
        if outcome.confirm:
            self.publish(kind)
        if outcome.disconnect_after_send:
            self.is_connected = False
        if outcome.fail_after_send:
            raise RuntimeError("scripted ambiguous GATT write failure")
        if outcome.fail_bleak_after_send:
            raise FakeBleakError("scripted BLE write failure")


def _attach_station(
    client: StationClient,
    station: StatefulStation,
    generation: int,
) -> None:
    transport = require_bleak_client(station)
    client._client = transport
    client._write_characteristic = require_bleak_characteristic(FakeCharacteristic())
    client._connected = True
    client._active_session_generation = generation
    client._session_generation_counter = generation
    client._disconnect_event.clear()
    station.is_connected = True
    station.notification_callback = client._make_notification_handler(
        generation, transport
    )


async def _write_first_command(
    client: AllpowersBLEClient,
    group: CommandGroup,
) -> None:
    if group == "output":
        await client.async_set_ac(True)
    else:
        await client.async_set_eco(True)


async def _write_dependent_command(
    client: AllpowersBLEClient,
    group: CommandGroup,
) -> None:
    if group == "output":
        await client.async_set_dc(True)
    else:
        await client.async_set_work_mode(WorkMode.FAST)


def _connected_pair(
    *, settings_keepalive: bool = False, device_name: str = "ALLPOWERS R600"
) -> tuple[StationClient, StatefulStation]:
    station = StatefulStation()
    # FakeHass supplies the small config-entry interface exercised in this setup.
    client = StationClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="AA:BB:CC:DD:EE:FF",
        advertised_name=device_name,
        device_identity=device_name,
        options=ConnectionOptions(settings_keepalive=settings_keepalive),
    )
    now = asyncio.get_running_loop().time()
    _attach_station(client, station, generation=1)
    client._status = status(
        dc_enabled=False,
        ac_enabled=False,
        light_enabled=True,
        raw_flags=0x10,
    )
    client._status_monotonic = now
    client._settings = settings(
        eco_enabled=False,
        work_mode=WorkMode.MUTE,
        eco_timeout_hours=2,
        raw_flags=0xA0,
    )
    client._settings_monotonic = now
    return client, station


@pytest.mark.asyncio
@pytest.mark.parametrize("device_name", ["ALLPOWERS R600", "VOLIX P1800"])
async def test_station_applies_output_and_settings_sequences_from_wire_bytes(
    device_name: str,
) -> None:
    client, station = _connected_pair(device_name=device_name, settings_keepalive=True)

    await client.async_set_ac(True)
    assert station.command_vectors == [bytes.fromhex("a5 65 00 b1 01 01 00 22 53")]
    assert station.state.output_bits == 0x22
    snapshot = client.snapshot()
    assert snapshot.status is not None
    assert snapshot.status.ac_enabled is True

    await client.async_set_dc(True)
    assert station.command_vectors[-1] == bytes.fromhex("a5 65 00 b1 01 01 00 23 52")
    assert station.state.output_bits == 0x23
    snapshot = client.snapshot()
    assert snapshot.status is not None
    assert snapshot.status.dc_enabled is True
    assert snapshot.status.light_enabled is True

    await client.async_set_eco(True)
    assert station.command_vectors[-1] == bytes.fromhex("a5 65 00 b1 01 02 02 a1 02 d3")
    assert station.state.setting_bits == 0xA1
    snapshot = client.snapshot()
    assert snapshot.settings is not None
    assert snapshot.settings.raw_flags == 0xA1

    await client.async_set_work_mode(WorkMode.FAST)
    assert station.command_vectors[-1] == bytes.fromhex("a5 65 00 b1 01 02 02 a5 02 d7")
    assert station.state.setting_bits == 0xA5
    snapshot = client.snapshot()
    assert snapshot.settings is not None
    assert snapshot.settings.raw_flags == 0xA5

    await client.async_send_settings_keepalive()
    assert station.command_vectors[-1] == bytes.fromhex("a5 65 00 b1 01 02 02 a5 02 d7")
    assert station.state.setting_bits == 0xA5


@pytest.mark.asyncio
@pytest.mark.parametrize("device_name", ["ALLPOWERS R600", "VOLIX P1800"])
async def test_notifications_with_unsafe_values_block_each_write_group_until_recovery(
    device_name: str,
) -> None:
    client, station = _connected_pair(device_name=device_name, settings_keepalive=True)
    receiver = station.notification_callback
    assert receiver is not None

    receiver(
        FakeCharacteristic(),
        bytearray(_notification(0x01, bytes((0x14, 73, 1, 44, 0, 150, 0, 120)))),
    )
    with pytest.raises(StateUnavailableError, match="unknown flag bits"):
        await client.async_set_ac(True)
    assert station.writes == []

    receiver(
        FakeCharacteristic(),
        bytearray(_notification(0x03, bytes((0xA6, 9, 0, 0, 3, 0x34)))),
    )
    with pytest.raises(StateUnavailableError, match="reserved work mode"):
        await client.async_set_eco(True)
    with pytest.raises(StateUnavailableError, match="reserved work mode"):
        await client.async_send_settings_keepalive()
    assert station.writes == []

    receiver(
        FakeCharacteristic(),
        bytearray(_notification(0x03, bytes((0xA0, 9, 0, 0, 3, 0x34)))),
    )
    with pytest.raises(StateUnavailableError, match="unsupported ECO timeout"):
        await client.async_set_eco(True)
    with pytest.raises(StateUnavailableError, match="unsupported ECO timeout"):
        await client.async_send_settings_keepalive()
    assert station.writes == []

    station.publish("output")
    station.publish("settings")
    await client.async_set_ac(True)
    await client.async_set_eco(True)
    await client.async_send_settings_keepalive()
    assert station.command_vectors == [
        bytes.fromhex("a5 65 00 b1 01 01 00 22 53"),
        bytes.fromhex("a5 65 00 b1 01 02 02 a1 02 d3"),
        bytes.fromhex("a5 65 00 b1 01 02 02 a1 02 d3"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_ignored_command_cannot_authorize_dependent_write(
    group: CommandGroup,
) -> None:
    client, station = _connected_pair()
    station.outcomes.append(CommandOutcome(apply=False, confirm=True))

    await _write_first_command(client, group)
    assert station.state.output_bits == 0x20
    assert station.state.setting_bits == 0xA0
    snapshot = client.snapshot()
    assert snapshot.status is not None
    assert snapshot.status.ac_enabled is False
    assert snapshot.settings is not None
    assert snapshot.settings.raw_flags == 0xA0
    with pytest.raises(StateUnavailableError, match="confirmation"):
        await _write_dependent_command(client, group)
    assert len(station.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_delayed_confirmation_allows_next_write_only_after_device_readback(
    group: CommandGroup,
) -> None:
    client, station = _connected_pair()
    station.outcomes.append(CommandOutcome(confirm=False))

    await _write_first_command(client, group)
    assert station.state.output_bits == (0x22 if group == "output" else 0x20)
    assert station.state.setting_bits == (0xA0 if group == "output" else 0xA1)
    snapshot = client.snapshot()
    assert snapshot.status is not None
    assert snapshot.status.ac_enabled is False
    assert snapshot.settings is not None
    assert snapshot.settings.raw_flags == 0xA0
    with pytest.raises(StateUnavailableError, match="confirmation"):
        await _write_dependent_command(client, group)
    assert len(station.writes) == 1

    station.publish(group)
    snapshot = client.snapshot()
    assert snapshot.status is not None
    assert snapshot.settings is not None
    assert snapshot.status.ac_enabled is (station.state.output_bits & 0x02 != 0)
    assert snapshot.settings.raw_flags == station.state.setting_bits
    await _write_dependent_command(client, group)
    assert len(station.writes) == 2
    if group == "output":
        assert station.state.output_bits == 0x23
        assert station.command_vectors[-1][7] == 0x23
    else:
        assert station.state.setting_bits == 0xA5
        assert station.command_vectors[-1][7] == 0xA5


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_timed_out_confirmation_blocks_dependent_writes_until_fresh_readback(
    group: CommandGroup,
) -> None:
    client, station = _connected_pair(settings_keepalive=group == "settings")
    now = [client._loop_time()]
    client.test_clock = lambda: now[0]
    station.publish("settings")
    station.outcomes.append(CommandOutcome(apply=False, confirm=False))

    await _write_first_command(client, group)
    pending = (
        client._pending_output_transaction
        if group == "output"
        else client._pending_settings_transaction
    )
    assert pending is not None
    assert client.snapshot().session_raw_hardware_version == 3

    # Keep contradictory, valid telemetry fresh when its confirmation deadline
    # expires. The command target differs from the station's unchanged state.
    now[0] = pending.confirm_deadline_monotonic - 0.1
    station.publish(group)
    snapshot = client.snapshot()
    snapshot_time = (
        snapshot.status_monotonic if group == "output" else snapshot.settings_monotonic
    )
    stale_timeout = (
        client._options.stale_timeout
        if group == "output"
        else client._options.settings_stale_timeout
    )
    assert snapshot_time is not None
    assert pending.confirm_deadline_monotonic + 0.1 - snapshot_time < stale_timeout
    assert snapshot.session_raw_hardware_version == 3
    version = client._status_version if group == "output" else client._settings_version
    assert (
        client._pending_output_transaction
        if group == "output"
        else client._pending_settings_transaction
    ) is pending

    now[0] = pending.confirm_deadline_monotonic + 0.1
    with pytest.raises(StateUnavailableError, match="timed out"):
        await _write_dependent_command(client, group)
    assert len(station.writes) == 1

    with pytest.raises(StateUnavailableError, match="ambiguous"):
        await _write_dependent_command(client, group)
    assert len(station.writes) == 1

    # A fresh packet for the other group cannot clear this group's barrier.
    station.publish("settings" if group == "output" else "output")
    assert client.snapshot().session_raw_hardware_version == 3
    assert (
        client._status_version if group == "output" else client._settings_version
    ) == version
    with pytest.raises(StateUnavailableError, match="ambiguous"):
        await _write_dependent_command(client, group)
    assert len(station.writes) == 1
    if group == "settings":
        with pytest.raises(StateUnavailableError, match="ambiguous"):
            await client.async_send_settings_keepalive()
        assert len(station.writes) == 1

    # A new readback for the affected group supplies the write base. The
    # independent peer retains the sibling output or undocumented settings bits.
    if group == "output":
        station.state = StationState(output_bits=0x22, setting_bits=0xA0)
    else:
        station.state = StationState(output_bits=0x20, setting_bits=0xA1)
    station.publish(group)
    snapshot = client.snapshot()
    assert snapshot.session_raw_hardware_version == 3
    if group == "output":
        assert snapshot.status is not None
        assert snapshot.status.ac_enabled is True
        assert snapshot.status.light_enabled is True
        expected = bytes.fromhex("a5 65 00 b1 01 01 00 23 52")
    else:
        assert snapshot.settings is not None
        assert snapshot.settings.raw_flags == 0xA1
        expected = bytes.fromhex("a5 65 00 b1 01 02 02 a5 02 d7")

    await _write_dependent_command(client, group)
    assert station.command_vectors == [
        bytes.fromhex(
            "a5 65 00 b1 01 01 00 22 53"
            if group == "output"
            else "a5 65 00 b1 01 02 02 a1 02 d3"
        ),
        expected,
    ]
    assert len(station.writes) == 2
    if group == "output":
        assert station.state.output_bits == 0x23
    else:
        assert station.state.setting_bits == 0xA5


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
@pytest.mark.parametrize("apply", [True, False])
async def test_ambiguous_post_send_failure_requires_fresh_readback_before_recovery(
    group: CommandGroup, apply: bool
) -> None:
    client, station = _connected_pair()
    station.outcomes.append(
        CommandOutcome(apply=apply, fail_after_send=True, confirm=False)
    )
    with pytest.raises(RuntimeError, match="ambiguous"):
        await _write_first_command(client, group)
    expected_output = (0x22 if apply else 0x20) if group == "output" else 0x20
    expected_settings = 0xA0 if group == "output" else (0xA1 if apply else 0xA0)
    assert station.state.output_bits == expected_output
    assert station.state.setting_bits == expected_settings
    assert station.writes[0][7] == (0x22 if group == "output" else 0xA1)

    with pytest.raises(StateUnavailableError):
        await _write_dependent_command(client, group)
    assert len(station.writes) == 1

    station.publish(group)
    snapshot = client.snapshot()
    assert snapshot.status is not None
    assert snapshot.settings is not None
    assert snapshot.status.ac_enabled is (expected_output & 0x02 != 0)
    assert snapshot.settings.raw_flags == expected_settings
    await _write_dependent_command(client, group)
    assert len(station.writes) == 2
    assert station.state.output_bits == (
        (0x23 if apply else 0x21) if group == "output" else 0x20
    )
    assert station.state.setting_bits == (
        0xA0 if group == "output" else (0xA5 if apply else 0xA4)
    )
    assert station.command_vectors[-1][7] == (
        (0x23 if apply else 0x21) if group == "output" else (0xA5 if apply else 0xA4)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_external_change_must_be_current_and_match_before_dependent_write(
    group: CommandGroup,
) -> None:
    client, station = _connected_pair()
    station.outcomes.append(CommandOutcome(apply=False, confirm=False))
    await _write_first_command(client, group)
    # A contradictory external update is valid device telemetry but does not
    # confirm the pending target or authorize a dependent transaction.
    station.state = StationState(output_bits=0x21, setting_bits=0xA2)
    station.publish(group)
    snapshot = client.snapshot()
    if group == "output":
        assert snapshot.status is not None
        assert snapshot.status.dc_enabled is True
        assert snapshot.status.ac_enabled is False
    else:
        assert snapshot.settings is not None
        assert snapshot.settings.raw_flags == 0xA2
    with pytest.raises(StateUnavailableError, match="confirmation"):
        await _write_dependent_command(client, group)
    assert len(station.writes) == 1
    assert station.state.output_bits == 0x21
    assert station.state.setting_bits == 0xA2

    # A later current-session readback happens to match the pending target.
    # It authorizes from observed state; it does not prove command causality.
    station.state = StationState(output_bits=0x22, setting_bits=0xA1)
    station.publish(group)
    snapshot = client.snapshot()
    if group == "output":
        assert snapshot.status is not None
        assert snapshot.status.ac_enabled is True
        assert snapshot.status.dc_enabled is False
    else:
        assert snapshot.settings is not None
        assert snapshot.settings.raw_flags == 0xA1
    await _write_dependent_command(client, group)
    assert len(station.writes) == 2
    assert station.state.output_bits == (0x23 if group == "output" else 0x22)
    assert station.state.setting_bits == (0xA1 if group == "output" else 0xA5)


@pytest.mark.asyncio
async def test_station_and_pending_transactions_are_isolated_between_clients() -> None:
    first, first_station = _connected_pair()
    second, second_station = _connected_pair()
    first_station.outcomes.append(CommandOutcome(apply=False, confirm=False))

    await first.async_set_ac(True)
    await second.async_set_dc(True)

    assert first_station.state.output_bits == 0x20
    assert first._pending_output_transaction is not None
    assert second_station.state.output_bits == 0x21
    second_snapshot = second.snapshot()
    assert second_snapshot.status is not None
    assert second_snapshot.status.dc_enabled is True
    assert second._pending_output_transaction is None
    with pytest.raises(StateUnavailableError, match="confirmation"):
        await first.async_set_dc(True)
    assert len(first_station.writes) == 1
    assert len(second_station.writes) == 1


@pytest.mark.asyncio
async def test_settings_keepalive_uses_station_readback_and_blocks_replay() -> None:
    client, station = _connected_pair(settings_keepalive=True)
    station.outcomes.append(CommandOutcome(confirm=False))

    await client.async_send_settings_keepalive()
    assert station.command_vectors == [bytes.fromhex("a5 65 00 b1 01 02 02 a0 02 d2")]
    assert station.state.setting_bits == 0xA0
    with pytest.raises(StateUnavailableError, match="confirmation"):
        await client.async_send_settings_keepalive()
    assert len(station.writes) == 1

    station.publish("settings")
    await client.async_send_settings_keepalive()
    assert len(station.writes) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_disconnect_after_possible_application_does_not_authorize_another_write(
    group: CommandGroup,
) -> None:
    client, station = _connected_pair()
    station.outcomes.append(CommandOutcome(confirm=False, disconnect_after_send=True))

    with pytest.raises(NotConnectedError):
        await _write_first_command(client, group)
    assert station.state.output_bits == (0x22 if group == "output" else 0x20)
    assert station.state.setting_bits == (0xA0 if group == "output" else 0xA1)
    with pytest.raises(StateUnavailableError):
        await _write_dependent_command(client, group)
    assert len(station.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_old_session_notification_cannot_confirm_pending_device_command(
    group: CommandGroup,
) -> None:
    client, station = _connected_pair()
    old_callback = station.notification_callback
    client._invalidate_runtime_session()
    generation = client._activate_session_generation()
    _attach_station(client, station, generation)
    station.publish("settings")
    station.publish(group)

    station.outcomes.append(CommandOutcome(confirm=False))
    await _write_first_command(client, group)
    pending = (
        client._pending_output_transaction
        if group == "output"
        else client._pending_settings_transaction
    )
    version = client._status_version if group == "output" else client._settings_version
    assert pending is not None

    assert pending.session_generation == generation
    observed = client.snapshot()
    station.state = StationState(output_bits=0x22, setting_bits=0xA1)
    station.publish(group, callback=old_callback)

    try:
        with pytest.raises(StateUnavailableError, match="confirmation"):
            await _write_dependent_command(client, group)
    finally:
        assert len(station.writes) == 1, (
            "old-generation telemetry authorized a dependent GATT write"
        )
    assert (
        client._status_version if group == "output" else client._settings_version
    ) == version
    assert (
        client._pending_output_transaction
        if group == "output"
        else client._pending_settings_transaction
    ) is pending
    assert client.snapshot().status == observed.status
    assert client.snapshot().settings == observed.settings
    station.publish(group)
    current = client.snapshot()
    assert current.status is not None
    assert current.settings is not None
    if group == "output":
        assert client._pending_output_transaction is None
        assert current.status.ac_enabled is True
    else:
        assert client._pending_settings_transaction is None
        assert current.settings.raw_flags == 0xA1
    await _write_dependent_command(client, group)
    assert len(station.writes) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_recognized_ble_failure_recovers_from_new_session_readback(
    group: CommandGroup,
) -> None:
    client, station = _connected_pair()
    station.outcomes.append(CommandOutcome(fail_bleak_after_send=True, confirm=False))
    with pytest.raises(FakeBleakError, match="BLE write failure"):
        await _write_first_command(client, group)
    assert client._disconnect_event.is_set()
    assert len(station.writes) == 1
    assert station.state.output_bits == (0x22 if group == "output" else 0x20)
    assert station.state.setting_bits == (0xA0 if group == "output" else 0xA1)
    with pytest.raises(StateUnavailableError):
        await _write_dependent_command(client, group)
    assert len(station.writes) == 1

    client._invalidate_runtime_session()
    generation = client._activate_session_generation()
    _attach_station(client, station, generation)
    station.publish("settings")
    station.publish(group)
    observed = client.snapshot()
    assert observed.status is not None
    assert observed.settings is not None
    if group == "output":
        assert observed.status.ac_enabled is True
        assert observed.status.dc_enabled is False
    else:
        assert observed.settings.raw_flags == 0xA1
    await _write_dependent_command(client, group)

    assert len(station.writes) == 2
    assert station.command_vectors[-1][7] == (0x23 if group == "output" else 0xA5)
