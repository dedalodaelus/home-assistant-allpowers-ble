"""Passive AP S700 V2.0 status acquisition and lifecycle contracts."""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import cast

import pytest
from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic

from custom_components.allpowers_ble.device_client import acquisition, probe
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import StateUnavailableError
from tests._client_runtime.support import (
    Services,
    connect_client_with_fake_transport,
    make_client,
)
from tests._support.s700_station import S700Station
from tests.ha_stubs import FakeCharacteristic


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
    with pytest.raises(StateUnavailableError, match="passive telemetry"):
        await client.async_request_status()
    client._schedule_status_refresh()
    assert station.writes == []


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
