"""Production write-boundary tests for the reviewed R1500 opt-in scope."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import MappingProxyType
from typing import Literal

import pytest

from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.device_client.models import NotConnectedError
from custom_components.allpowers_ble.device_client.model_profiles import (
    ExperimentalControlPolicy,
    ModelFeature,
    ModelFeatureCapability,
    PhysicalPresence,
    R1500_EVIDENCE_SUPPORT,
)
from custom_components.allpowers_ble.device_client.models import ConnectedRoute
from custom_components.allpowers_ble.protocol import StateUnavailableError
from custom_components.allpowers_ble.protocol.semantics import (
    status_write_validation_errors,
)
from tests._support.r1500_station import R1500Station
from tests.ha_stubs import FakeCharacteristic
from tests.helpers import FakeHass, settings, status

SCOPE = "ap-r1500-lite/hw-0.1/fw-0.6/v1"
_LITERAL_OUTPUT_FRAMES = {
    0x00: bytes.fromhex("a5 65 00 b1 01 01 00 00 71"),
    0x01: bytes.fromhex("a5 65 00 b1 01 01 00 01 70"),
    0x02: bytes.fromhex("a5 65 00 b1 01 01 00 02 73"),
    0x03: bytes.fromhex("a5 65 00 b1 01 01 00 03 72"),
    0x20: bytes.fromhex("a5 65 00 b1 01 01 00 20 51"),
    0x21: bytes.fromhex("a5 65 00 b1 01 01 00 21 50"),
    0x22: bytes.fromhex("a5 65 00 b1 01 01 00 22 53"),
    0x23: bytes.fromhex("a5 65 00 b1 01 01 00 23 52"),
}


class ExperimentalClient(AllpowersBLEClient):
    """Keep this direct write-boundary test free of delayed polling tasks."""

    def _schedule_status_refresh(self) -> None:
        return


def _connected_client(
    options: ConnectionOptions,
    *,
    ac_enabled: bool = False,
    dc_enabled: bool = False,
    light_enabled: bool = True,
    hardware_version: str = "0.1",
    raw_hardware_version: int = 0x01,
    firmware_version: str = "0.6",
    raw_firmware_version: int = 0x06,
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
    raw_flags = (
        (0x01 if dc_enabled else 0)
        | (0x02 if ac_enabled else 0)
        | (0x10 if light_enabled else 0)
    )
    client._status = status(
        dc_enabled=dc_enabled,
        ac_enabled=ac_enabled,
        light_enabled=light_enabled,
        raw_flags=raw_flags,
    )
    client._status_monotonic = now
    client._settings = settings(
        hardware_version=hardware_version,
        raw_hardware_version=raw_hardware_version,
        firmware_version=firmware_version,
        raw_firmware_version=raw_firmware_version,
    )
    client._settings_monotonic = now
    client._session_hardware_revision = (hardware_version, raw_hardware_version)
    return client, station


@pytest.mark.asyncio
@pytest.mark.parametrize("feature", ["ac", "dc"])
@pytest.mark.parametrize("target", [False, True])
@pytest.mark.parametrize("sibling", [False, True])
@pytest.mark.parametrize("light", [False, True])
async def test_output_frames_are_literal_and_preserve_sibling_and_light(
    feature: str, target: bool, sibling: bool, light: bool
) -> None:
    ac_enabled = not target if feature == "ac" else sibling
    dc_enabled = not target if feature == "dc" else sibling
    client, station = _connected_client(
        ConnectionOptions(
            experimental_ac_output_scope=SCOPE if feature == "ac" else None,
            experimental_dc_output_scope=SCOPE if feature == "dc" else None,
        ),
        ac_enabled=ac_enabled,
        dc_enabled=dc_enabled,
        light_enabled=light,
    )

    if feature == "ac":
        await client.async_set_ac(target)
    else:
        await client.async_set_dc(target)

    expected_dc = target if feature == "dc" else sibling
    expected_ac = target if feature == "ac" else sibling
    output_bits = (
        (0x01 if expected_dc else 0)
        | (0x02 if expected_ac else 0)
        | (0x20 if light else 0)
    )
    assert station.writes == [_LITERAL_OUTPUT_FRAMES[output_bits]]


@pytest.mark.parametrize(
    "case",
    [
        "no-consent",
        "sibling-only-consent",
        "ac-consent-only-for-dc",
        "wrong-hardware",
        "wrong-raw-hardware",
        "missing-hardware",
        "wrong-firmware",
        "wrong-raw-firmware",
        "missing-firmware",
        "old-scope",
        "stale-settings",
        "missing-settings",
        "missing-status",
        "identity-conflict",
        "wrong-model",
        "unknown-status-bits",
        "unapproved-light",
        "missing-write-characteristic",
        "disconnected",
    ],
)
async def test_ineligible_or_unconsented_state_sends_no_output_frame(case: str) -> None:
    options = ConnectionOptions(experimental_ac_output_scope=SCOPE)
    if case == "no-consent":
        options = ConnectionOptions()
    elif case == "sibling-only-consent":
        options = ConnectionOptions(experimental_dc_output_scope=SCOPE)
    elif case == "ac-consent-only-for-dc":
        options = ConnectionOptions(experimental_ac_output_scope=SCOPE)
    elif case == "old-scope":
        options = ConnectionOptions(experimental_ac_output_scope="old-scope")
    elif case == "wrong-firmware":
        options = ConnectionOptions(experimental_ac_output_scope=SCOPE)
    elif case == "wrong-raw-firmware":
        options = ConnectionOptions(experimental_ac_output_scope=SCOPE)
    elif case in {"missing-hardware", "missing-firmware"}:
        options = ConnectionOptions(experimental_ac_output_scope=SCOPE)
    elif case == "wrong-model":
        options = ConnectionOptions(
            experimental_ac_output_scope=SCOPE,
            experimental_dc_output_scope=SCOPE,
        )

    client, station = _connected_client(
        options,
        hardware_version=(
            "0.2"
            if case == "wrong-hardware"
            else "0.0"
            if case == "missing-hardware"
            else "0.1"
        ),
        raw_hardware_version=(
            0x02
            if case == "wrong-raw-hardware"
            else 0
            if case == "missing-hardware"
            else 0x01
        ),
        firmware_version=(
            "0.5"
            if case == "wrong-firmware"
            else "0.0"
            if case == "missing-firmware"
            else "0.6"
        ),
        raw_firmware_version=(
            0x05
            if case == "wrong-raw-firmware"
            else 0
            if case == "missing-firmware"
            else 0x06
        ),
    )
    if case == "stale-settings":
        client._settings_monotonic = (
            client._loop_time() - client._options.settings_stale_timeout - 1
        )
    elif case == "missing-settings":
        client._settings = None
        client._settings_monotonic = None
    elif case == "missing-status":
        client._status = None
        client._status_monotonic = None
    elif case == "identity-conflict":
        client._identity_conflicted = True
    elif case == "wrong-model":
        client._device_identity = "VOLIX P300"
    elif case == "unknown-status-bits":
        assert client._status is not None
        client._status = replace(
            client._status, raw_flags=client._status.raw_flags | 0x04
        )
    elif case == "missing-write-characteristic":
        client._write_characteristic = None
    elif case == "disconnected":
        client._connected = False

    expected_error = (
        (NotConnectedError, StateUnavailableError)
        if case == "disconnected"
        else NotConnectedError
        if case == "missing-write-characteristic"
        else StateUnavailableError
    )
    with pytest.raises(expected_error):
        if case == "unapproved-light":
            await client.async_set_light(True)
        elif case in {"ac-consent-only-for-dc", "wrong-model"}:
            await client.async_set_dc(True)
        else:
            await client.async_set_ac(True)
    assert station.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("consented", [False, True])
async def test_experimental_readiness_matches_consent_guard(
    consented: bool,
) -> None:
    client, station = _connected_client(
        ConnectionOptions(experimental_ac_output_scope=SCOPE if consented else None)
    )

    readiness = client.command_readiness("ac_output")
    if consented:
        assert readiness.ready
        await client.async_set_ac(True)
        assert len(station.writes) == 1
    else:
        assert readiness.reason == "unsupported_capability"
        with pytest.raises(StateUnavailableError) as rejected:
            await client.async_set_ac(True)
        assert rejected.value.reason == "unsupported_capability"
        assert station.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["local_adapter", "active_proxy"])
@pytest.mark.parametrize("consented", [False, True])
async def test_controlled_profile_uses_shared_experimental_write_path(
    monkeypatch: pytest.MonkeyPatch,
    route: Literal["local_adapter", "active_proxy"],
    consented: bool,
) -> None:
    """A test-only profile exercises common consent and route-neutral guards."""
    from custom_components.allpowers_ble.device_client import model_support
    from custom_components.allpowers_ble.device_client import transactions

    profile = "controlled-test-profile"
    scope = "controlled-test-profile/hw-0.1/fw-0.6/v1"
    support = replace(
        R1500_EVIDENCE_SUPPORT,
        model="Controlled test station",
        profile=profile,
    )
    capability = ModelFeatureCapability(
        feature=ModelFeature.AC_OUTPUT,
        physical_presence=PhysicalPresence.PRESENT,
        evidence="Controlled unit test profile only",
    )
    policy = ExperimentalControlPolicy(
        scope=scope,
        hardware=("0.1", 0x01),
        firmware=("0.6", 0x06),
        features=frozenset({ModelFeature.AC_OUTPUT}),
    )
    monkeypatch.setattr(
        model_support,
        "EXPERIMENTAL_CONTROL_POLICIES",
        MappingProxyType({profile: policy}),
    )
    monkeypatch.setattr(
        model_support,
        "model_feature_capability",
        lambda _support, _feature: capability,
    )
    monkeypatch.setattr(
        transactions,
        "has_output_write_contract",
        lambda candidate: candidate == profile,
    )

    client, station = _connected_client(
        ConnectionOptions(experimental_ac_output_scope=scope if consented else None)
    )
    client._runtime_model_support = lambda: support  # type: ignore[method-assign]
    client._model_feature_capability = lambda _support, _feature: capability
    client._status_validator = lambda _profile, current: status_write_validation_errors(
        "ap-r1500-lite-hw-0.1-evidence", current
    )
    client._connected_route = (
        1,
        ConnectedRoute(
            observed_route=route,
            evidence=(
                "bluez_device_path"
                if route == "local_adapter"
                else "esphome_scanner_binding"
            ),
        ),
    )

    if consented:
        await client.async_set_ac(True)
        assert station.writes == [_LITERAL_OUTPUT_FRAMES[0x22]]
    else:
        with pytest.raises(StateUnavailableError) as error:
            await client.async_set_ac(True)
        assert error.value.reason == "unsupported_capability"
        assert station.writes == []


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


@pytest.mark.asyncio
async def test_queued_dc_opt_out_blocks_write_and_ac_sibling_stays_authorized() -> None:
    client, station = _connected_client(
        ConnectionOptions(
            experimental_ac_output_scope=SCOPE,
            experimental_dc_output_scope=SCOPE,
        )
    )
    await client._operation_lock.acquire()
    queued = asyncio.create_task(client.async_set_dc(True))
    await asyncio.sleep(0)
    await client.async_apply_options(
        ConnectionOptions(experimental_ac_output_scope=SCOPE)
    )
    client._operation_lock.release()

    with pytest.raises(StateUnavailableError):
        await queued
    assert station.writes == []
    await client.async_set_ac(True)
    assert station.writes == [_LITERAL_OUTPUT_FRAMES[0x22]]


@pytest.mark.asyncio
@pytest.mark.parametrize("feature", ["ac", "dc"])
async def test_queued_command_is_blocked_when_reviewed_policy_is_withdrawn(
    monkeypatch: pytest.MonkeyPatch, feature: str
) -> None:
    """Stored consent cannot authorize a scope that is no longer approved."""
    from custom_components.allpowers_ble.device_client import model_support

    client, station = _connected_client(
        ConnectionOptions(
            experimental_ac_output_scope=SCOPE,
            experimental_dc_output_scope=SCOPE,
        )
    )
    command = client.async_set_ac if feature == "ac" else client.async_set_dc
    await client._operation_lock.acquire()
    queued = asyncio.create_task(command(True))
    await asyncio.sleep(0)
    monkeypatch.setattr(
        model_support, "EXPERIMENTAL_CONTROL_POLICIES", MappingProxyType({})
    )
    client._operation_lock.release()

    with pytest.raises(StateUnavailableError):
        await queued
    with pytest.raises(StateUnavailableError):
        await command(True)
    assert station.writes == []


@pytest.mark.asyncio
async def test_request_started_without_consent_cannot_be_rescued_before_lock() -> None:
    client, station = _connected_client(ConnectionOptions())
    await client._operation_lock.acquire()
    client._settings_monotonic = (
        client._loop_time() - client._options.settings_stale_timeout - 1
    )
    queued = asyncio.create_task(client.async_set_ac(True))
    await asyncio.sleep(0)
    await client.async_apply_options(
        ConnectionOptions(experimental_ac_output_scope=SCOPE)
    )
    now = client._loop_time()
    client._settings = settings(
        hardware_version="0.1",
        raw_hardware_version=0x01,
        firmware_version="0.6",
        raw_firmware_version=0x06,
    )
    client._settings_monotonic = now
    client._session_hardware_revision = ("0.1", 0x01)
    client._operation_lock.release()

    with pytest.raises(StateUnavailableError):
        await queued
    assert station.writes == []


@pytest.mark.asyncio
async def test_submitted_silent_output_is_not_replayed_after_reconnect() -> None:
    from custom_components.allpowers_ble.device_client.session import (
        _invalidate_runtime_session,
    )

    client, station = _connected_client(
        ConnectionOptions(experimental_ac_output_scope=SCOPE)
    )
    station.apply_outputs = False
    await client.async_set_ac(True)
    first_frame = _LITERAL_OUTPUT_FRAMES[0x22]
    assert station.writes == [first_frame]
    assert station.outputs == 0x20

    _invalidate_runtime_session(client)
    client._active_session_generation = 2
    client._connected = True
    client._disconnect_event.clear()
    client._session_hardware_revision = None
    client._write_characteristic = FakeCharacteristic()  # type: ignore[assignment]
    with pytest.raises(StateUnavailableError):
        await client.async_set_ac(True)
    assert station.writes == [first_frame]

    now = client._loop_time()
    client._session_hardware_revision = ("0.1", 0x01)
    client._settings_monotonic = now
    client._status_monotonic = None
    with pytest.raises(StateUnavailableError):
        await client.async_set_ac(True)
    assert station.writes == [first_frame]

    client._status = status(
        dc_enabled=False, ac_enabled=False, light_enabled=True, raw_flags=0x10
    )
    client._status_monotonic = client._loop_time()
    await client.async_set_ac(True)
    assert station.writes == [first_frame, first_frame]
