"""AP S300 remains read-only across revision and conflicting identity evidence."""

from __future__ import annotations

import pytest

from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.device_client.model_profiles import (
    FallbackProfile,
    ModelFeature,
)
from custom_components.allpowers_ble.protocol.models import WorkMode
from custom_components.allpowers_ble.protocol import StateUnavailableError
from tests._support.ap_s300_frames import INVALID_EVIDENCE, STATUS_ACTIVE, STATUS_IDLE
from tests._support.bleak_types import require_bleak_characteristic
from tests.ha_stubs import FakeCharacteristic
from tests.helpers import FakeHass, settings, status


class _RecordingTransport:
    def __init__(self) -> None:
        self.is_connected = True
        self.writes: list[bytes] = []


class _ReadOnlyClient(AllpowersBLEClient):
    def _schedule_status_refresh(self) -> None:
        return


def test_s300_status_decode_rejects_bad_frame_and_recovers_after_staleness() -> None:
    client = _ReadOnlyClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="AP S300 V2.0",
        device_identity="AP S300 V2.0",
        options=ConnectionOptions(),
    )
    client._connected = True
    client._client = _RecordingTransport()  # type: ignore[assignment]
    client._active_session_generation = 1
    client._disconnect_event.clear()

    characteristic = require_bleak_characteristic(FakeCharacteristic())
    client._notification_handler(characteristic, bytearray(STATUS_ACTIVE))
    active_status = client.snapshot().status
    assert active_status is not None
    assert active_status.battery_percent == 82
    assert client.diagnostic_summary().telemetry.status.state == "current_session_fresh"

    valid_status = client.snapshot().status
    errors_before = client.snapshot().statistics.protocol_errors
    client._notification_handler(
        characteristic, bytearray(INVALID_EVIDENCE["bad_checksum"])
    )
    assert client.snapshot().status == valid_status
    assert client.snapshot().statistics.protocol_errors > errors_before

    client._status_monotonic = client._loop_time() - 31
    client._emit_freshness_change(client._loop_time())
    assert client.diagnostic_summary().telemetry.status.state == "current_session_stale"
    client._notification_handler(characteristic, bytearray(STATUS_IDLE))
    idle_status = client.snapshot().status
    assert idle_status is not None
    assert idle_status.battery_percent == 79
    assert client.diagnostic_summary().telemetry.status.state == "current_session_fresh"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "identity", "hardware", "raw"),
    [
        ("AP S300 V2.0", "AP S300 V2.0", "0.3", 3),
        ("AP S300 V3.0", "AP S300 V3.0", "0.1", 1),
        ("AP S300", "AP S300", "0.3", 3),
    ],
)
async def test_s300_direct_commands_cannot_write(
    name: str, identity: str, hardware: str, raw: int
) -> None:
    client = _ReadOnlyClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="AA:BB:CC:DD:EE:FF",
        advertised_name=name,
        device_identity=identity,
        options=ConnectionOptions(
            enable_car_charger=True,
            settings_keepalive=True,
            experimental_ac_output_scope="ap-r1500-lite/hw-0.1/fw-0.6/v1",
            experimental_dc_output_scope="ap-r1500-lite/hw-0.1/fw-0.6/v1",
        ),
    )
    transport = _RecordingTransport()
    client._client = transport  # type: ignore[assignment]
    client._write_characteristic = FakeCharacteristic()  # type: ignore[assignment]
    client._connected = True
    client._active_session_generation = 1
    client._disconnect_event.clear()
    client._status = status()
    client._status_monotonic = client._loop_time()
    client._settings = settings(
        hardware_version=hardware,
        raw_hardware_version=raw,
        firmware_version="0.2",
        raw_firmware_version=2,
    )
    client._settings_monotonic = client._loop_time()
    client._session_hardware_revision = (hardware, raw)
    assert (
        client._runtime_model_support().profile
        == FallbackProfile.AP_S_EXPERIMENTAL.value
    )

    commands = (
        lambda: client.async_set_ac(True),
        lambda: client.async_set_dc(True),
        lambda: client.async_set_light(True),
        lambda: client.async_set_eco(True),
        lambda: client.async_set_work_mode(WorkMode.STANDARD),
        lambda: client.async_set_eco_timeout(1),
        lambda: client.async_set_car_charger(True),
        lambda: client.async_send_settings_keepalive(),
        lambda: client.async_hil_set_output(
            ModelFeature.AC_OUTPUT,
            True,
            expected_generation=1,
            semantic_validator=lambda *_: True,
            expected_model="S300",
            expected_hardware=hardware,
            expected_firmware="0.2",
        ),
    )
    for command in commands:
        with pytest.raises(StateUnavailableError):
            await command()
    assert transport.writes == []
