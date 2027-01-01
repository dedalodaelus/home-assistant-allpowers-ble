"""Control candidate execution contracts."""

from __future__ import annotations

from collections.abc import Callable

import asyncio
from dataclasses import replace
from time import monotonic
from types import SimpleNamespace

import pytest
from typing import Any
from collections.abc import Awaitable
from typing import cast

from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import StatusData, WorkMode
from tests._client_logic.support import (
    NotConnectedError,
    _connected_client,
    _set_loop_time,
    _set_runtime_model_support,
    _set_schedule_status_refresh,
    _settings,
    _status,
    client_module,
    fake_notification_characteristic,
)


def test_output_freshness_uses_the_execution_clock_domain() -> None:
    client, _fake = _connected_client()
    client._status = _status()
    client._options = replace(client._options, stale_timeout=1)
    _set_loop_time(client, lambda: 100.0)

    for timestamp in (100.0, 99.0):
        client._status_monotonic = timestamp
        client._settings_monotonic = timestamp
        assert client._safe_output_snapshot() == (False, False, True)

    client._status_monotonic = 98.999
    client._settings_monotonic = 98.999
    with pytest.raises(client_module.StateUnavailableError):
        client._safe_output_snapshot()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "control", ["ac", "dc", "light", "eco", "work_mode", "eco_timeout", "car_charger"]
)
async def test_noop_confirmed_control_does_not_block_real_change(control: str) -> None:
    client, fake = _connected_client(ConnectionOptions(enable_car_charger=True))
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    requests: dict[str, Callable[[], Awaitable[None]]] = {
        "ac": lambda: client.async_set_ac(False),
        "dc": lambda: client.async_set_dc(False),
        "light": lambda: client.async_set_light(True),
        "eco": lambda: client.async_set_eco(False),
        "work_mode": lambda: client.async_set_work_mode(WorkMode.MUTE),
        "eco_timeout": lambda: client.async_set_eco_timeout(2),
        "car_charger": lambda: client.async_set_car_charger(False),
    }
    command = requests[control]
    for _ in range(2):
        await command()
    assert fake.writes == []
    assert client._pending_output_transaction is None
    assert client._pending_settings_transaction is None

    if control in {"ac", "dc", "light"}:
        await client.async_set_ac(True)
    else:
        await client.async_set_work_mode(WorkMode.FAST)
    assert len(fake.writes) == 1


@pytest.mark.asyncio
async def test_hil_candidate_uses_known_encoder_and_waits_for_same_session_readback(
    notification_builder: Callable[[int, bytes], bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Synthetic test policy exercises HIL TX without enabling production writes."""
    from custom_components.allpowers_ble.hil import write as hil_write
    from custom_components.allpowers_ble.const import (
        NOTIFY_UUID,
        SERVICE_UUID,
        WRITE_UUID,
    )
    from custom_components.allpowers_ble.device_client.model_support import (
        ModelFeature,
        PhysicalPresence,
    )
    from custom_components.allpowers_ble.route_attribution import ConnectedRoute
    from custom_components.allpowers_ble.protocol import (
        encode_output_control,
        encode_status_request,
    )

    monkeypatch.setattr(
        client_module,
        "model_feature_capability",
        lambda _support, _feature: SimpleNamespace(
            hil_candidate_eligible=True,
            physical_presence=PhysicalPresence.PRESENT,
            production_authorized=False,
        ),
    )

    client, fake = _connected_client()
    client._status = _status()
    client._status_monotonic = monotonic()
    client._session_hardware_revision = ("test-hw", 1)
    client._connected_route = (
        1,
        ConnectedRoute("local_adapter", "bluez", "bluez_device_path"),
    )
    support = SimpleNamespace(
        model="SYNTHETIC TEST MODEL",
        profile="synthetic-v1",
        capabilities=SimpleNamespace(write_output_controls=False),
    )
    _set_runtime_model_support(client, support)

    def validator(profile: str, status: object) -> bool:
        return profile == "synthetic-v1" and isinstance(status, StatusData)

    policy = hil_write.CandidatePolicy(
        support.model,
        "test-hw",
        "1.1",
        "synthetic-v1",
        ModelFeature.DC_OUTPUT,
        (SERVICE_UUID, WRITE_UUID, NOTIFY_UUID),
        PhysicalPresence.PRESENT,
        validator,
    )
    monkeypatch.setattr(
        hil_write,
        "CANDIDATE_POLICIES",
        {(support.model, "test-hw", "1.1", ModelFeature.DC_OUTPUT): policy},
    )
    client._settings = _settings(firmware_version="1.1")
    client._settings_monotonic = monotonic()
    notification = notification_builder(0x01, bytes((0x11, 50, 0, 100, 0, 25, 0, 90)))
    original_write = fake.write_gatt_char
    clock = [100.0]
    _set_loop_time(client, lambda: clock[0])
    client._status_monotonic = clock[0]
    client._settings_monotonic = clock[0]

    async def write_and_notify_on_poll(
        characteristic: Any, data: Any, *, response: bool
    ) -> None:
        await original_write(characteristic, data, response=response)
        if bytes(data) == encode_status_request():
            clock[0] = 100.0
            client._notification_handler(
                fake_notification_characteristic(), bytearray(notification)
            )
            # The packet was received inside the confirmation window. Delay
            # coroutine resumption beyond it to prove receive time governs.
            clock[0] = 131.0

    monkeypatch.setattr(fake, "write_gatt_char", write_and_notify_on_poll)

    def schedule_refresh() -> None:
        asyncio.get_running_loop().create_task(client.async_request_status())

    _set_schedule_status_refresh(client, schedule_refresh)
    result = await client.async_hil_set_output(
        ModelFeature.DC_OUTPUT,
        True,
        expected_generation=1,
        semantic_validator=validator,
        expected_model=support.model,
        expected_hardware="test-hw",
        expected_firmware="1.1",
    )
    assert result["outcome"] == "confirmed"
    assert fake.writes == [
        encode_output_control(dc=True, ac=False, light=True),
        encode_status_request(),
    ]
    assert client._pending_output_transaction is None
    with pytest.raises(client_module.StateUnavailableError):
        await client.async_set_dc(False)


@pytest.mark.asyncio
async def test_hil_candidate_semantic_denial_has_zero_gatt_tx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.allpowers_ble.hil import write as hil_write
    from custom_components.allpowers_ble.const import (
        NOTIFY_UUID,
        SERVICE_UUID,
        WRITE_UUID,
    )
    from custom_components.allpowers_ble.device_client.model_support import (
        ModelFeature,
        PhysicalPresence,
    )
    from custom_components.allpowers_ble.route_attribution import ConnectedRoute

    monkeypatch.setattr(
        client_module,
        "model_feature_capability",
        lambda _support, _feature: SimpleNamespace(
            hil_candidate_eligible=True,
            physical_presence=PhysicalPresence.PRESENT,
        ),
    )

    client, fake = _connected_client()
    client._status = _status(raw_flags=0x91)
    client._status_monotonic = monotonic()
    client._session_hardware_revision = ("test-hw", 1)
    client._connected_route = (
        1,
        ConnectedRoute("local_adapter", "bluez", "bluez_device_path"),
    )
    support = SimpleNamespace(
        model="SYNTHETIC TEST MODEL",
        profile="synthetic-v1",
        capabilities=SimpleNamespace(write_output_controls=False),
    )
    _set_runtime_model_support(client, support)

    def validator(_profile: str, status: object) -> bool:
        return isinstance(status, StatusData) and status.raw_flags & ~0x11 == 0

    policy = hil_write.CandidatePolicy(
        support.model,
        "test-hw",
        "1.1",
        "synthetic-v1",
        ModelFeature.DC_OUTPUT,
        (SERVICE_UUID, WRITE_UUID, NOTIFY_UUID),
        PhysicalPresence.PRESENT,
        validator,
    )
    monkeypatch.setattr(
        hil_write,
        "CANDIDATE_POLICIES",
        {(support.model, "test-hw", "1.1", ModelFeature.DC_OUTPUT): policy},
    )
    client._settings = _settings(firmware_version="1.1")
    client._settings_monotonic = monotonic()
    with pytest.raises(client_module.StateUnavailableError):
        await client.async_hil_set_output(
            ModelFeature.DC_OUTPUT,
            True,
            expected_generation=1,
            semantic_validator=validator,
            expected_model=support.model,
            expected_hardware="test-hw",
            expected_firmware="1.1",
        )
    assert fake.writes == []


@pytest.mark.asyncio
async def test_hil_candidate_rejects_validator_that_differs_from_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.allpowers_ble.hil import write as hil_write
    from custom_components.allpowers_ble.const import (
        NOTIFY_UUID,
        SERVICE_UUID,
        WRITE_UUID,
    )
    from custom_components.allpowers_ble.device_client.model_support import (
        ModelFeature,
        PhysicalPresence,
    )
    from custom_components.allpowers_ble.route_attribution import ConnectedRoute

    client, fake = _connected_client()
    client._status = _status()
    client._status_monotonic = monotonic()
    client._session_hardware_revision = ("test-hw", 1)
    client._connected_route = (
        1,
        ConnectedRoute("local_adapter", "bluez", "bluez_device_path"),
    )
    support = SimpleNamespace(model="SYNTHETIC TEST MODEL", profile="synthetic-v1")
    _set_runtime_model_support(client, support)
    client._settings = _settings(firmware_version="1.1")
    client._settings_monotonic = monotonic()

    def policy_validator(_profile: str, _status: object) -> bool:
        return True

    def supplied_validator(_profile: str, _status: object) -> bool:
        return True

    policy = hil_write.CandidatePolicy(
        support.model,
        "test-hw",
        "1.1",
        support.profile,
        ModelFeature.DC_OUTPUT,
        (SERVICE_UUID, WRITE_UUID, NOTIFY_UUID),
        PhysicalPresence.PRESENT,
        policy_validator,
    )
    monkeypatch.setattr(
        hil_write,
        "CANDIDATE_POLICIES",
        {(support.model, "test-hw", "1.1", ModelFeature.DC_OUTPUT): policy},
    )
    monkeypatch.setattr(
        client_module,
        "model_feature_capability",
        lambda _support, _feature: SimpleNamespace(
            hil_candidate_eligible=True,
            physical_presence=PhysicalPresence.PRESENT,
        ),
    )

    with pytest.raises(client_module.StateUnavailableError):
        await client.async_hil_set_output(
            ModelFeature.DC_OUTPUT,
            True,
            expected_generation=1,
            semantic_validator=supplied_validator,
            expected_model=support.model,
            expected_hardware="test-hw",
            expected_firmware="1.1",
        )

    assert fake.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        "invalid_target",
        "missing_policy",
        "catalog_ineligible",
        "no_status",
        "unchanged",
        "generation_shift",
        "second_validation",
        "pre_send_change",
        "session_closed_before_send",
        "disconnect",
        "disconnect_after_send",
        "late_matching",
        "profile_change",
        "contradictory",
        "timeout",
        "wait_timeout",
        "wait_confirm",
    ],
)
async def test_hil_executor_fails_closed_without_retry(
    failure: str,
    notification_builder: Callable[[int, bytes], bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.allpowers_ble.hil import write as hil_write
    from custom_components.allpowers_ble.const import (
        NOTIFY_UUID,
        SERVICE_UUID,
        WRITE_UUID,
    )
    from custom_components.allpowers_ble.device_client.model_support import (
        ModelFeature,
        PhysicalPresence,
    )
    from custom_components.allpowers_ble.route_attribution import ConnectedRoute

    client, fake = _connected_client()
    client._status = _status()
    client._status_monotonic = monotonic()
    client._session_hardware_revision = ("test-hw", 1)
    client._connected_route = (
        1,
        ConnectedRoute("local_adapter", "bluez", "bluez_device_path"),
    )
    support = SimpleNamespace(model="SYNTHETIC TEST MODEL", profile="synthetic-v1")
    _set_runtime_model_support(client, support)
    client._settings = _settings(firmware_version="1.1")
    client._settings_monotonic = monotonic()
    if failure in {"late_matching", "timeout", "wait_timeout", "wait_confirm"}:
        # Reproduce the old mixed-clock fixture deterministically: these
        # timestamps are stale once the affected cases switch to time 100.0.
        client._status_monotonic = 50.0
        client._settings_monotonic = 50.0
    validator_calls = 0

    def validator(_profile: str, status: object) -> bool:
        nonlocal validator_calls
        validator_calls += 1
        return isinstance(status, StatusData) and not (
            failure == "second_validation" and validator_calls > 1
        )

    policy = hil_write.CandidatePolicy(
        support.model,
        "test-hw",
        "1.1",
        support.profile,
        ModelFeature.DC_OUTPUT,
        (SERVICE_UUID, WRITE_UUID, NOTIFY_UUID),
        PhysicalPresence.PRESENT,
        validator,
    )
    monkeypatch.setattr(
        hil_write,
        "CANDIDATE_POLICIES",
        {(support.model, "test-hw", "1.1", ModelFeature.DC_OUTPUT): policy},
    )
    monkeypatch.setattr(
        client_module,
        "model_feature_capability",
        lambda _support, _feature: SimpleNamespace(
            hil_candidate_eligible=True,
            physical_presence=PhysicalPresence.PRESENT,
        ),
    )
    if failure == "catalog_ineligible":
        monkeypatch.setattr(
            client_module,
            "model_feature_capability",
            lambda _support, _feature: SimpleNamespace(
                hil_candidate_eligible=False,
                physical_presence=PhysicalPresence.PRESENT,
            ),
        )
    if failure == "missing_policy":
        monkeypatch.setattr(hil_write, "CANDIDATE_POLICIES", {})
    if failure == "no_status":
        client._status = None
    if failure == "unchanged":
        client._status = _status(dc_enabled=True)
    if failure == "generation_shift":
        original_snapshot = client._safe_output_snapshot

        def shift_generation() -> object:
            snapshot = original_snapshot()
            client._active_session_generation = 2
            return snapshot

        monkeypatch.setattr(client, "_safe_output_snapshot", shift_generation)
    if failure == "pre_send_change":

        def mutate_before_send(**_kwargs: object) -> bytes:
            client._status_version += 1
            return b"synthetic"

        monkeypatch.setattr(client_module, "encode_output_control", mutate_before_send)
    if failure == "disconnect":
        original_write = fake.write_gatt_char

        async def disconnect_after_write(
            characteristic: Any, data: Any, *, response: bool
        ) -> None:
            await original_write(characteristic, data, response=response)
            fake.is_connected = False

        monkeypatch.setattr(fake, "write_gatt_char", disconnect_after_write)
    if failure == "disconnect_after_send":
        original_transaction = client._write_transaction_unlocked

        async def disconnect_after_transaction(frame: Any, transaction: Any) -> None:
            await original_transaction(frame, transaction)
            client._disconnect_event.set()

        monkeypatch.setattr(
            client, "_write_transaction_unlocked", disconnect_after_transaction
        )
    if failure == "late_matching":
        packet = notification_builder(0x01, bytes((0x11, 50, 0, 100, 0, 25, 0, 90)))
        now = [100.0]
        _set_loop_time(client, lambda: now[0])
        # Keep the freshness timestamps in the same clock domain as execution.
        # The real monotonic clock may be either side of this synthetic value.
        client._status_monotonic = client._loop_time()
        client._settings_monotonic = client._loop_time()
        client._options = replace(client._options, stale_timeout=1)
        original_write = fake.write_gatt_char

        async def write_late_confirmation(
            characteristic: Any, data: Any, *, response: bool
        ) -> None:
            await original_write(characteristic, data, response=response)
            now[0] = 102.0
            client._notification_handler(
                fake_notification_characteristic(), bytearray(packet)
            )

        monkeypatch.setattr(fake, "write_gatt_char", write_late_confirmation)
    if failure == "profile_change":
        packet = notification_builder(0x01, bytes((0x11, 50, 0, 100, 0, 25, 0, 90)))
        original_write = fake.write_gatt_char

        async def write_after_profile_change(
            characteristic: Any, data: Any, *, response: bool
        ) -> None:
            await original_write(characteristic, data, response=response)
            support.model = "DIFFERENT SYNTHETIC MODEL"
            client._notification_handler(
                fake_notification_characteristic(), bytearray(packet)
            )

        monkeypatch.setattr(fake, "write_gatt_char", write_after_profile_change)
    if failure == "contradictory":
        notification = notification_builder(
            0x01, bytes((0x10, 50, 0, 100, 0, 25, 0, 90))
        )
        original_write = fake.write_gatt_char

        async def write_contradictory(
            characteristic: Any, data: Any, *, response: bool
        ) -> None:
            await original_write(characteristic, data, response=response)
            client._notification_handler(
                fake_notification_characteristic(), bytearray(notification)
            )

        monkeypatch.setattr(fake, "write_gatt_char", write_contradictory)
    if failure == "timeout":
        from custom_components.allpowers_ble.device_client import transactions

        _set_loop_time(client, lambda: 100.0)
        client._status_monotonic = client._loop_time()
        client._settings_monotonic = client._loop_time()
        monkeypatch.setattr(transactions, "OUTPUT_CONFIRMATION_TIMEOUT", 0.001)
    if failure in {"wait_timeout", "wait_confirm"}:
        _set_loop_time(client, lambda: 100.0)
        client._status_monotonic = client._loop_time()
        client._settings_monotonic = client._loop_time()
        client._options = replace(client._options, stale_timeout=5)
        if failure == "wait_timeout":

            async def wait_timeout(_awaitable: Any, _timeout: float) -> None:
                _awaitable.close()
                raise TimeoutError

            monkeypatch.setattr(client_module.asyncio, "wait_for", wait_timeout)
        else:

            class ConfirmingEvent:
                def clear(self) -> None:
                    pass

                async def wait(self) -> bool:
                    client._status = _status(dc_enabled=True)
                    client._status_version += 1
                    return True

            client.__dict__["_hil_status_event"] = ConfirmingEvent()

    feature = ModelFeature.DC_OUTPUT
    target: bool = cast(bool, 1 if failure == "invalid_target" else True)
    expected_exception = (
        TimeoutError
        if failure in {"timeout", "wait_timeout"}
        else NotConnectedError
        if failure in {"disconnect", "disconnect_after_send"}
        else client_module.StateUnavailableError
        if failure
        in {
            "invalid_target",
            "missing_policy",
            "catalog_ineligible",
            "no_status",
            "generation_shift",
            "second_validation",
            "pre_send_change",
            "session_closed_before_send",
            "contradictory",
            "profile_change",
            "disconnect_after_send",
        }
        else None
    )
    if expected_exception is None:
        execution_options = {}
        if failure in {"session_closed_before_send", "wait_confirm"}:
            execution_options["execution_guard"] = lambda: (
                failure != ("session_closed_before_send")
            )
        result = await client.async_hil_set_output(
            feature,
            target,
            expected_generation=1,
            semantic_validator=validator,
            expected_model=support.model,
            expected_hardware="test-hw",
            expected_firmware="1.1",
            **execution_options,
        )
        assert result["outcome"] == (
            "confirmed" if failure in {"late_matching", "wait_confirm"} else "unchanged"
        )
        if failure == "unchanged":
            assert result["confirmed"] is False
        if failure == "late_matching":
            assert result["confirmed"] is True
    else:
        execution_options = {}
        if failure == "session_closed_before_send":
            execution_options["execution_guard"] = lambda: False
        with pytest.raises(expected_exception):
            await client.async_hil_set_output(
                feature,
                target,
                expected_generation=1,
                semantic_validator=validator,
                expected_model=support.model,
                expected_hardware="test-hw",
                expected_firmware="1.1",
                **execution_options,
            )
    assert len(fake.writes) <= 1
    if failure in {
        "invalid_target",
        "missing_policy",
        "catalog_ineligible",
        "no_status",
        "generation_shift",
        "second_validation",
        "pre_send_change",
        "session_closed_before_send",
    }:
        assert fake.writes == []
    if failure in {
        "disconnect_after_send",
        "late_matching",
        "timeout",
        "wait_timeout",
        "wait_confirm",
    }:
        assert len(fake.writes) == 1
