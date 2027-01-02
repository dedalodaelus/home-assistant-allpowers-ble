"""Confirmed commands wait on production transactions over simulated R600 BLE."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.allpowers_ble.device_client import (
    confirmation as confirmation_module,
)
from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client.model_support import ModelFeature
from custom_components.allpowers_ble.device_client.models import (
    CommandUnconfirmedError,
    WriteNotAttemptedError,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import StateUnavailableError, WorkMode
from custom_components.allpowers_ble.device_client import transactions
from custom_components.allpowers_ble.device_client.confirmation import (
    ConfirmedOutcome,
    _Listener,
)
from custom_components.allpowers_ble.device_client.decisions.transactions import (
    TransactionEnd,
)
from tests._client_runtime.support import (
    connect_fake,
    connect_client_with_fake_transport,
    make_client,
)
from tests._support.r600_station import R600Station
from tests.helpers import settings, status


async def _connected(
    monkeypatch: pytest.MonkeyPatch,
    station: R600Station,
    options: ConnectionOptions | None = None,
) -> AllpowersBLEClient:
    loop = asyncio.get_running_loop()
    client = make_client(options)
    clock = [loop.time()]
    await connect_client_with_fake_transport(client, station, monkeypatch, clock)
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "feature",
        "value",
        "expected_frame",
        "output_flags",
        "settings_flags",
        "eco_timeout",
    ),
    [
        pytest.param(
            ModelFeature.AC_OUTPUT,
            True,
            "a56500b10101000372",
            0x03,
            0xA3,
            4,
            id="ac-preserves-dc-and-light",
        ),
        pytest.param(
            ModelFeature.DC_OUTPUT,
            False,
            "a56500b10101000071",
            0x00,
            0xA3,
            4,
            id="dc-preserves-ac-and-light",
        ),
        pytest.param(
            ModelFeature.LIGHT_OUTPUT,
            True,
            "a56500b10101002150",
            0x11,
            0xA3,
            4,
            id="light-command-bit-translates-to-status-bit",
        ),
        pytest.param(
            ModelFeature.ECO_MODE,
            False,
            "a56500b1010202a204d6",
            0x01,
            0xA2,
            4,
            id="eco-preserves-other-settings",
        ),
        pytest.param(
            ModelFeature.WORK_MODE,
            WorkMode.FAST,
            "a56500b1010202a504d1",
            0x01,
            0xA5,
            4,
            id="work-mode-preserves-other-settings",
        ),
        pytest.param(
            ModelFeature.ECO_TIMEOUT,
            6,
            "a56500b1010202a306d5",
            0x01,
            0xA3,
            6,
            id="eco-timeout-preserves-settings-bits",
        ),
        pytest.param(
            ModelFeature.CAR_CHARGER,
            True,
            "a56500b1010202b304c7",
            0x01,
            0xB3,
            4,
            id="opt-in-car-charger-preserves-other-settings",
        ),
    ],
)
async def test_confirmed_controls_send_exact_frames_and_preserve_siblings(
    monkeypatch: pytest.MonkeyPatch,
    feature: ModelFeature,
    value: bool | WorkMode | int,
    expected_frame: str,
    output_flags: int,
    settings_flags: int,
    eco_timeout: int,
) -> None:
    station = R600Station()
    options = ConnectionOptions(enable_car_charger=feature is ModelFeature.CAR_CHARGER)
    client = await _connected(monkeypatch, station, options)

    result = await client.async_execute_confirmed(feature, value)

    assert result is ConfirmedOutcome.CONFIRMED
    assert station.received_commands == [bytes.fromhex(expected_frame)]
    assert station.output_flags == output_flags
    assert station.settings_flags == settings_flags
    assert station.eco_timeout == eco_timeout


@pytest.mark.asyncio
async def test_confirmed_output_waits_for_current_session_telemetry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)

    task = asyncio.create_task(
        client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert task.done() is False
    assert station.received_commands == [bytes.fromhex("a56500b10101000372")]
    station.emit_status(0x03)

    assert await task is ConfirmedOutcome.CONFIRMED
    assert client.has_pending_transaction is False


@pytest.mark.asyncio
async def test_readiness_is_advisory_and_does_not_expire_pending_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)

    assert client.command_readiness("ac_output").reason is None
    with pytest.raises(ValueError, match="Unknown command readiness control"):
        client.command_readiness("not_a_control")
    await client.async_set_ac(True)
    pending = client._pending_output_transaction
    assert pending is not None
    assert client.command_readiness("ac_output").reason == "confirmation_pending"
    assert client._pending_output_transaction is pending
    with pytest.raises(StateUnavailableError) as rejected:
        await client.async_set_dc(True)
    assert rejected.value.reason == "confirmation_pending"
    assert station.received_commands == [bytes.fromhex("a56500b10101000372")]


@pytest.mark.asyncio
async def test_overdue_readiness_is_read_only_until_guard_expires_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)
    await client.async_set_ac(True)
    pending = client._pending_output_transaction
    assert pending is not None
    callback_count = [0]
    client.set_update_callback(
        lambda: callback_count.__setitem__(0, callback_count[0] + 1)
    )
    clock_reads = [0]

    def overdue_time() -> float:
        clock_reads[0] += 1
        return pending.confirm_deadline_monotonic + 0.01

    monkeypatch.setattr(client, "_loop_time", overdue_time)
    for _ in range(3):
        assert client.command_readiness("ac_output").reason == "confirmation_timed_out"
    assert clock_reads == [3]
    assert callback_count == [0]
    assert client._pending_output_transaction is pending
    assert len(station.received_commands) == 1

    with pytest.raises(StateUnavailableError) as rejected:
        await client.async_set_dc(True)
    assert rejected.value.reason == "confirmation_timed_out"
    after_timeout = client.command_readiness("ac_output")
    assert after_timeout.reason == "ambiguous_state"
    with pytest.raises(StateUnavailableError) as ambiguous:
        await client.async_set_dc(True)
    assert ambiguous.value.reason == "ambiguous_state"
    station.emit_status(0x01)
    assert client.command_readiness("ac_output").reason is None
    assert len(station.received_commands) == 1


@pytest.mark.asyncio
async def test_output_and_settings_readiness_use_independent_freshness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station()
    client = await _connected(
        monkeypatch,
        station,
        ConnectionOptions(stale_timeout=5.0, settings_stale_timeout=60.0),
    )
    now = client._status_monotonic
    assert now is not None
    monkeypatch.setattr(client, "_loop_time", lambda: now + 6.0)

    assert client.command_readiness("ac_output").reason == "stale_telemetry"
    assert client.command_readiness("eco_mode").reason is None
    assert station.received_commands == []


@pytest.mark.asyncio
async def test_settings_readiness_and_guard_share_pending_and_ambiguous_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)

    await client.async_set_eco(False)
    pending = client._pending_settings_transaction
    assert pending is not None
    assert client.command_readiness("eco_mode").reason == "confirmation_pending"
    assert client.command_readiness("ac_output").ready
    await client.async_set_ac(True)
    with pytest.raises(StateUnavailableError) as rejected:
        await client.async_set_work_mode(WorkMode.FAST)
    assert rejected.value.reason == "confirmation_pending"
    assert len(station.received_commands) == 2

    monkeypatch.setattr(
        client,
        "_loop_time",
        lambda: pending.confirm_deadline_monotonic + 0.01,
    )
    assert client.command_readiness("eco_mode").reason == "confirmation_timed_out"
    with pytest.raises(StateUnavailableError) as timed_out:
        await client.async_set_work_mode(WorkMode.FAST)
    assert timed_out.value.reason == "confirmation_timed_out"
    assert client.command_readiness("eco_mode").reason == "ambiguous_state"
    assert len(station.received_commands) == 2

    station.emit_settings()
    assert client.command_readiness("eco_mode").ready


@pytest.mark.asyncio
async def test_settings_staleness_and_semantics_match_real_command_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station()
    client = await _connected(
        monkeypatch,
        station,
        ConnectionOptions(settings_stale_timeout=5.0),
    )
    settings_at = client._settings_monotonic
    assert settings_at is not None
    clock = [settings_at + 6.0]
    monkeypatch.setattr(client, "_loop_time", lambda: clock[0])

    assert client.command_readiness("eco_mode").reason == "stale_telemetry"
    assert client.command_readiness("ac_output").ready
    with pytest.raises(StateUnavailableError) as stale:
        await client.async_set_eco(False)
    assert stale.value.reason == "stale_telemetry"
    assert station.received_commands == []

    clock[0] = settings_at
    station.emit_settings()
    monkeypatch.setattr(
        client,
        "_settings_validator",
        lambda _profile, _settings: ("injected invalid settings",),
    )
    assert client.command_readiness("eco_mode").reason == "semantic_validation"
    with pytest.raises(StateUnavailableError) as invalid:
        await client.async_set_eco(False)
    assert invalid.value.reason == "semantic_validation"
    assert client.command_readiness("ac_output").ready
    assert station.received_commands == []


@pytest.mark.asyncio
async def test_output_semantic_validation_matches_rejection_and_preserves_settings_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station()
    client = await _connected(monkeypatch, station)
    monkeypatch.setattr(
        client,
        "_status_validator",
        lambda _profile, _status: ("injected invalid status",),
    )

    assert client.command_readiness("ac_output").reason == "semantic_validation"
    assert client.command_readiness("eco_mode").ready
    with pytest.raises(StateUnavailableError) as invalid:
        await client.async_set_ac(True)
    assert invalid.value.reason == "semantic_validation"
    assert station.received_commands == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("identity", "stale_stream"),
    [("AP S700 V2.0", "status"), ("AP R1500 LITE", "settings")],
)
@pytest.mark.parametrize(
    ("control", "command_name"),
    [
        ("light_output", "async_set_light"),
        ("eco_mode", "async_set_eco"),
        ("work_mode", "async_set_work_mode"),
        ("eco_timeout", "async_set_eco_timeout"),
        ("car_charger", "async_set_car_charger"),
        ("settings_keepalive", "async_send_settings_keepalive"),
    ],
)
async def test_permanently_unsupported_controls_match_rejections_with_stale_telemetry(
    identity: str,
    stale_stream: str,
    control: str,
    command_name: str,
) -> None:
    options = ConnectionOptions(
        enable_car_charger=True,
        settings_keepalive=True,
        stale_timeout=5.0,
        settings_stale_timeout=5.0,
    )
    client = make_client(options, name=identity)
    transport = connect_fake(client)
    now = client._loop_time()
    client._status = status()
    client._settings = settings(
        hardware_version="0.1",
        raw_hardware_version=0x01,
        firmware_version="0.6",
        raw_firmware_version=0x06,
    )
    client._status_monotonic = now - (6.0 if stale_stream == "status" else 0.0)
    client._settings_monotonic = now - (6.0 if stale_stream == "settings" else 0.0)
    if identity == "AP R1500 LITE":
        client._session_hardware_revision = ("0.1", 0x01)

    assert client.command_readiness(control).reason == "unsupported_capability"
    command = getattr(client, command_name)
    argument = {
        "light_output": True,
        "eco_mode": False,
        "work_mode": WorkMode.FAST,
        "eco_timeout": 6,
        "car_charger": True,
    }.get(control)
    with pytest.raises(StateUnavailableError) as rejected:
        if control == "settings_keepalive":
            await command()
        else:
            await command(argument)
    assert rejected.value.reason == "unsupported_capability"
    assert transport.writes == []


@pytest.mark.asyncio
async def test_readiness_denials_keep_guarded_writes_off_the_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station()
    client = await _connected(monkeypatch, station)

    assert client.command_readiness("car_charger").reason == "unsupported_capability"
    with pytest.raises(StateUnavailableError) as car_charger:
        await client.async_set_car_charger(True)
    assert car_charger.value.reason == "unsupported_capability"
    assert station.received_commands == []

    station.is_connected = False
    assert client.command_readiness("ac_output").reason == "disconnected"
    assert client.command_readiness("eco_mode").reason == "disconnected"
    with pytest.raises(WriteNotAttemptedError):
        await client.async_set_eco(False)
    assert station.received_commands == []
    station.is_connected = True

    client.revoke_write_authority()
    assert client.command_readiness("ac_output").reason == "revoked"
    with pytest.raises(StateUnavailableError) as revoked:
        await client.async_set_ac(True)
    assert revoked.value.reason == "revoked"
    assert station.received_commands == []


@pytest.mark.asyncio
async def test_ready_sample_does_not_authorize_after_state_ages_before_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station()
    client = await _connected(
        monkeypatch, station, ConnectionOptions(stale_timeout=5.0)
    )
    sampled_at = client._status_monotonic
    assert sampled_at is not None
    clock = [sampled_at]
    monkeypatch.setattr(client, "_loop_time", lambda: clock[0])

    assert client.command_readiness("ac_output").reason is None
    clock[0] = sampled_at + 6.0
    with pytest.raises(StateUnavailableError) as rejected:
        await client.async_set_ac(True)
    assert rejected.value.reason == "stale_telemetry"
    assert station.received_commands == []


@pytest.mark.asyncio
async def test_matching_notification_during_gatt_write_is_provisional(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(notify_during_write=True)
    station.write_gate = asyncio.Event()
    client = await _connected(monkeypatch, station)
    task = asyncio.create_task(
        client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)
    )
    await station.command_received.wait()
    await asyncio.sleep(0)

    pending = client._pending_output_transaction
    assert pending is not None
    assert pending.phase.name == "CONFIRMED"
    assert task.done() is False
    station.write_gate.set()

    assert await task is ConfirmedOutcome.CONFIRMED


@pytest.mark.asyncio
async def test_provisional_match_then_contradiction_waits_for_current_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(notify_during_write=True)
    station.write_gate = asyncio.Event()
    client = await _connected(monkeypatch, station)
    task = asyncio.create_task(
        client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)
    )
    await station.command_received.wait()
    station.emit_status(0x01)
    await asyncio.sleep(0)

    assert task.done() is False
    assert client._status is not None and client._status.ac_enabled is False
    station.write_gate.set()
    await asyncio.sleep(0)
    assert task.done() is False

    station.emit_status(0x03)

    assert await task is ConfirmedOutcome.CONFIRMED


@pytest.mark.asyncio
async def test_confirmed_noop_returns_already_satisfied_without_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(output_flags=0x03)
    client = await _connected(monkeypatch, station)

    result = await client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)

    assert result is ConfirmedOutcome.ALREADY_SATISFIED
    assert station.received_commands == []


@pytest.mark.asyncio
async def test_unsupported_feature_is_rejected_without_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station()
    client = await _connected(monkeypatch, station)

    with pytest.raises(ValueError, match="Unsupported confirmed control: telemetry"):
        await client.async_execute_confirmed(ModelFeature.TELEMETRY, True)

    assert station.received_commands == []


@pytest.mark.asyncio
async def test_car_charger_confirmation_requires_explicit_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station()
    client = await _connected(monkeypatch, station)

    with pytest.raises(StateUnavailableError):
        await client.async_execute_confirmed(ModelFeature.CAR_CHARGER, False)

    assert station.received_commands == []


@pytest.mark.asyncio
async def test_write_rejected_before_gatt_attempt_is_not_reported_as_uncertain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station()
    client = await _connected(monkeypatch, station)
    client._write_characteristic = None

    with pytest.raises(WriteNotAttemptedError):
        await client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)

    assert station.received_commands == []


def test_listener_keeps_the_first_transaction_final() -> None:
    listener = _Listener()

    listener.finished(TransactionEnd.CONFIRMED)
    listener.finished(TransactionEnd.TIMED_OUT)

    assert listener.end is TransactionEnd.CONFIRMED
    assert listener.event.is_set()


@pytest.mark.asyncio
async def test_contradiction_does_not_finish_before_matching_telemetry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)
    task = asyncio.create_task(
        client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    station.emit_status(0x01)
    await asyncio.sleep(0)
    assert task.done() is False
    station.emit_status(0x03)

    assert await task is ConfirmedOutcome.CONFIRMED


@pytest.mark.asyncio
async def test_contradiction_becomes_error_only_when_deadline_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)
    monkeypatch.setattr(transactions, "OUTPUT_CONFIRMATION_TIMEOUT", 0.01)
    monkeypatch.setattr(client, "_loop_time", loop.time)
    now = loop.time()
    client._status_monotonic = now
    client._settings_monotonic = now
    client._connected_monotonic = now
    client._last_packet_monotonic = now
    task = asyncio.create_task(
        client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    station.emit_status(0x01)

    with pytest.raises(CommandUnconfirmedError) as error:
        await task
    assert error.value.reason == "contradictory"
    assert len(station.received_commands) == 1


@pytest.mark.asyncio
async def test_timeout_is_uncertain_and_does_not_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)
    monkeypatch.setattr(transactions, "OUTPUT_CONFIRMATION_TIMEOUT", 0.01)
    monkeypatch.setattr(client, "_loop_time", loop.time)
    now = loop.time()
    client._status_monotonic = now
    client._settings_monotonic = now
    client._connected_monotonic = now
    client._last_packet_monotonic = now

    with pytest.raises(CommandUnconfirmedError) as error:
        await asyncio.wait_for(
            client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True), 0.1
        )

    assert error.value.reason == "timeout"
    assert len(station.received_commands) == 1
    assert client.has_pending_transaction is True


@pytest.mark.asyncio
async def test_elapsed_deadline_expires_without_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)
    monkeypatch.setattr(transactions, "OUTPUT_CONFIRMATION_TIMEOUT", 0.0)
    monkeypatch.setattr(client, "_loop_time", asyncio.get_running_loop().time)

    with pytest.raises(CommandUnconfirmedError) as error:
        await client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)

    assert error.value.reason == "timeout"
    assert len(station.received_commands) == 1


@pytest.mark.asyncio
async def test_waiter_yields_when_scheduler_returns_before_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)
    monkeypatch.setattr(transactions, "OUTPUT_CONFIRMATION_TIMEOUT", 0.001)
    monkeypatch.setattr(client, "_loop_time", asyncio.get_running_loop().time)

    async def immediate_wait(awaitable: object, timeout: float) -> None:
        del timeout
        close = getattr(awaitable, "close", None)
        if close is not None:
            close()

    monkeypatch.setattr(confirmation_module.asyncio, "wait_for", immediate_wait)

    with pytest.raises(CommandUnconfirmedError) as error:
        await client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)

    assert error.value.reason == "timeout"
    assert len(station.received_commands) == 1


@pytest.mark.asyncio
async def test_caller_deadline_finishes_after_transaction_disappears_silently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)
    monkeypatch.setattr(transactions, "OUTPUT_CONFIRMATION_TIMEOUT", 0.001)
    monkeypatch.setattr(client, "_loop_time", asyncio.get_running_loop().time)

    def remove_without_notification(owner: AllpowersBLEClient, now: float) -> None:
        del now
        owner._pending_output_transaction = None

    monkeypatch.setattr(
        confirmation_module.transactions,
        "_expire_confirmation_deadlines",
        remove_without_notification,
    )

    with pytest.raises(CommandUnconfirmedError) as error:
        await asyncio.wait_for(
            client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True), 0.1
        )

    assert error.value.reason == "timeout"
    assert client._pending_output_transaction is None
    assert len(station.received_commands) == 1


@pytest.mark.asyncio
async def test_settings_confirmation_uses_settings_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station()
    client = await _connected(monkeypatch, station)

    result = await client.async_execute_confirmed(ModelFeature.ECO_MODE, False)

    assert result is ConfirmedOutcome.CONFIRMED
    assert station.received_commands == [bytes.fromhex("a56500b1010202a204d6")]
    assert client._settings is not None
    assert client._settings.raw_flags == 0xA2


@pytest.mark.asyncio
async def test_session_end_finishes_waiter_as_disconnected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)
    task = asyncio.create_task(
        client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    client._invalidate_runtime_session()

    with pytest.raises(CommandUnconfirmedError) as error:
        await asyncio.wait_for(task, 0.1)
    assert error.value.reason == "disconnected"
    assert len(station.received_commands) == 1


@pytest.mark.asyncio
async def test_disconnect_client_path_finishes_confirmed_waiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)
    task = asyncio.create_task(
        client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)
    )
    await station.command_received.wait()

    await client._disconnect_client()

    with pytest.raises(CommandUnconfirmedError) as error:
        await asyncio.wait_for(task, 0.1)
    assert error.value.reason == "disconnected"
    assert station.received_commands == [bytes.fromhex("a56500b10101000372")]


@pytest.mark.asyncio
async def test_old_generation_notification_cannot_confirm_current_waiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()
    clock = [loop.time()]
    client = make_client()
    old_station = R600Station()
    await connect_client_with_fake_transport(client, old_station, monkeypatch, clock)
    old_callback = old_station.notification_callback
    assert old_callback is not None
    await client._disconnect_client()

    clock[0] += 1
    current_station = R600Station(apply_commands=False)
    await connect_client_with_fake_transport(
        client, current_station, monkeypatch, clock
    )
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    task = asyncio.create_task(
        client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)
    )
    await current_station.command_received.wait()
    old_station.emit_status(0x03)
    await asyncio.sleep(0)

    assert task.done() is False
    assert client._status is not None and client._status.ac_enabled is False
    current_station.emit_status(0x03)

    assert await task is ConfirmedOutcome.CONFIRMED


@pytest.mark.asyncio
async def test_session_loss_during_write_is_reported_as_disconnected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False, fail_after_receive=True)
    station.write_gate = asyncio.Event()
    client = await _connected(monkeypatch, station)
    task = asyncio.create_task(
        client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)
    )
    await station.command_received.wait()

    client._invalidate_runtime_session()
    station.write_gate.set()

    with pytest.raises(CommandUnconfirmedError) as error:
        await asyncio.wait_for(task, 0.1)
    assert error.value.reason == "disconnected"
    assert len(station.received_commands) == 1


@pytest.mark.asyncio
async def test_failure_after_frame_receipt_is_send_failed_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(fail_after_receive=True)
    client = await _connected(monkeypatch, station)

    with pytest.raises(CommandUnconfirmedError) as error:
        await client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)

    assert error.value.reason == "send_failed"
    assert len(station.received_commands) == 1
    assert client._pending_output_transaction is None


@pytest.mark.asyncio
async def test_disconnect_after_successful_gatt_write_is_reported_as_disconnected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False, disconnect_after_write=True)
    client = await _connected(monkeypatch, station)

    with pytest.raises(CommandUnconfirmedError) as error:
        await client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)

    assert error.value.reason == "disconnected"
    assert station.received_commands == [bytes.fromhex("a56500b10101000372")]
    assert client._pending_output_transaction is None


@pytest.mark.asyncio
async def test_cancellation_keeps_transaction_protection_until_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)
    task = asyncio.create_task(
        client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert client.has_pending_transaction is True
    assert len(station.received_commands) == 1
    station.emit_status(0x03)
    assert client._pending_output_transaction is None


@pytest.mark.asyncio
async def test_different_command_groups_can_wait_without_holding_operation_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station = R600Station(apply_commands=False)
    client = await _connected(monkeypatch, station)
    output = asyncio.create_task(
        client.async_execute_confirmed(ModelFeature.AC_OUTPUT, True)
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    settings = asyncio.create_task(
        client.async_execute_confirmed(ModelFeature.ECO_MODE, False)
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert client._pending_output_transaction is not None
    assert client._pending_settings_transaction is not None
    assert len(station.received_commands) == 2
    station.emit_status(0x03)
    station.emit_settings(flags=0xA2)

    assert await output is ConfirmedOutcome.CONFIRMED
    assert await settings is ConfirmedOutcome.CONFIRMED
