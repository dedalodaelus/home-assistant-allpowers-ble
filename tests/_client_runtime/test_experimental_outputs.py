"""Production write-boundary tests for the reviewed R1500 opt-in scope."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import StateUnavailableError
from tests._support.r1500_station import R1500Station
from tests.ha_stubs import FakeCharacteristic
from tests.helpers import FakeHass, settings, status

SCOPE = "ap-r1500-lite/hw-0.1/fw-0.6/v1"


class ExperimentalClient(AllpowersBLEClient):
    """Keep this direct write-boundary test free of delayed polling tasks."""

    def _schedule_status_refresh(self) -> None:
        return


def _connected_client(
    options: ConnectionOptions,
) -> tuple[AllpowersBLEClient, R1500Station]:
    station = R1500Station()
    client = ExperimentalClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="AP R1500 LITE",
        device_identity="AP R1500 LITE",
        options=options,
    )
    client._client = station  # type: ignore[assignment]
    client._write_characteristic = FakeCharacteristic()  # type: ignore[assignment]
    client._connected = True
    client._active_session_generation = 1
    client._disconnect_event.clear()
    now = client._loop_time()
    client._status = status(
        dc_enabled=False, ac_enabled=False, light_enabled=True, raw_flags=0x10
    )
    client._status_monotonic = now
    client._settings = settings(
        hardware_version="0.1",
        raw_hardware_version=0x01,
        firmware_version="0.6",
        raw_firmware_version=0x06,
    )
    client._settings_monotonic = now
    return client, station


@pytest.mark.asyncio
async def test_r1500_ac_requires_scope_consent_and_preserves_light() -> None:
    client, station = _connected_client(ConnectionOptions())

    with pytest.raises(StateUnavailableError):
        await client.async_set_ac(True)
    assert station.writes == []

    await client.async_apply_options(
        ConnectionOptions(experimental_ac_output_scope=SCOPE)
    )
    await client.async_set_ac(True)

    assert station.writes == [bytes.fromhex("a5 65 00 b1 01 01 00 22 53")]
    assert station.outputs == 0x22


@pytest.mark.asyncio
async def test_queued_ac_opt_out_blocks_write_at_serialized_boundary() -> None:
    client, station = _connected_client(
        ConnectionOptions(experimental_ac_output_scope=SCOPE)
    )
    await client._operation_lock.acquire()
    queued = asyncio.create_task(client.async_set_ac(True))
    await asyncio.sleep(0)
    await client.async_apply_options(ConnectionOptions())
    client._operation_lock.release()

    with pytest.raises(StateUnavailableError):
        await queued
    assert station.writes == []
    assert station.outputs == 0x20
