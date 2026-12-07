"""Transport-state tests using minimal dependency stubs."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import importlib
from time import monotonic
from types import SimpleNamespace

import pytest

from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import SettingsData, StatusData, WorkMode

from tests.ha_stubs import (
    FakeBleakError,
    FakeCharacteristic,
    FakeClient,
)


client_module = importlib.import_module("custom_components.allpowers_ble.client")

AllpowersBLEClient = client_module.AllpowersBLEClient
NotConnectedError = client_module.NotConnectedError
UnsupportedDeviceError = client_module.UnsupportedDeviceError


def _status(**changes: object) -> StatusData:
    values: dict[str, object] = {
        "dc_enabled": False,
        "ac_enabled": False,
        "light_enabled": True,
        "battery_percent": 50,
        "input_power_w": 100,
        "output_power_w": 25,
        "remaining_minutes": 90,
        "raw_flags": 0x10,
    }
    values.update(changes)
    return StatusData(**values)


def _settings(**changes: object) -> SettingsData:
    values: dict[str, object] = {
        "eco_enabled": False,
        "work_mode": WorkMode.MUTE,
        "car_charger_enabled": False,
        "eco_timeout_hours": 2,
        "hardware_version": "0.3",
        "firmware_version": "1.1",
        "raw_flags": 0xA0,
        "raw_hardware_version": 0x03,
        "raw_firmware_version": 0x11,
    }
    values.update(changes)
    return SettingsData(**values)


def _connected_client(options: ConnectionOptions | None = None):
    client = AllpowersBLEClient(
        hass=object(),
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=options or ConnectionOptions(),
    )
    fake = FakeClient()
    client._client = fake
    client._write_characteristic = FakeCharacteristic()
    client._connected = True
    client._active_session_generation = 1
    client._settings = _settings()
    client._settings_monotonic = monotonic()
    client._schedule_status_refresh = lambda: None
    return client, fake


def test_output_freshness_uses_the_execution_clock_domain() -> None:
    client, _fake = _connected_client()
    client._status = _status()
    client._options = replace(client._options, stale_timeout=1)
    client._loop_time = lambda: 100.0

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
    requests = {
        "ac": (client.async_set_ac, False),
        "dc": (client.async_set_dc, False),
        "light": (client.async_set_light, True),
        "eco": (client.async_set_eco, False),
        "work_mode": (client.async_set_work_mode, WorkMode.MUTE),
        "eco_timeout": (client.async_set_eco_timeout, 2),
        "car_charger": (client.async_set_car_charger, False),
    }
    command, value = requests[control]
    for _ in range(2):
        await command(value)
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
    notification_builder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Synthetic test policy exercises HIL TX without enabling production writes."""
    from custom_components.allpowers_ble import hil_write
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
    client._runtime_model_support = lambda: support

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

    async def write_and_notify_on_poll(characteristic, data, *, response):
        await original_write(characteristic, data, response=response)
        if bytes(data) == encode_status_request():
            client._notification_handler(FakeCharacteristic(), bytearray(notification))

    monkeypatch.setattr(fake, "write_gatt_char", write_and_notify_on_poll)

    def schedule_refresh():
        asyncio.get_running_loop().create_task(client.async_request_status())

    client._schedule_status_refresh = schedule_refresh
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
    from custom_components.allpowers_ble import hil_write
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
    client._runtime_model_support = lambda: support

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
    failure: str, notification_builder, monkeypatch: pytest.MonkeyPatch
) -> None:
    from custom_components.allpowers_ble import hil_write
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
    client._connected_route = (1, ConnectedRoute("local_adapter", "bluez", "path"))
    support = SimpleNamespace(model="SYNTHETIC TEST MODEL", profile="synthetic-v1")
    client._runtime_model_support = lambda: support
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

        def shift_generation():
            snapshot = original_snapshot()
            client._active_session_generation = 2
            return snapshot

        monkeypatch.setattr(client, "_safe_output_snapshot", shift_generation)
    if failure == "pre_send_change":

        def mutate_before_send(**_kwargs):
            client._status_version += 1
            return b"synthetic"

        monkeypatch.setattr(client_module, "encode_output_control", mutate_before_send)
    if failure == "disconnect":
        original_write = fake.write_gatt_char

        async def disconnect_after_write(characteristic, data, *, response):
            await original_write(characteristic, data, response=response)
            fake.is_connected = False

        monkeypatch.setattr(fake, "write_gatt_char", disconnect_after_write)
    if failure == "disconnect_after_send":
        original_transaction = client._write_transaction_unlocked

        async def disconnect_after_transaction(frame, transaction):
            await original_transaction(frame, transaction)
            client._disconnect_event.set()

        monkeypatch.setattr(
            client, "_write_transaction_unlocked", disconnect_after_transaction
        )
    if failure == "late_matching":
        packet = notification_builder(0x01, bytes((0x11, 50, 0, 100, 0, 25, 0, 90)))
        now = [100.0]
        client._loop_time = lambda: now[0]
        # Keep the freshness timestamps in the same clock domain as execution.
        # The real monotonic clock may be either side of this synthetic value.
        client._status_monotonic = client._loop_time()
        client._settings_monotonic = client._loop_time()
        client._options = replace(client._options, stale_timeout=1)
        original_write = fake.write_gatt_char

        async def write_late_confirmation(characteristic, data, *, response):
            await original_write(characteristic, data, response=response)
            now[0] = 102.0
            client._notification_handler(FakeCharacteristic(), bytearray(packet))

        monkeypatch.setattr(fake, "write_gatt_char", write_late_confirmation)
    if failure == "profile_change":
        packet = notification_builder(0x01, bytes((0x11, 50, 0, 100, 0, 25, 0, 90)))
        original_write = fake.write_gatt_char

        async def write_after_profile_change(characteristic, data, *, response):
            await original_write(characteristic, data, response=response)
            support.model = "DIFFERENT SYNTHETIC MODEL"
            client._notification_handler(FakeCharacteristic(), bytearray(packet))

        monkeypatch.setattr(fake, "write_gatt_char", write_after_profile_change)
    if failure == "contradictory":
        notification = notification_builder(
            0x01, bytes((0x10, 50, 0, 100, 0, 25, 0, 90))
        )
        original_write = fake.write_gatt_char

        async def write_contradictory(characteristic, data, *, response):
            await original_write(characteristic, data, response=response)
            client._notification_handler(FakeCharacteristic(), bytearray(notification))

        monkeypatch.setattr(fake, "write_gatt_char", write_contradictory)
    if failure == "timeout":
        client._loop_time = lambda: 100.0
        client._status_monotonic = client._loop_time()
        client._settings_monotonic = client._loop_time()
        client._options = replace(client._options, stale_timeout=0)
    if failure in {"wait_timeout", "wait_confirm"}:
        client._loop_time = lambda: 100.0
        client._status_monotonic = client._loop_time()
        client._settings_monotonic = client._loop_time()
        client._options = replace(client._options, stale_timeout=5)
        if failure == "wait_timeout":

            async def wait_timeout(_awaitable, _timeout):
                _awaitable.close()
                raise TimeoutError

            monkeypatch.setattr(client_module.asyncio, "wait_for", wait_timeout)
        else:

            class ConfirmingEvent:
                def clear(self):
                    pass

                async def wait(self):
                    client._status = _status(dc_enabled=True)
                    client._status_version += 1

            client._hil_status_event = ConfirmingEvent()

    feature = ModelFeature.DC_OUTPUT
    target = 1 if failure == "invalid_target" else True
    expected_exception = (
        TimeoutError
        if failure in {"timeout", "wait_timeout", "late_matching"}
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
            "confirmed" if failure == "wait_confirm" else "unchanged"
        )
        if failure == "unchanged":
            assert result["confirmed"] is False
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


def test_hil_client_revokes_entry_grants() -> None:
    from custom_components.allpowers_ble.hil_write import KEY, GrantStore

    client, _fake = _connected_client()
    client._config_entry_id = "entry-a"
    grants = GrantStore()
    grants.issue(
        connection_id=1,
        user_id="admin",
        entry_id="entry-a",
        identity="SYNTHETIC",
        hardware="test-hw",
        firmware="1.1",
        generation=1,
        feature="dc_output",
        target=True,
    )
    client._hass = SimpleNamespace(data={KEY: grants})
    client._revoke_hil_grants()
    assert grants.grants == {}
    client._hass = SimpleNamespace(data={})
    client._revoke_hil_grants()


def test_client_exposes_session_generation_and_pending_transaction_state() -> None:
    client, _ = _connected_client()
    assert client.active_session_generation == 1
    assert client.has_pending_transaction is False
    assert client._settings is not None

    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=1,
        source_version=0,
        target=client._settings,
        sent_monotonic=0,
        confirm_deadline_monotonic=1,
    )
    assert client.has_pending_transaction is True


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
@pytest.mark.parametrize("write_error", [False, True])
async def test_transaction_expiration_during_write_keeps_group_ambiguous(
    group: str, write_error: bool, notification_builder, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, fake = _connected_client()
    now = 100.0
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    monkeypatch.setattr(client, "_loop_time", lambda: now)
    original_write = fake.write_gatt_char
    notification = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x12, 50, 0, 100, 0, 25, 0, 90))
        if group == "output"
        else bytes((0xA1, 2, 0, 0, 0x03, 0x11)),
    )

    async def write_and_expire(*args, **kwargs) -> None:
        nonlocal now
        await original_write(*args, **kwargs)
        pending = (
            client._pending_output_transaction
            if group == "output"
            else client._pending_settings_transaction
        )
        now = pending.confirm_deadline_monotonic + 1
        client._notification_handler(FakeCharacteristic(), bytearray(notification))
        if write_error:
            raise RuntimeError("expired ambiguous write")

    monkeypatch.setattr(fake, "write_gatt_char", write_and_expire)
    command = client.async_set_ac if group == "output" else client.async_set_eco
    if write_error:
        with pytest.raises(RuntimeError, match="expired ambiguous"):
            await command(True)
    else:
        await command(True)
    assert client._pending_output_transaction is None
    assert client._pending_settings_transaction is None
    blocked = (
        client._output_blocked_until_version
        if group == "output"
        else client._settings_blocked_until_version
    )
    assert blocked == 2
    with pytest.raises(client_module.StateUnavailableError, match="ambiguous"):
        await command(True)
    assert len(fake.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
@pytest.mark.parametrize(
    "guard",
    [
        "pending",
        "ambiguous",
        "stale",
        "semantic",
        "unsupported",
        "disconnected",
        "generation",
    ],
)
async def test_noop_cannot_bypass_snapshot_guards(group: str, guard: str) -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    command = client.async_set_ac if group == "output" else client.async_set_eco
    if guard == "pending":
        await command(True)
    elif guard == "ambiguous":
        if group == "output":
            client._output_blocked_until_version = client._status_version + 1
        else:
            client._settings_blocked_until_version = client._settings_version + 1
    elif guard == "stale":
        client._status_monotonic = now - client.options.stale_timeout - 1
        client._settings_monotonic = now - client.options.settings_stale_timeout - 1
    elif guard == "semantic":
        client._status = _status(raw_flags=0x14)
        client._settings = _settings(work_mode=None)
    elif guard == "unsupported":
        client._settings = _settings(hardware_version="1.0", raw_hardware_version=0x10)
    elif guard == "disconnected":
        client._connected = False
    else:
        client._active_session_generation = None
    expected_error = (
        NotConnectedError
        if guard == "generation"
        else client_module.StateUnavailableError
    )
    with pytest.raises(expected_error):
        await command(False)
    assert len(fake.writes) == (1 if guard == "pending" else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_transaction_notification_during_write(
    group: str, notification_builder, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    original_write = fake.write_gatt_char
    notification = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x12, 50, 0, 100, 0, 25, 0, 90))
        if group == "output"
        else bytes((0xA1, 2, 0, 0, 0x03, 0x11)),
    )

    async def write_and_notify(*args, **kwargs) -> None:
        pending = (
            client._pending_output_transaction
            if group == "output"
            else client._pending_settings_transaction
        )
        assert pending.phase is client_module.TransactionPhase.SENDING
        await original_write(*args, **kwargs)
        client._notification_handler(FakeCharacteristic(), bytearray(notification))

    monkeypatch.setattr(fake, "write_gatt_char", write_and_notify)
    if group == "output":
        await client.async_set_ac(True)
        assert client._pending_output_transaction is None
        assert client._status.ac_enabled is True
    else:
        await client.async_set_eco(True)
        assert client._pending_settings_transaction is None
        assert client._settings.eco_enabled is True
    assert len(fake.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_transaction_rejects_unconfirmed_dependent_write(group: str) -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now

    try:
        if group == "output":
            await client.async_set_ac(True)
            with pytest.raises(
                client_module.StateUnavailableError, match="confirmation"
            ):
                await client.async_set_dc(True)
            assert client._status.ac_enabled is False
        else:
            await client.async_set_eco(True)
            with pytest.raises(
                client_module.StateUnavailableError, match="confirmation"
            ):
                await client.async_set_work_mode(WorkMode.FAST)
            assert client._settings.eco_enabled is False
    finally:
        assert len(fake.writes) == 1, "pending transaction caused an extra GATT write"
    assert len(fake.writes) == 1


@pytest.mark.asyncio
async def test_transaction_keepalive_rejects_pending_settings() -> None:
    client, fake = _connected_client()
    client._settings_monotonic = asyncio.get_running_loop().time()
    await client.async_set_eco(True)

    try:
        with pytest.raises(client_module.StateUnavailableError, match="confirmation"):
            await client.async_send_settings_keepalive()
    finally:
        assert len(fake.writes) == 1, (
            "keepalive replayed an unconfirmed settings target"
        )

    assert len(fake.writes) == 1
    assert client._settings.eco_enabled is False


@pytest.mark.asyncio
async def test_automatic_keepalive_does_not_replay_pending_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=10,
        stale_timeout=120,
        watchdog_timeout=180,
        settings_stale_timeout=180,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client, fake = _connected_client(options)
    now = 100.0
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    client._connected_monotonic = now
    client._last_packet_monotonic = now
    client._last_status_request_monotonic = now
    monkeypatch.setattr(client, "_loop_time", lambda: now)

    await client.async_set_eco(True)
    assert len(fake.writes) == 1

    now += options.settings_keepalive_interval + 0.1
    reconnects: list[str] = []

    async def record_reconnect(
        reason: str, *, expected_session_generation: int | None = None
    ) -> None:
        assert expected_session_generation == client._active_session_generation
        reconnects.append(reason)
        client._stop_event.set()

    monkeypatch.setattr(client, "async_reconnect", record_reconnect)
    await client._maintenance_loop()

    assert reconnects == ["Settings confirmation unavailable; renewing BLE session"]
    assert len(fake.writes) == 1
    assert fake.writes[0][7] == 0xA1
    assert client._pending_settings_transaction is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
@pytest.mark.parametrize(
    "outcome",
    ["error", "cancel", "disconnect", "generation", "matched_error", "timeout"],
)
async def test_transaction_failed_write_requires_new_telemetry(
    group: str, outcome: str, notification_builder, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    entered = asyncio.Event()
    notification = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x12, 50, 0, 100, 0, 25, 0, 90))
        if group == "output"
        else bytes((0xA1, 2, 0, 0, 0x03, 0x11)),
    )

    async def failing_write(*args, **kwargs) -> None:
        del args, kwargs
        entered.set()
        if outcome == "cancel":
            await asyncio.Event().wait()
        if outcome == "matched_error":
            client._notification_handler(FakeCharacteristic(), bytearray(notification))
        if outcome == "disconnect":
            fake.is_connected = False
            return
        if outcome == "generation":
            client._active_session_generation = 2
            return
        if outcome == "timeout":
            raise TimeoutError("ambiguous write")
        raise RuntimeError("ambiguous write")

    monkeypatch.setattr(fake, "write_gatt_char", failing_write)
    command = client.async_set_ac if group == "output" else client.async_set_eco
    task = asyncio.create_task(command(True))
    await entered.wait()
    if outcome == "cancel":
        task.cancel()
    error = (
        asyncio.CancelledError
        if outcome == "cancel"
        else NotConnectedError
        if outcome in {"disconnect", "generation"}
        else TimeoutError
        if outcome == "timeout"
        else RuntimeError
    )
    with pytest.raises(error):
        await task

    assert client._pending_output_transaction is None
    assert client._pending_settings_transaction is None
    if outcome == "generation":
        return
    blocked = (
        client._output_blocked_until_version
        if group == "output"
        else client._settings_blocked_until_version
    )
    version = client._status_version if group == "output" else client._settings_version
    assert blocked == version + 1
    with pytest.raises(client_module.StateUnavailableError):
        await command(False)
    assert fake.writes == []

    if outcome not in {"disconnect", "timeout"}:
        monkeypatch.undo()
        client._notification_handler(FakeCharacteristic(), bytearray(notification))
        await command(False)
        assert len(fake.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_transaction_contradiction_during_write_revokes_convergence(
    group: str, notification_builder, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    original_write = fake.write_gatt_char
    matching = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x12, 50, 0, 100, 0, 25, 0, 90))
        if group == "output"
        else bytes((0xA1, 2, 0, 0, 0x03, 0x11)),
    )
    contradictory = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x10, 50, 0, 100, 0, 25, 0, 90))
        if group == "output"
        else bytes((0xA0, 2, 0, 0, 0x03, 0x11)),
    )

    async def write_and_notify(*args, **kwargs) -> None:
        await original_write(*args, **kwargs)
        for notification in (matching, matching, contradictory):
            client._notification_handler(FakeCharacteristic(), bytearray(notification))

    monkeypatch.setattr(fake, "write_gatt_char", write_and_notify)
    command = client.async_set_ac if group == "output" else client.async_set_eco
    await command(True)
    pending = (
        client._pending_output_transaction
        if group == "output"
        else client._pending_settings_transaction
    )
    assert pending.phase is client_module.TransactionPhase.AWAITING_CONFIRMATION
    with pytest.raises(client_module.StateUnavailableError, match="confirmation"):
        await command(False)
    assert len(fake.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_transaction_pre_send_notification_is_not_confirmation(
    group: str, notification_builder, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings_monotonic = now
    encoder_name = (
        "encode_output_control" if group == "output" else "encode_settings_control"
    )
    encoder = getattr(client_module, encoder_name)
    notification = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x12, 50, 0, 100, 0, 25, 0, 90))
        if group == "output"
        else bytes((0xA1, 2, 0, 0, 0x03, 0x11)),
    )

    def encode_and_notify(*args, **kwargs) -> bytes:
        client._notification_handler(FakeCharacteristic(), bytearray(notification))
        return encoder(*args, **kwargs)

    monkeypatch.setattr(client_module, encoder_name, encode_and_notify)
    command = client.async_set_ac if group == "output" else client.async_set_eco
    await command(True)
    pending = (
        client._pending_output_transaction
        if group == "output"
        else client._pending_settings_transaction
    )
    assert pending is not None
    assert pending.source_version == 1
    assert pending.phase is client_module.TransactionPhase.AWAITING_CONFIRMATION
    client._notification_handler(FakeCharacteristic(), bytearray(notification))
    assert client._pending_output_transaction is None
    assert client._pending_settings_transaction is None


@pytest.mark.asyncio
async def test_sequential_output_commands_use_confirmed_snapshot(
    notification_builder,
) -> None:
    client, fake = _connected_client()
    client._status = _status()
    client._status_monotonic = asyncio.get_running_loop().time()

    await client.async_set_ac(True)
    matching = notification_builder(0x01, bytes((0x12, 50, 0, 100, 0, 25, 0, 90)))
    client._notification_handler(FakeCharacteristic(), bytearray(matching))
    await client.async_set_dc(True)

    assert fake.writes[0][7] == 0x22
    assert fake.writes[1][7] == 0x23


@pytest.mark.asyncio
async def test_mixed_feature_profile_guards_writes_and_preserves_sibling_bits(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder,
) -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status(raw_flags=0x10)
    client._status_monotonic = now
    client._settings = _settings(raw_flags=0xA0)
    client._settings_monotonic = now
    original_capability = client_module.model_feature_capability
    allowed = {
        client_module.ModelFeature.AC_OUTPUT,
        client_module.ModelFeature.ECO_MODE,
    }

    def mixed_capability(support, feature):
        capability = original_capability(support, feature)
        return replace(
            capability,
            production_authorized=feature in allowed,
            physical_presence=client_module.PhysicalPresence.PRESENT,
        )

    monkeypatch.setattr(client_module, "model_feature_capability", mixed_capability)
    with pytest.raises(client_module.StateUnavailableError):
        await client.async_set_dc(False)  # Denied no-op must be checked before no-op.
    with pytest.raises(client_module.StateUnavailableError):
        await client.async_set_dc(True)
    with pytest.raises(client_module.StateUnavailableError):
        await client.async_set_work_mode(WorkMode.MUTE)
    assert fake.writes == []

    await client.async_set_ac(True)
    assert fake.writes[-1][7] == 0x22  # Preserve the echoed light bit 0x20.
    pending = client._pending_output_transaction
    assert pending is not None
    assert pending.phase is client_module.TransactionPhase.AWAITING_CONFIRMATION
    output_confirmation = notification_builder(
        0x01, bytes((0x12, 50, 0, 100, 0, 25, 0, 0x12))
    )
    client._notification_handler(FakeCharacteristic(), bytearray(output_confirmation))
    assert client._pending_output_transaction is None
    client._status = _status(ac_enabled=False, raw_flags=0x10)
    client._status_monotonic = asyncio.get_running_loop().time()
    await client.async_set_eco(True)
    assert fake.writes[-1][7] == 0xA1  # Preserve unrelated settings bits.
    pending = client._pending_settings_transaction
    assert pending is not None
    assert pending.phase is client_module.TransactionPhase.AWAITING_CONFIRMATION
    settings_confirmation = notification_builder(
        0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11))
    )
    client._notification_handler(FakeCharacteristic(), bytearray(settings_confirmation))
    assert client._pending_settings_transaction is None


@pytest.mark.asyncio
async def test_stale_status_notification_does_not_clear_pending_output_transaction(
    status_frame: bytes,
) -> None:
    client, fake = _connected_client()
    client._status = _status(dc_enabled=False, ac_enabled=False, light_enabled=True)
    client._status_monotonic = asyncio.get_running_loop().time()

    await client.async_set_ac(True)
    client._notification_handler(FakeCharacteristic(), bytearray(status_frame))
    with pytest.raises(client_module.StateUnavailableError, match="confirmation"):
        await client.async_set_dc(True)

    assert fake.writes[0][7] == 0x22
    assert len(fake.writes) == 1
    assert client._pending_output_transaction is not None


@pytest.mark.asyncio
async def test_consecutive_output_commands_handle_delayed_and_duplicate_confirmations(
    notification_builder,
) -> None:
    client, fake = _connected_client()
    client._status = _status(dc_enabled=False, ac_enabled=False, light_enabled=False)
    client._status_monotonic = asyncio.get_running_loop().time()

    await client.async_set_ac(True)
    with pytest.raises(client_module.StateUnavailableError, match="confirmation"):
        await client.async_set_dc(True)
    ac_only = notification_builder(
        0x01, bytes((0x02, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78))
    )
    client._notification_handler(FakeCharacteristic(), bytearray(ac_only))
    await client.async_set_dc(True)

    pending = client._pending_output_transaction
    assert pending is not None
    assert pending.target_ac is True
    assert pending.target_dc is True
    assert pending.target_light is False

    contradictory = notification_builder(
        0x01,
        bytes((0x02, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
    )
    client._notification_handler(FakeCharacteristic(), bytearray(contradictory))
    assert client._pending_output_transaction is not None

    matching = notification_builder(
        0x01,
        bytes((0x03, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
    )
    client._notification_handler(FakeCharacteristic(), bytearray(matching))
    assert client._pending_output_transaction is None

    client._notification_handler(FakeCharacteristic(), bytearray(matching))
    assert client._pending_output_transaction is None

    await client.async_set_light(True)
    assert fake.writes[-1][7] == 0x23


@pytest.mark.asyncio
async def test_output_timeout_blocks_dependent_writes_until_fresh_status(
    status_frame: bytes,
) -> None:
    client, fake = _connected_client()
    client._status = _status(dc_enabled=False, ac_enabled=False, light_enabled=True)
    client._status_monotonic = asyncio.get_running_loop().time()

    await client.async_set_ac(True)
    pending = client._pending_output_transaction
    assert pending is not None
    client._pending_output_transaction = replace(
        pending,
        confirm_deadline_monotonic=asyncio.get_running_loop().time() - 1,
    )

    with pytest.raises(client_module.StateUnavailableError, match="timed out"):
        await client.async_set_dc(True)

    client._notification_handler(FakeCharacteristic(), bytearray(status_frame))
    await client.async_set_dc(False)
    assert len(fake.writes) == 2


def test_snapshot_guards_reject_disconnected_state() -> None:
    client, _ = _connected_client()
    client._connected = False

    with pytest.raises(client_module.StateUnavailableError, match="fresh status"):
        client._safe_output_snapshot()
    with pytest.raises(client_module.StateUnavailableError, match="fresh settings"):
        client._safe_settings_snapshot()

    client._connected = True
    client._settings_monotonic = None
    with pytest.raises(client_module.StateUnavailableError, match="fresh settings"):
        client._safe_settings_snapshot()


def test_settings_revision_is_not_fresh_outside_current_gatt_session() -> None:
    client, _ = _connected_client()
    assert client._settings_are_fresh()

    client._disconnect_event.set()
    assert not client._settings_are_fresh()
    client._disconnect_event.clear()

    client._connected = False
    assert not client._settings_are_fresh()
    client._connected = True

    client._settings_monotonic = monotonic() - client.options.settings_stale_timeout - 1
    assert not client._settings_are_fresh()


@pytest.mark.asyncio
async def test_output_command_requires_fresh_status() -> None:
    client, _ = _connected_client()
    client._status = _status()
    client._status_monotonic = (
        asyncio.get_running_loop().time() - client.options.stale_timeout - 1
    )

    with pytest.raises(client_module.StateUnavailableError, match="fresh status"):
        await client.async_set_ac(True)


@pytest.mark.asyncio
async def test_output_command_rejects_unknown_status_bits_on_verified_profile() -> None:
    client, _ = _connected_client()
    client._settings = _settings(hardware_version="0.3", raw_hardware_version=0x03)
    client._settings_monotonic = asyncio.get_running_loop().time()
    client._status = _status(raw_flags=0x14)
    client._status_monotonic = asyncio.get_running_loop().time()

    with pytest.raises(client_module.StateUnavailableError, match="unknown flag bits"):
        await client.async_set_ac(True)


@pytest.mark.asyncio
async def test_sequential_settings_commands_preserve_unknown_bits(
    notification_builder,
) -> None:
    client, fake = _connected_client()
    client._settings = _settings()
    client._settings_monotonic = asyncio.get_running_loop().time()

    await client.async_set_eco(True)
    matching = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(FakeCharacteristic(), bytearray(matching))
    await client.async_set_work_mode(WorkMode.FAST)

    assert fake.writes[0][7] == 0xA1
    assert fake.writes[1][7] == 0xA5
    assert fake.writes[1][8] == 2


@pytest.mark.asyncio
async def test_consecutive_settings_commands_handle_contradictory_and_duplicate_confirmations(
    notification_builder,
) -> None:
    client, _ = _connected_client()
    client._settings = _settings()
    client._settings_monotonic = asyncio.get_running_loop().time()

    await client.async_set_eco(True)
    with pytest.raises(client_module.StateUnavailableError, match="confirmation"):
        await client.async_set_work_mode(WorkMode.FAST)
    eco_only = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(FakeCharacteristic(), bytearray(eco_only))
    await client.async_set_work_mode(WorkMode.FAST)

    pending = client._pending_settings_transaction
    assert pending is not None
    assert pending.target.eco_enabled is True
    assert pending.target.work_mode is WorkMode.FAST

    contradictory = notification_builder(
        0x03,
        bytes((0xA1, 2, 0x00, 0x00, 0x03, 0x11)),
    )
    client._notification_handler(FakeCharacteristic(), bytearray(contradictory))
    assert client._pending_settings_transaction is not None

    matching = notification_builder(
        0x03,
        bytes((0xA5, 2, 0x00, 0x00, 0x03, 0x11)),
    )
    client._notification_handler(FakeCharacteristic(), bytearray(matching))
    assert client._pending_settings_transaction is None

    client._notification_handler(FakeCharacteristic(), bytearray(matching))
    assert client._pending_settings_transaction is None


@pytest.mark.asyncio
async def test_multiple_clients_keep_transactions_isolated(
    notification_builder,
) -> None:
    first, _ = _connected_client()
    second, _ = _connected_client()
    first._status = _status(dc_enabled=False, ac_enabled=False, light_enabled=False)
    second._status = _status(dc_enabled=False, ac_enabled=False, light_enabled=False)
    now = asyncio.get_running_loop().time()
    first._status_monotonic = now
    second._status_monotonic = now

    await first.async_set_ac(True)
    await second.async_set_dc(True)

    assert first._pending_output_transaction is not None
    assert second._pending_output_transaction is not None

    ac_only = notification_builder(
        0x01,
        bytes((0x02, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
    )
    dc_only = notification_builder(
        0x01,
        bytes((0x01, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
    )

    first._notification_handler(FakeCharacteristic(), bytearray(ac_only))
    assert first._pending_output_transaction is None
    assert second._pending_output_transaction is not None

    second._notification_handler(FakeCharacteristic(), bytearray(dc_only))
    assert second._pending_output_transaction is None


@pytest.mark.asyncio
async def test_settings_command_requires_fresh_settings() -> None:
    client, fake = _connected_client()
    client._settings_monotonic = None

    with pytest.raises(client_module.StateUnavailableError):
        await client.async_set_eco(True)
    assert not fake.writes


@pytest.mark.asyncio
async def test_settings_command_rejects_reserved_work_mode_on_verified_profile() -> (
    None
):
    client, _ = _connected_client()
    client._settings = _settings(
        hardware_version="0.3",
        raw_hardware_version=0x03,
        work_mode=None,
    )
    client._settings_monotonic = asyncio.get_running_loop().time()

    with pytest.raises(client_module.StateUnavailableError, match="reserved work mode"):
        await client.async_set_eco(True)


@pytest.mark.asyncio
async def test_settings_command_rejects_unsupported_timeout_on_verified_profile() -> (
    None
):
    client, _ = _connected_client()
    client._settings = _settings(
        hardware_version="0.3",
        raw_hardware_version=0x03,
        eco_timeout_hours=9,
    )
    client._settings_monotonic = asyncio.get_running_loop().time()

    with pytest.raises(
        client_module.StateUnavailableError, match="unsupported ECO timeout"
    ):
        await client.async_set_eco(True)


@pytest.mark.asyncio
async def test_car_charger_must_be_explicitly_enabled() -> None:
    client, _ = _connected_client()
    client._settings = _settings()
    client._settings_monotonic = asyncio.get_running_loop().time()

    with pytest.raises(client_module.StateUnavailableError, match="disabled"):
        await client.async_set_car_charger(True)


@pytest.mark.asyncio
async def test_car_charger_enabled_option() -> None:
    options = ConnectionOptions(enable_car_charger=True)
    client, fake = _connected_client(options)
    client._settings = _settings()
    client._settings_monotonic = asyncio.get_running_loop().time()

    await client.async_set_car_charger(True)

    assert fake.writes[-1][7] == 0xB0


@pytest.mark.asyncio
async def test_write_commands_are_rejected_for_read_only_profiles() -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings = _settings(hardware_version="1.0", raw_hardware_version=0x10)
    client._settings_monotonic = now

    try:
        with pytest.raises(
            client_module.StateUnavailableError,
            match="Unsupported output command for active model profile",
        ):
            await client.async_set_ac(True)
        with pytest.raises(
            client_module.StateUnavailableError,
            match="Unsupported settings command for active model profile",
        ):
            await client.async_set_eco(True)
        with pytest.raises(
            client_module.StateUnavailableError,
            match="Unsupported settings keepalive command for active model profile",
        ):
            await client.async_send_settings_keepalive()
    finally:
        assert fake.writes == [], "read-only profile attempted a GATT write"

    assert fake.writes == []


@pytest.mark.asyncio
async def test_runtime_profile_downgrade_blocks_subsequent_writes() -> None:
    client, fake = _connected_client()
    now = asyncio.get_running_loop().time()
    client._status = _status()
    client._status_monotonic = now
    client._settings = _settings(hardware_version="0.3", raw_hardware_version=0x03)
    client._settings_monotonic = now

    await client.async_set_ac(True)
    assert len(fake.writes) == 1

    client._status = _status(ac_enabled=True)
    client._status_monotonic = asyncio.get_running_loop().time()
    client._settings = _settings(hardware_version="1.0", raw_hardware_version=0x10)
    client._settings_monotonic = asyncio.get_running_loop().time()
    client._pending_output_transaction = None
    client._pending_settings_transaction = None

    with pytest.raises(client_module.StateUnavailableError, match="Unsupported output"):
        await client.async_set_dc(True)
    with pytest.raises(
        client_module.StateUnavailableError,
        match="Unsupported settings command",
    ):
        await client.async_set_eco(False)

    assert len(fake.writes) == 1


@pytest.mark.asyncio
async def test_settings_keepalive_reuses_raw_snapshot() -> None:
    client, fake = _connected_client()
    client._settings = _settings(raw_flags=0xE4, eco_timeout_hours=6)
    client._settings_monotonic = asyncio.get_running_loop().time()

    await client.async_send_settings_keepalive()

    assert fake.writes[-1][7:9] == bytes((0xE4, 6))


@pytest.mark.asyncio
async def test_output_write_does_not_update_settings_keepalive_activity() -> None:
    options = ConnectionOptions(settings_keepalive=True)
    client, _ = _connected_client(options)
    client._status = _status(dc_enabled=False, ac_enabled=False, light_enabled=False)
    client._status_monotonic = asyncio.get_running_loop().time()
    client._initial_settings_keepalive_pending = True
    client._last_settings_keepalive_monotonic = None

    await client.async_set_ac(True)

    assert client._initial_settings_keepalive_pending is True
    assert client._last_settings_keepalive_monotonic is None


@pytest.mark.asyncio
async def test_settings_write_updates_settings_keepalive_activity() -> None:
    options = ConnectionOptions(settings_keepalive=True)
    client, _ = _connected_client(options)
    client._settings = _settings(eco_enabled=False)
    client._settings_monotonic = asyncio.get_running_loop().time()
    client._initial_settings_keepalive_pending = True
    client._last_settings_keepalive_monotonic = None

    await client.async_set_eco(True)

    assert client._initial_settings_keepalive_pending is False
    assert client._last_settings_keepalive_monotonic is not None


@pytest.mark.asyncio
async def test_status_request_records_write() -> None:
    client, fake = _connected_client()

    await client.async_request_status()

    assert fake.writes == [bytes.fromhex("A5 65 B1 00 01 06 01 00 00 00 00 00")]
    assert client._last_status_request_monotonic is not None


@pytest.mark.asyncio
async def test_write_rejects_disconnected_client() -> None:
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="R600",
        options=ConnectionOptions(),
    )

    with pytest.raises(NotConnectedError):
        await client.async_request_status()


@pytest.mark.asyncio
async def test_write_error_updates_statistics_and_reconnect_event() -> None:
    client, fake = _connected_client()
    fake.raise_on_write = FakeBleakError("radio failed")

    with pytest.raises(FakeBleakError):
        await client.async_request_status()

    assert client.snapshot().statistics.write_errors == 1
    assert client._disconnect_event.is_set()
    assert "radio failed" in (client.snapshot().last_error or "")


@pytest.mark.asyncio
async def test_command_builders_require_active_session_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _connected_client()
    client._status = _status()
    client._settings = _settings()
    client._status_monotonic = asyncio.get_running_loop().time()
    client._settings_monotonic = asyncio.get_running_loop().time()
    client._active_session_generation = None

    async def no_write(_frame: bytes) -> None:
        return None

    monkeypatch.setattr(client, "_write_frame_unlocked", no_write)

    with pytest.raises(NotConnectedError, match="not connected"):
        await client.async_set_ac(True)
    with pytest.raises(NotConnectedError, match="not connected"):
        await client.async_set_eco(True)
    with pytest.raises(NotConnectedError, match="not connected"):
        await client.async_send_settings_keepalive()


def test_ambiguous_blocked_state_rejects_writes_until_next_version() -> None:
    client, _ = _connected_client()
    now = monotonic()
    client._status = _status()
    client._status_monotonic = now
    client._status_version = 1
    client._output_blocked_until_version = 2

    with pytest.raises(client_module.StateUnavailableError, match="ambiguous"):
        client._safe_output_snapshot()

    client._settings = _settings()
    client._settings_monotonic = now
    client._settings_version = 1
    client._settings_blocked_until_version = 2

    with pytest.raises(client_module.StateUnavailableError, match="ambiguous"):
        client._safe_settings_snapshot()


def test_notification_handler_updates_pending_transaction_error_paths(
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    client, _ = _connected_client()
    now = monotonic()

    client._pending_output_transaction = client_module.PendingOutputTransaction(
        session_generation=2,
        source_version=1,
        target_dc=True,
        target_ac=True,
        target_light=True,
        sent_monotonic=now,
        confirm_deadline_monotonic=now + 10,
    )
    client._notification_handler(FakeCharacteristic(), bytearray(status_frame))
    assert client._pending_output_transaction is None

    client._pending_output_transaction = client_module.PendingOutputTransaction(
        session_generation=1,
        source_version=1,
        target_dc=True,
        target_ac=True,
        target_light=True,
        sent_monotonic=now - 20,
        confirm_deadline_monotonic=now - 10,
    )
    client._notification_handler(FakeCharacteristic(), bytearray(status_frame))
    assert client._pending_output_transaction is None
    assert client._output_blocked_until_version is not None

    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=2,
        source_version=1,
        target=_settings(),
        sent_monotonic=now,
        confirm_deadline_monotonic=now + 10,
    )
    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))
    assert client._pending_settings_transaction is None

    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=1,
        source_version=1,
        target=_settings(),
        sent_monotonic=now - 20,
        confirm_deadline_monotonic=now - 10,
    )
    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))
    assert client._pending_settings_transaction is None
    assert client._settings_blocked_until_version is not None


def test_notification_handler_clears_pending_transactions_on_exact_match(
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    client, _ = _connected_client()
    now = monotonic()

    client._notification_handler(FakeCharacteristic(), bytearray(status_frame))
    assert client._status is not None
    client._pending_output_transaction = client_module.PendingOutputTransaction(
        session_generation=1,
        source_version=client._status_version,
        target_dc=client._status.dc_enabled,
        target_ac=client._status.ac_enabled,
        target_light=client._status.light_enabled,
        sent_monotonic=now,
        confirm_deadline_monotonic=now + 10,
    )
    client._notification_handler(FakeCharacteristic(), bytearray(status_frame))
    assert client._pending_output_transaction is None

    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))
    assert client._settings is not None
    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=1,
        source_version=client._settings_version,
        target=client._settings,
        sent_monotonic=now,
        confirm_deadline_monotonic=now + 10,
    )
    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))
    assert client._pending_settings_transaction is None


def test_notification_handler_keeps_pending_settings_when_confirmation_mismatches(
    settings_frame: bytes,
) -> None:
    client, _ = _connected_client()
    now = monotonic()

    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=1,
        source_version=1,
        target=_settings(raw_flags=0xFF),
        sent_monotonic=now,
        confirm_deadline_monotonic=now + 10,
    )
    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))

    assert client._pending_settings_transaction is not None


@pytest.mark.asyncio
async def test_callback_factories_ignore_stale_generation_and_client_mismatch(
    status_frame: bytes,
) -> None:
    client, _ = _connected_client()
    loop = asyncio.get_running_loop()
    first = FakeClient()
    second = FakeClient()

    client._loop = loop
    client._client = first
    client._active_session_generation = 1

    stale_disconnect = client._make_disconnected_callback(2)
    stale_disconnect(first)
    await asyncio.sleep(0)
    assert not client._disconnect_event.is_set()

    wrong_client_disconnect = client._make_disconnected_callback(1)
    wrong_client_disconnect(second)
    await asyncio.sleep(0)
    assert not client._disconnect_event.is_set()

    stale_notify = client._make_notification_handler(2, first)
    stale_notify(FakeCharacteristic(), bytearray(status_frame))
    assert client._status is None

    wrong_client_notify = client._make_notification_handler(1, second)
    wrong_client_notify(FakeCharacteristic(), bytearray(status_frame))
    assert client._status is None


def test_callback_factory_ignores_disconnect_when_loop_is_missing() -> None:
    client, _ = _connected_client()
    client._loop = None
    client._client = FakeClient()
    client._active_session_generation = 1

    callback = client._make_disconnected_callback(1)
    callback(client._client)

    assert not client._disconnect_event.is_set()


@pytest.mark.asyncio
async def test_write_rejects_session_change_after_transport_write() -> None:
    client, fake = _connected_client()

    async def write_and_swap(*args, **kwargs) -> None:
        del args, kwargs
        client._active_session_generation = 2

    fake.write_gatt_char = write_and_swap  # type: ignore[method-assign]

    with pytest.raises(NotConnectedError, match="session changed"):
        await client._write_frame_unlocked(b"test")


@pytest.mark.asyncio
async def test_notification_updates_status_settings_and_counters(
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    client, _ = _connected_client()
    callbacks = 0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    client.set_update_callback(update)
    client._notification_handler(FakeCharacteristic(), bytearray(status_frame))
    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))
    snapshot = client.snapshot()

    assert snapshot.status is not None
    assert snapshot.settings is not None
    assert snapshot.statistics.notifications == 2
    assert snapshot.statistics.valid_packets == 2
    assert client._ready_event.is_set()
    assert callbacks == 2


def test_fragmented_extended_status_cannot_supply_fresh_client_state(
    notification_builder,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    client, _ = _connected_client()
    client._loop_time = lambda: 100.0
    original_settings = client._settings
    original_status_version = client._status_version
    original_settings_version = client._settings_version
    outer_status = bytes((0x00, 50, 0, 0, 0, 0, 0, 120))
    payload = (outer_status + status_frame + settings_frame).ljust(128, b"\x00")
    outer_frame = notification_builder(0x01, payload)
    cut = 7 + len(outer_status) + len(status_frame) + len(settings_frame)

    client._notification_handler(FakeCharacteristic(), bytearray(outer_frame[:cut]))

    assert client._status is None
    assert client._settings is original_settings
    assert client._status_version == original_status_version
    assert client._settings_version == original_settings_version
    assert client.snapshot().statistics.valid_packets == 0
    with pytest.raises(client_module.StateUnavailableError):
        client._safe_output_snapshot()

    client._notification_handler(FakeCharacteristic(), bytearray(outer_frame[cut:]))

    assert client._status is not None
    assert client._status.battery_percent == 50
    assert client._settings is original_settings
    assert client._status_version == original_status_version + 1
    assert client._settings_version == original_settings_version
    assert client.snapshot().statistics.valid_packets == 1
    assert client._safe_output_snapshot() == (False, False, False)


def test_recovered_statuses_update_client_freshness_once(
    notification_builder,
) -> None:
    client, _ = _connected_client()
    now = [100.0]
    client._loop_time = lambda: now[0]
    invalid_prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    first_status = bytes.fromhex("A5 65 B1 00 01 08 01 00 32 00 64 00 32 00 78 65")
    second_status = notification_builder(
        0x01,
        bytes((0x00, 62, 0, 155, 0, 44, 0, 90)),
    )
    split = len(second_status) // 2

    client._notification_handler(
        FakeCharacteristic(),
        bytearray(invalid_prefix + first_status + second_status[:split]),
    )
    assert client._status is None
    assert client._status_version == 0
    assert client.snapshot().statistics.valid_packets == 0

    client._notification_handler(FakeCharacteristic(), bytearray(second_status[split:]))
    assert client._status is not None
    assert client._status.battery_percent == 62
    assert client._status_version == 2
    assert client._session_status_notification_count == 2
    assert client._status_monotonic == 100.0
    assert client.snapshot().statistics.valid_packets == 2

    now[0] = 101.0
    next_status = notification_builder(
        0x01,
        bytes((0x10, 41, 0, 75, 0, 25, 0, 60)),
    )
    client._notification_handler(FakeCharacteristic(), bytearray(next_status))
    assert client._status.battery_percent == 41
    assert client._status_version == 3
    assert client._session_status_notification_count == 3
    assert client._status_monotonic == 101.0
    assert client.snapshot().statistics.valid_packets == 3


def test_invalid_notification_updates_protocol_errors(status_frame: bytes) -> None:
    client, _ = _connected_client()
    invalid = bytearray(status_frame)
    invalid[-1] ^= 1

    client._notification_handler(FakeCharacteristic(), invalid)

    assert client.snapshot().statistics.parser_discards == len(status_frame)
    assert client.snapshot().statistics.protocol_errors == 1
    assert client.snapshot().statistics.valid_packets == 0


def test_noise_notification_updates_only_parser_discards(status_frame: bytes) -> None:
    client, _ = _connected_client()

    client._notification_handler(
        FakeCharacteristic(), bytearray(b"noise" + status_frame)
    )

    assert client.snapshot().statistics.parser_discards == len(b"noise")
    assert client.snapshot().statistics.protocol_errors == 0
    assert client.snapshot().statistics.valid_packets == 1


@pytest.mark.asyncio
async def test_device_name_notification_updates_name(notification_builder) -> None:
    client, _ = _connected_client()
    frame = notification_builder(0x35, b"Living room R600")

    client._notification_handler(FakeCharacteristic(), bytearray(frame))

    assert client.advertised_name == "Living room R600"


@pytest.mark.asyncio
async def test_device_name_notification_ignores_empty_name(
    notification_builder,
) -> None:
    client, _ = _connected_client()
    original_name = client.advertised_name
    frame = notification_builder(0x35, b"\x00\x00")

    client._notification_handler(FakeCharacteristic(), bytearray(frame))

    assert client.advertised_name == original_name


def test_notification_handler_without_packets_or_discards_skips_emit_update() -> None:
    class IdleDecoder:
        def __init__(self) -> None:
            self.discarded_frames = 0
            self.discarded_bytes = 0

        def feed(self, data: bytearray) -> list[object]:
            del data
            return []

    client, _ = _connected_client()
    callbacks = 0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    client._decoder = IdleDecoder()  # type: ignore[assignment]
    client.set_update_callback(update)
    client._notification_handler(FakeCharacteristic(), bytearray(b"noop"))

    assert callbacks == 0


def test_notification_handler_with_only_byte_discards_emits_update() -> None:
    class ByteDiscardDecoder:
        def __init__(self) -> None:
            self.discarded_frames = 0
            self.discarded_bytes = 0

        def feed(self, data: bytearray) -> list[object]:
            self.discarded_bytes += len(data)
            return []

    client, _ = _connected_client()
    callbacks = 0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    client._decoder = ByteDiscardDecoder()  # type: ignore[assignment]
    client.set_update_callback(update)
    client._notification_handler(FakeCharacteristic(), bytearray(b"noop"))

    assert callbacks == 1
    assert client.snapshot().statistics.parser_discards == len(b"noop")
    assert client.snapshot().statistics.protocol_errors == 0


def test_update_advertisement_emits_only_on_change() -> None:
    client, _ = _connected_client()
    callbacks = 0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    client.set_update_callback(update)
    info = SimpleNamespace(name="R600 New", rssi=-61)
    client.update_advertisement(info)
    client.update_advertisement(info)

    assert client.advertised_name == "R600 New"
    assert client.snapshot().rssi == -61
    assert callbacks == 1
    assert client._advertisement_generation == 2
    assert client._advertisement_event.is_set()


@pytest.mark.parametrize(
    "advertised_name",
    [None, "", "AA:BB:CC:DD:EE:FF", "ALLPOWERS", "BLE power station"],
)
@pytest.mark.parametrize("model_identity", ["AP R600 V2.0", "VOLIX P1800"])
def test_restart_identity_survives_unreliable_advertisements(
    model_identity: str,
    advertised_name: str | None,
) -> None:
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name=model_identity,
        device_identity=model_identity,
        options=ConnectionOptions(),
    )
    client._connected = True
    client._settings = _settings()
    client._settings_monotonic = monotonic()

    client.update_advertisement(SimpleNamespace(name=advertised_name, rssi=-55))

    support = client._runtime_model_support()
    assert support.verified
    assert support.profile == "r600-hw-0.3"
    assert support.capabilities.write_output_controls


@pytest.mark.asyncio
async def test_non_identifying_device_name_notification_preserves_identity(
    notification_builder,
) -> None:
    client, _ = _connected_client()
    persisted: list[str] = []
    client._model_identity_callback = persisted.append
    frame = notification_builder(0x35, b"Kitchen")

    client._notification_handler(FakeCharacteristic(), bytearray(frame))

    support = client._runtime_model_support()
    assert support.verified
    assert support.profile == "r600-hw-0.3"
    assert not persisted


@pytest.mark.parametrize("device_name", ["AP R600 V2.0", "AP R600 V2.0 CE3A"])
def test_identifying_device_name_notification_persists_identity(
    device_name: str,
    notification_builder,
) -> None:
    client, _ = _connected_client()
    client._device_identity = ""
    persisted: list[str] = []
    client._model_identity_callback = persisted.append
    frame = notification_builder(0x35, device_name.encode())

    client._notification_handler(FakeCharacteristic(), bytearray(frame))

    assert persisted == ["R600"]
    assert client.snapshot().model_identity == "R600"


@pytest.mark.parametrize("device_name", ["AP R600 V2.0", "AP R600 V2.0 CE3A"])
def test_model_identity_persistence_waits_for_current_session_settings(
    device_name: str,
    notification_builder,
) -> None:
    client, _ = _connected_client()
    client._device_identity = ""
    client._settings_monotonic = None
    persisted: list[str] = []
    client._model_identity_callback = persisted.append

    client.update_advertisement(SimpleNamespace(name=device_name, rssi=-61))
    assert client.snapshot().model_identity == "R600"
    assert not persisted

    frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(FakeCharacteristic(), bytearray(frame))

    assert persisted == ["R600"]


@pytest.mark.parametrize(
    "stored_name", [None, "", "AA:BB:CC:DD:EE:FF", "Station Patio"]
)
def test_unverified_stored_identity_stays_read_only_until_valid_name(
    stored_name: str | None,
) -> None:
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name=stored_name or "",
        device_identity=stored_name,
        options=ConnectionOptions(),
    )
    client._connected = True
    client._settings = _settings()
    client._settings_monotonic = monotonic()

    assert not client._runtime_model_support().capabilities.write_output_controls

    client.update_advertisement(SimpleNamespace(name="AP R600 V2.0", rssi=-55))

    support = client._runtime_model_support()
    assert support.verified
    assert support.capabilities.write_output_controls


def test_contradictory_model_advertisement_is_read_only_until_resolved() -> None:
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="AP R600 V2.0",
        device_identity="AP R600 V2.0",
        options=ConnectionOptions(),
    )
    client._connected = True
    client._settings = _settings()
    client._settings_monotonic = monotonic()

    client.update_advertisement(SimpleNamespace(name="AP S300", rssi=-55))
    assert client.snapshot().model_identity == "R600"
    assert client._identity_conflicted
    assert not client._runtime_model_support().capabilities.write_output_controls

    client.update_advertisement(SimpleNamespace(name="AP R600 V2.0", rssi=-55))
    assert not client._identity_conflicted
    assert client._runtime_model_support().capabilities.write_output_controls


@pytest.mark.parametrize(
    ("stored_identity", "contradictory_name"),
    [("R600", "VOLIX P1800"), ("VOLIX P1800", "R600")],
)
def test_verified_family_contradiction_stays_read_only_across_restart(
    stored_identity: str,
    contradictory_name: str,
    notification_builder,
) -> None:
    persisted = {"identity": stored_identity, "conflict": False}
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name=stored_identity,
        device_identity=stored_identity,
        options=ConnectionOptions(),
        model_identity_callback=lambda identity: persisted.update(identity=identity),
        identity_conflict_callback=lambda conflicted: persisted.update(
            conflict=conflicted
        ),
    )
    client._connected = True
    client._settings = _settings()
    client._settings_monotonic = monotonic()

    client.update_advertisement(SimpleNamespace(name=contradictory_name, rssi=-55))

    assert persisted == {"identity": stored_identity, "conflict": True}
    assert client.snapshot().model_identity == stored_identity
    assert not client._runtime_model_support().capabilities.write_output_controls

    restarted = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name=contradictory_name,
        device_identity=persisted["identity"],
        identity_conflicted=persisted["conflict"],
        options=ConnectionOptions(),
        model_identity_callback=lambda identity: persisted.update(identity=identity),
        identity_conflict_callback=lambda conflicted: persisted.update(
            conflict=conflicted
        ),
    )
    restarted._connected = True
    restarted.update_advertisement(SimpleNamespace(name="AA:BB:CC:DD:EE:FF", rssi=-54))
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    restarted._notification_handler(FakeCharacteristic(), bytearray(settings_frame))

    assert persisted == {"identity": stored_identity, "conflict": True}
    assert restarted.snapshot().model_identity == stored_identity
    assert not restarted._runtime_model_support().capabilities.write_output_controls

    restarted.update_advertisement(SimpleNamespace(name=stored_identity, rssi=-54))
    assert persisted == {"identity": stored_identity, "conflict": False}
    assert restarted._runtime_model_support().capabilities.write_output_controls


@pytest.mark.parametrize("contradiction", ["AP S300", "AP S500", "AP S700"])
def test_identity_conflict_persists_across_restart_and_recovers_safely(
    contradiction: str,
    notification_builder,
) -> None:
    persisted = {"identity": "R600", "conflict": False}
    first_client, _ = _connected_client()
    first_client._model_identity_callback = lambda identity: persisted.update(
        identity=identity
    )
    first_client._identity_conflict_callback = lambda conflicted: persisted.update(
        conflict=conflicted
    )

    first_client.update_advertisement(SimpleNamespace(name=contradiction, rssi=-55))

    assert first_client.snapshot().model_identity == "R600"
    assert persisted == {"identity": "R600", "conflict": True}
    assert not first_client._runtime_model_support().capabilities.write_output_controls

    restarted = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name=contradiction,
        device_identity=persisted["identity"],
        identity_conflicted=persisted["conflict"],
        model_identity_callback=lambda identity: persisted.update(identity=identity),
        identity_conflict_callback=lambda conflicted: persisted.update(
            conflict=conflicted
        ),
        options=ConnectionOptions(),
    )
    restarted._connected = True
    restarted._active_session_generation = 2
    restarted.update_advertisement(SimpleNamespace(name="AA:BB:CC:DD:EE:FF", rssi=-54))
    assert restarted.snapshot().model_identity == "R600"
    assert not restarted._runtime_model_support().capabilities.write_output_controls

    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    restarted._notification_handler(FakeCharacteristic(), bytearray(settings_frame))
    assert restarted._identity_conflicted
    restarted.update_advertisement(SimpleNamespace(name="AP R600 V2.0", rssi=-54))

    assert persisted == {"identity": "R600", "conflict": False}
    assert restarted.snapshot().model_identity == "R600"
    assert restarted._runtime_model_support().capabilities.write_output_controls


def test_new_rejected_observation_invalidates_pending_supported_identity(
    notification_builder,
) -> None:
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        options=ConnectionOptions(),
    )
    client._connected = True

    client.update_advertisement(SimpleNamespace(name="AP S500", rssi=-55))
    client.update_advertisement(SimpleNamespace(name="AP R600 V2.0", rssi=-55))
    client.update_advertisement(SimpleNamespace(name="AP S500", rssi=-55))

    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))

    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    support = client._runtime_model_support()
    assert not support.capabilities.write_output_controls
    assert not support.capabilities.write_settings_controls


def test_preconnection_identity_candidate_binds_to_next_gatt_session(
    notification_builder,
) -> None:
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        identity_conflicted=True,
        options=ConnectionOptions(),
    )
    client._observe_model_identity("AP R600 V2.0")

    generation = client._activate_session_generation()

    assert client._pending_model_identity_generation == generation
    client._connected = True
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))

    assert client.snapshot().model_identity == "R600"
    assert not client.snapshot().identity_conflicted
    assert client._runtime_model_support().capabilities.write_output_controls


def test_pending_identity_from_previous_gatt_session_is_discarded(
    notification_builder,
) -> None:
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        identity_conflicted=True,
        options=ConnectionOptions(),
    )
    client._session_generation_counter = 1
    client._active_session_generation = 1
    client._pending_model_identity = "R600"
    client._pending_model_identity_generation = 1

    client._activate_session_generation()

    assert client._pending_model_identity is None
    assert client._pending_model_identity_generation is None
    client._connected = True
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))

    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    assert not client._runtime_model_support().capabilities.write_output_controls
    assert not client._runtime_model_support().capabilities.write_settings_controls


def test_pending_identity_is_not_validated_by_a_different_gatt_generation(
    notification_builder,
) -> None:
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        identity_conflicted=True,
        options=ConnectionOptions(),
    )
    client._active_session_generation = 2
    client._pending_model_identity = "R600"
    client._pending_model_identity_generation = 1
    client._connected = True
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))

    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))

    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    assert not client._runtime_model_support().capabilities.write_output_controls
    assert not client._runtime_model_support().capabilities.write_settings_controls


@pytest.mark.parametrize("rejected_identity", ["AP S500", "AP S700"])
def test_first_rejected_identity_stays_recoverable_after_restart(
    rejected_identity: str,
    notification_builder,
) -> None:
    persisted = {"identity": "", "conflict": False}
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        model_identity_callback=lambda identity: persisted.update(identity=identity),
        identity_conflict_callback=lambda conflicted: persisted.update(
            conflict=conflicted
        ),
        options=ConnectionOptions(),
    )
    client._connected = True

    client.update_advertisement(SimpleNamespace(name=rejected_identity, rssi=-55))
    client.update_advertisement(SimpleNamespace(name=rejected_identity, rssi=-55))

    assert persisted == {"identity": "", "conflict": True}
    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    assert not client._runtime_model_support().capabilities.write_output_controls

    restarted = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        device_identity=persisted["identity"],
        identity_conflicted=persisted["conflict"],
        model_identity_callback=lambda identity: persisted.update(identity=identity),
        identity_conflict_callback=lambda conflicted: persisted.update(
            conflict=conflicted
        ),
        options=ConnectionOptions(),
    )
    restarted._connected = True
    restarted.update_advertisement(SimpleNamespace(name="AA:BB:CC:DD:EE:FF", rssi=-54))
    assert restarted.snapshot().model_identity == ""
    assert restarted.snapshot().identity_conflicted
    assert not restarted._runtime_model_support().capabilities.write_output_controls

    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    restarted._notification_handler(FakeCharacteristic(), bytearray(settings_frame))
    restarted.update_advertisement(SimpleNamespace(name="AP R600 V2.0", rssi=-54))

    assert persisted == {"identity": "R600", "conflict": False}
    assert restarted.snapshot().model_identity == "R600"
    assert not restarted.snapshot().identity_conflicted
    assert restarted._runtime_model_support().capabilities.write_output_controls


def test_first_rejected_identity_latches_without_persistence_callbacks() -> None:
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="ALLPOWERS power station",
        options=ConnectionOptions(),
    )

    client.update_advertisement(SimpleNamespace(name="AP S500", rssi=-55))

    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    assert not client._runtime_model_support().capabilities.write_output_controls


def test_missing_advertisement_does_not_promote_display_name() -> None:
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="AP R600 V2.0",
        device_identity="",
        options=ConnectionOptions(),
    )
    client._connected = True
    client._settings = _settings()
    client._settings_monotonic = monotonic()

    client.update_advertisement(SimpleNamespace(name=None, rssi=None))

    assert client.snapshot().advertised_name == "AP R600 V2.0"
    assert client.snapshot().model_identity == ""
    assert not client._runtime_model_support().capabilities.write_output_controls


def test_identity_only_advertisement_emits_update_and_persists_once() -> None:
    persisted: list[str] = []
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="AP R600 V2.0",
        device_identity="",
        model_identity_callback=persisted.append,
        options=ConnectionOptions(),
    )
    updates: list[None] = []
    client._connected = True
    client._rssi = -55
    client._settings = _settings()
    client._settings_monotonic = monotonic()
    client.set_update_callback(lambda: updates.append(None))
    service_info = SimpleNamespace(name="AP R600 V2.0", rssi=-55)

    client.update_advertisement(service_info)
    client.update_advertisement(service_info)

    assert persisted == ["R600"]
    assert len(updates) == 1
    assert client.snapshot().model_identity == "R600"


def test_equivalent_r600_names_share_identity_and_persist_once() -> None:
    persisted: list[str] = []
    client = AllpowersBLEClient(
        hass=object(),
        address="AA:BB:CC:DD:EE:FF",
        advertised_name="Unknown",
        device_identity="",
        model_identity_callback=persisted.append,
        options=ConnectionOptions(),
    )
    updates: list[None] = []
    client._connected = True
    client._settings = _settings()
    client._settings_monotonic = monotonic()
    client.set_update_callback(lambda: updates.append(None))

    for name in (
        "AP R600 V2.0",
        "ALLPOWERS R600",
        "allpowers r600",
        "allpowers r600",
    ):
        client.update_advertisement(SimpleNamespace(name=name, rssi=-55))

    assert persisted == ["R600"]
    assert client.snapshot().model_identity == "R600"
    assert client.snapshot().advertised_name == "allpowers r600"
    assert len(updates) == 3


@pytest.mark.asyncio
async def test_cached_revision_cannot_authorize_after_reconnect_before_settings(
    notification_builder,
) -> None:
    client, fake = _connected_client()
    client._session_hardware_revision = ("0.3", 0x03)
    client._activate_session_generation()
    assert client._session_hardware_revision is None
    client._settings_monotonic = None
    client._status = _status()
    client._status_monotonic = monotonic()
    status_frame = notification_builder(0x01, bytes((0x10, 50, 0, 100, 0, 25, 0, 90)))
    client._notification_handler(FakeCharacteristic(), bytearray(status_frame))

    assert not client._runtime_model_support().capabilities.write_output_controls
    with pytest.raises(client_module.StateUnavailableError):
        await client.async_set_ac(True)
    assert not fake.writes

    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))
    assert client._runtime_model_support().capabilities.write_output_controls

    await client._disconnect_client()
    assert client._session_hardware_revision is None
    assert not client._runtime_model_support().capabilities.write_output_controls


def test_verified_revision_survives_twenty_minutes_of_status_only_telemetry(
    notification_builder,
) -> None:
    client, _ = _connected_client()
    now = 100.0
    client._loop_time = lambda: now  # type: ignore[method-assign]
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    status_frame = notification_builder(0x01, bytes((0x10, 50, 0, 100, 0, 25, 0, 90)))

    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))
    client._notification_handler(FakeCharacteristic(), bytearray(status_frame))
    for _ in range(61):
        now += 20
        client._notification_handler(FakeCharacteristic(), bytearray(status_frame))

    assert now - client._settings_monotonic > 20 * 60
    assert not client._settings_are_fresh()
    assert client._runtime_model_support().capabilities.write_output_controls
    assert client._safe_output_snapshot() == (False, False, True)
    with pytest.raises(client_module.StateUnavailableError, match="fresh settings"):
        client._safe_settings_snapshot()


def test_update_advertisement_debounces_rssi_only_changes() -> None:
    client, _ = _connected_client()
    callbacks = 0
    now = 100.0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    def loop_time() -> float:
        return now

    client.set_update_callback(update)
    client._loop_time = loop_time  # type: ignore[method-assign]

    client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-60))
    assert callbacks == 1

    now += 1
    client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-61))
    assert callbacks == 1

    now += 1
    client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-63))
    assert callbacks == 2


def test_update_advertisement_publishes_rssi_after_max_interval() -> None:
    client, _ = _connected_client()
    callbacks = 0
    now = 10.0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    def loop_time() -> float:
        return now

    client.set_update_callback(update)
    client._loop_time = loop_time  # type: ignore[method-assign]

    client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-60))
    assert callbacks == 1

    now += 31.0
    client.update_advertisement(SimpleNamespace(name="ALLPOWERS R600", rssi=-61))
    assert callbacks == 2


def test_should_publish_rssi_handles_none_transitions() -> None:
    client, _ = _connected_client()
    now = 42.0

    def loop_time() -> float:
        return now

    client._loop_time = loop_time  # type: ignore[method-assign]

    assert client._should_publish_rssi(None) is False

    client._last_published_rssi = -60
    assert client._should_publish_rssi(None) is True
    assert client._last_published_rssi is None
    assert client._last_rssi_publish_monotonic == now


@pytest.mark.asyncio
async def test_apply_options_updates_snapshot_callback() -> None:
    client, _ = _connected_client()
    callbacks = 0

    def update() -> None:
        nonlocal callbacks
        callbacks += 1

    client.set_update_callback(update)
    options = ConnectionOptions(status_interval=15, stale_timeout=31)

    await client.async_apply_options(options)

    assert client.options == options
    assert callbacks == 1


@pytest.mark.asyncio
async def test_disconnect_client_updates_statistics() -> None:
    client, fake = _connected_client()

    await client._disconnect_client()

    assert fake.disconnect_calls == 1
    assert client.snapshot().connected is False
    assert client.snapshot().statistics.disconnects == 1
    assert client.snapshot().last_disconnected_at is not None


def _gatt_services(
    notify: FakeCharacteristic | None,
    write: FakeCharacteristic | None,
    *,
    present: bool = True,
) -> SimpleNamespace:
    """Model a GATT service with its own characteristics."""

    service = SimpleNamespace(
        get_characteristic=lambda uuid: {
            client_module.NOTIFY_UUID: notify,
            client_module.WRITE_UUID: write,
        }.get(uuid)
    )
    return SimpleNamespace(
        get_service=lambda uuid: (
            service if present and uuid == client_module.SERVICE_UUID else None
        ),
        get_characteristic=lambda uuid: {
            client_module.NOTIFY_UUID: notify,
            client_module.WRITE_UUID: write,
        }.get(uuid),
    )


def test_required_characteristics() -> None:
    notify = FakeCharacteristic(("notify",))
    write = FakeCharacteristic(("write-without-response",))
    fake = FakeClient()
    fake.services = _gatt_services(notify, write)
    assert client_module._required_characteristics(fake) == (notify, write)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("write_properties", "response"),
    [
        (("write",), True),
        (("write-without-response",), False),
        (("write", "write-without-response"), True),
    ],
)
async def test_status_and_control_writes_use_supported_mode(
    write_properties: tuple[str, ...],
    response: bool,
) -> None:
    client, fake = _connected_client()
    client._write_characteristic = FakeCharacteristic(write_properties)
    client._status = _status()
    now = asyncio.get_running_loop().time()
    client._status_monotonic = now
    client._settings_monotonic = now

    await client.async_request_status()
    await client.async_set_ac(True)

    assert fake.write_responses == [response, response]


def test_required_service_is_enforced() -> None:
    class Services:
        def get_service(self, uuid: str) -> None:
            del uuid
            return None

    fake = FakeClient()
    fake.services = Services()

    with pytest.raises(UnsupportedDeviceError, match="service"):
        client_module._required_characteristics(fake)


def test_required_characteristics_are_enforced() -> None:
    fake = FakeClient()
    fake.services = _gatt_services(None, None)
    with pytest.raises(UnsupportedDeviceError, match="characteristics"):
        client_module._required_characteristics(fake)
