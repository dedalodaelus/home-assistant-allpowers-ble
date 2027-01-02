"""Passive AP S700 V2.0 status acquisition and lifecycle contracts."""

from __future__ import annotations

import asyncio
import logging
from time import monotonic
from types import SimpleNamespace
from typing import cast

import pytest
from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic

from custom_components.allpowers_ble.device_client import (
    acquisition,
    maintenance,
    probe,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import StateUnavailableError
from custom_components.allpowers_ble import client as client_module
from tests._client_runtime.support import (
    Services,
    connect_client_with_fake_transport,
    make_client,
)
from tests._support.s700_station import S700Station, status_frame
from tests.ha_stubs import FakeCharacteristic, FakeClient, FakeDevice
from tests.helpers import FakeHass


class _RecordingS700Station(S700Station):
    """Record any received frame before the station validates its bytes."""

    def __init__(self, *, emit_initial_status: bool) -> None:
        super().__init__(emit_initial_status=emit_initial_status)
        self.received_frames: list[bytes] = []

    async def write_gatt_char(
        self, characteristic: object, data: bytes, *, response: bool
    ) -> None:
        self.received_frames.append(bytes(data))
        await super().write_gatt_char(characteristic, data, response=response)


@pytest.mark.asyncio
async def test_s700_connection_and_manual_refresh_send_no_status_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(name="AP S700 V2.0")
    station = S700Station()
    clock = [1.0]
    await connect_client_with_fake_transport(client, station, monkeypatch, clock)

    assert station.writes == []
    assert client.snapshot().status is not None
    assert client._last_status_request_monotonic is None
    with pytest.raises(StateUnavailableError, match="passive telemetry") as error:
        await client.async_request_status()
    assert error.value.reason == "unsupported_capability"
    client._schedule_status_refresh()
    assert station.writes == []


@pytest.mark.asyncio
async def test_s700_runtime_reconnects_silence_and_recovers_from_push(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="custom_components.allpowers_ble.client")
    client = make_client(
        name="AP S700 V2.0",
        options=ConnectionOptions(
            status_interval=0.1,
            stale_timeout=0.4,
            watchdog_timeout=0.8,
            reconnect_max_delay=0.1,
            experimental_ac_output_scope="ap-s700-v2.0/hw-unreported/fw-unreported/v1",
        ),
    )
    stations = [
        S700Station(flags=0x08, apply_outputs=False),
        S700Station(flags=0x08, emit_initial_status=False, apply_outputs=False),
    ]
    for station in stations:
        station.services = Services()
    connections: list[S700Station] = []

    async def establish(*args: object, **kwargs: object) -> S700Station:
        del args, kwargs
        station = stations[min(len(connections), 1)]
        connections.append(station)
        return station

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    try:
        await client.async_start()
        await asyncio.wait_for(stations[0].notify_started.wait(), timeout=5)
        await client.async_wait_ready(timeout=5)
        assert stations[0].writes == []

        # Leave an acknowledged control pending as silence forces a reconnect.
        output_task = asyncio.create_task(client.async_set_ac(True))
        async with asyncio.timeout(5):
            while not stations[0].writes:
                await asyncio.sleep(0)
        assert len(stations[0].writes) == 1

        first_generation = client._active_session_generation
        assert first_generation is not None
        assert stations[0].notification_callback is not None
        malformed_before = client.snapshot().statistics.parser_discards
        stations[0].notification_callback(
            cast(BleakGATTCharacteristic, FakeCharacteristic()), bytearray(b"bad")
        )
        assert client.snapshot().statistics.parser_discards > malformed_before

        # With no further notifications, the production watchdog reconnects.
        await asyncio.wait_for(stations[1].notify_started.wait(), timeout=5)
        assert len(connections) == 2
        assert client._active_session_generation != first_generation
        assert len(stations[0].writes) == 1
        assert stations[1].writes == []
        assert client._pending_output_transaction is None
        await asyncio.gather(output_task, return_exceptions=True)

        with pytest.raises(TimeoutError):
            await client.async_wait_ready(timeout=0.01)
        assert client._last_error == "TimeoutError: first_telemetry"

        client._runtime_failure_count = 1
        stations[1].emit_status(flags=0x0B)
        await client.async_wait_ready(timeout=5)
        status = client.snapshot().status
        assert status is not None
        assert status.ac_enabled
        generation = client._active_session_generation
        assert generation is not None
        async with asyncio.timeout(5):
            while client._passive_health_marker != (generation, 1):
                await asyncio.sleep(0.01)
        stations[1].emit_status(flags=0x0B)
        await asyncio.wait_for(client._functional_health_event.wait(), timeout=5)
        assert client._functional_recovery_count == 1
        assert (
            "ALLPOWERS BLE runtime passed functional maintenance check" in caplog.text
        )
        assert len(stations[0].writes) == 1
        assert stations[1].writes == []
    finally:
        await client.async_stop()


@pytest.mark.asyncio
async def test_s700_probe_waits_for_push_without_writing() -> None:
    station = S700Station()
    services = Services()
    result = await probe._read_probe_result(
        cast(BleakClient, station),
        slot=None,
        generation=1,
        normalized_address="AA:BB:CC:DD:EE:FF",
        advertised_name="AP S700 V2.0",
        deadline=monotonic() + 1,
        support_profile="ap-s700-v2.0-evidence",
        passive_telemetry=True,
        progress=probe._ProbeProgress(),
        get_characteristics=lambda _client: (
            cast(BleakGATTCharacteristic, services.notify),
            cast(BleakGATTCharacteristic, services.write),
        ),
        select_write_mode=lambda _characteristic: False,
        status_request_encoder=lambda: bytes.fromhex("a565b100010601000000000000"),
    )

    assert result.status.battery_percent == 71
    assert result.model_support.model == "S700 V2.0"
    assert station.writes == []


@pytest.mark.asyncio
async def test_s700_silent_probe_times_out_without_a_write() -> None:
    station = S700Station(emit_initial_status=False)
    services = Services()
    with pytest.raises(probe.ProbeStatusTimeoutError):
        await probe._read_probe_result(
            cast(BleakClient, station),
            slot=None,
            generation=1,
            normalized_address="AA:BB:CC:DD:EE:FF",
            advertised_name="AP S700 V2.0",
            deadline=monotonic() + 0.01,
            support_profile="ap-s700-v2.0-evidence",
            passive_telemetry=True,
            progress=probe._ProbeProgress(),
            get_characteristics=lambda _client: (
                cast(BleakGATTCharacteristic, services.notify),
                cast(BleakGATTCharacteristic, services.write),
            ),
            select_write_mode=lambda _characteristic: False,
            status_request_encoder=lambda: bytes.fromhex("a565b100010601000000000000"),
        )
    assert station.writes == []


@pytest.mark.asyncio
async def test_known_passive_probe_skips_request_for_generic_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = _RecordingS700Station(emit_initial_status=True)
    station.services = Services()

    async def establish(*args: object, **kwargs: object) -> _RecordingS700Station:
        del args, kwargs
        return station

    monkeypatch.setattr(client_module, "establish_connection", establish)
    result = await client_module.async_probe_device(
        FakeHass(),  # type: ignore[arg-type]
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS",
        known_passive=True,
        timeout=1,
    )

    assert result.status.battery_percent == 71
    assert station.received_frames == []


@pytest.mark.asyncio
async def test_known_passive_silent_probe_times_out_without_received_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = _RecordingS700Station(emit_initial_status=False)
    station.services = Services()

    async def establish(*args: object, **kwargs: object) -> _RecordingS700Station:
        del args, kwargs
        return station

    monkeypatch.setattr(client_module, "establish_connection", establish)
    with pytest.raises(client_module.ProbeStatusTimeoutError):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS",
            known_passive=True,
            timeout=0.01,
        )

    assert station.received_frames == []


@pytest.mark.asyncio
async def test_passive_hint_suppresses_runtime_polling_without_write_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(
        name="ALLPOWERS",
        options=ConnectionOptions(
            settings_keepalive=True,
            experimental_ac_output_scope=(
                "ap-s700-v2.0/hw-unreported/fw-unreported/v1"
            ),
        ),
    )
    client._device_identity = ""
    client._passive_hint = True
    station = S700Station()
    await connect_client_with_fake_transport(client, station, monkeypatch, [1.0])

    assert acquisition.uses_passive_status(client)
    assert client._device_identity == ""
    assert client._passive_hint
    assert station.writes == []
    with pytest.raises(StateUnavailableError):
        await client.async_request_status()
    with pytest.raises(StateUnavailableError):
        await client.async_set_ac(True)
    client._schedule_status_refresh()

    async def stop_after_one_wait(_timeout: float | None) -> None:
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_one_wait)
    await client._maintenance_loop()
    assert station.writes == []


@pytest.mark.asyncio
async def test_s700_maintenance_has_bounded_wait_and_ignores_keepalive_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(
        name="AP S700 V2.0",
        options=ConnectionOptions(settings_keepalive=True),
    )
    station = S700Station()
    clock = [1.0]
    await connect_client_with_fake_transport(client, station, monkeypatch, clock)
    waits: list[float | None] = []

    async def stop_after_one_wait(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_one_wait)
    await client._maintenance_loop()

    assert station.writes == []
    assert client._settings_keepalive_authorization_pending() is False
    assert client._settings_keepalive_deadline(clock[0]) is None
    assert len(waits) == 1
    assert waits[0] is not None and waits[0] > 0
    next_deadline = client._next_maintenance_deadline(clock[0])
    assert next_deadline is not None
    assert next_deadline > clock[0]


@pytest.mark.asyncio
async def test_passive_health_requires_a_later_fresh_notification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(name="AP S700 V2.0")
    station = S700Station()
    clock = [1.0]
    await connect_client_with_fake_transport(client, station, monkeypatch, clock)
    client._ready_event.set()
    client._connection_task = asyncio.create_task(asyncio.sleep(60))
    client._maintenance_task = asyncio.create_task(asyncio.sleep(60))
    client._runtime_failure_count = 2
    client._session_status_notification_count = 1

    acquisition.record_passive_maintenance_cycle(client)
    assert client._functional_recovery_count == 0
    acquisition.record_passive_maintenance_cycle(client)
    assert client._functional_recovery_count == 0
    client._session_status_notification_count += 1
    acquisition.record_passive_maintenance_cycle(client)

    assert client._functional_recovery_count == 1
    assert client._runtime_failure_count == 0
    assert client._functional_health_event.is_set()
    client._connection_task.cancel()
    client._maintenance_task.cancel()
    await asyncio.gather(
        client._connection_task, client._maintenance_task, return_exceptions=True
    )


@pytest.mark.asyncio
async def test_stale_passive_status_clears_health_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(name="AP S700 V2.0")
    station = S700Station()
    clock = [1.0]
    await connect_client_with_fake_transport(client, station, monkeypatch, clock)
    generation = client._active_session_generation
    assert generation is not None
    client._passive_health_marker = (generation, 1)
    clock[0] += client._options.stale_timeout + 1

    acquisition.record_passive_maintenance_cycle(client)

    assert client._passive_health_marker is None


@pytest.mark.asyncio
async def test_passive_identity_conflict_recovers_after_valid_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(name="AP S700 V2.0")
    station = S700Station(emit_initial_status=False)
    clock = [1.0]
    await connect_client_with_fake_transport(client, station, monkeypatch, clock)
    client._identity_conflicted = True
    client._observe_model_identity("AP S700 V2.0")
    assert client._identity_conflicted
    assert client._pending_model_identity == "S700 V2.0"

    assert station.notification_callback is not None
    station.notification_callback(
        cast(BleakGATTCharacteristic, FakeCharacteristic()),
        bytearray(bytes.fromhex("a565b1000108010947000000002d819b")),
    )

    assert not client._identity_conflicted


async def _wait_for_station_notifications(station: FakeClient) -> None:
    async with asyncio.timeout(5):
        while station.notification_callback is None:
            await asyncio.sleep(0.01)


def _push_status(station: FakeClient, *, flags: int = 0x09) -> None:
    if station.notification_callback is None:
        raise AssertionError("status emitted before subscription")
    station.notification_callback(
        FakeCharacteristic(), bytearray(status_frame(flags=flags))
    )


@pytest.mark.asyncio
async def test_stored_s700_stays_passive_during_active_model_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(
        name="AP S700 V2.0",
        options=ConnectionOptions(
            status_interval=0.1,
            stale_timeout=0.4,
            watchdog_timeout=0.8,
            reconnect_max_delay=0.1,
        ),
    )
    station = FakeClient()
    station.services = Services()
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    async def establish(*args: object, **kwargs: object) -> FakeClient:
        del args, kwargs
        return station

    monkeypatch.setattr(client_module, "establish_connection", establish)
    try:
        await client.async_start()
        await _wait_for_station_notifications(station)
        _push_status(station)
        await client.async_wait_ready(timeout=5)

        client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-55))
        assert client._identity_conflicted
        assert client._pending_model_identity == "R600"
        assert acquisition.uses_passive_status(client)

        for _ in range(4):
            await asyncio.sleep(client.options.status_interval)
            _push_status(station)
        assert station.writes == []
    finally:
        await client.async_stop()


@pytest.mark.asyncio
async def test_s700_advertisement_keeps_reconnect_passive_without_new_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(
        name="ALLPOWERS R600",
        options=ConnectionOptions(
            status_interval=0.1,
            stale_timeout=0.4,
            watchdog_timeout=0.8,
            reconnect_max_delay=0.1,
        ),
    )
    stations = [FakeClient(), FakeClient()]
    for station in stations:
        station.services = Services()
    connections: list[FakeClient] = []

    async def establish(*args: object, **kwargs: object) -> FakeClient:
        del args, kwargs
        station = stations[min(len(connections), 1)]
        connections.append(station)
        return station

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    try:
        await client.async_start()
        await _wait_for_station_notifications(stations[0])
        assert stations[0].writes == [bytes.fromhex("a565b1000106010000000000")]
        _push_status(stations[0])
        await client.async_wait_ready(timeout=5)

        client.update_advertisement(SimpleNamespace(name="AP S700 V2.0", rssi=-55))
        assert client._identity_conflicted
        assert client._pending_model_identity == "S700 V2.0"
        assert client._passive_hint
        assert acquisition.uses_passive_status(client)
        _push_status(stations[0])

        await stations[0].disconnect()
        client._disconnected_callback(cast(BleakClient, stations[0]))
        await _wait_for_station_notifications(stations[1])
        assert len(connections) == 2
        assert client._passive_hint
        assert acquisition.uses_passive_status(client)

        _push_status(stations[1])
        await client.async_wait_ready(timeout=5)
        await asyncio.sleep(client.options.status_interval * 2)
        assert stations[1].writes == []
    finally:
        await client.async_stop()


@pytest.mark.asyncio
async def test_s700_identity_conflict_switches_to_passive_status_acquisition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(
        name="ALLPOWERS R600",
        options=ConnectionOptions(
            status_interval=0.1,
            stale_timeout=0.4,
            watchdog_timeout=0.8,
            reconnect_max_delay=0.1,
        ),
    )
    station = FakeClient()
    clock = [1.0]
    await connect_client_with_fake_transport(client, station, monkeypatch, clock)
    assert station.writes == [bytes.fromhex("a565b1000106010000000000")]

    client._observe_model_identity("AP S700 V2.0")
    assert client._identity_conflicted
    assert client._pending_model_identity == "S700 V2.0"
    assert acquisition.uses_passive_status(client)

    action_taken, poll_id = await maintenance._handle_due_status_poll(
        client,
        now=clock[0] + client._options.status_interval + 1,
        action_taken=False,
        maintenance_poll_id=None,
    )

    assert action_taken is False
    assert poll_id is None
    assert station.writes == [bytes.fromhex("a565b1000106010000000000")]
