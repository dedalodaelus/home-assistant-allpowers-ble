"""Capture transaction evidence and write safety contracts."""

import asyncio
from typing import Any, cast

import pytest

from custom_components.allpowers_ble.hil.trace import (
    clear_entry_capture,
    ws_start,
    ws_stop,
)
from tests.hil.support.capture_fixtures import (
    _api_case,
    _attach_capture,
    _capture_of,
    _finalize_capture,
    new_capture,
)


async def _call_ws(handler: Any, *args: Any) -> Any:
    return await cast(Any, handler)(*args)


@pytest.mark.asyncio
async def test_transaction_evidence_distinguishes_submit_and_confirm(
    monkeypatch: Any, notification_builder: Any, status_frame: Any
) -> None:
    from custom_components.allpowers_ble.protocol import StateUnavailableError
    from tests._client_runtime.support import connect_fake, make_client
    from tests.ha_stubs import FakeCharacteristic
    from tests.helpers import status

    client = make_client()
    fake = connect_fake(client)
    capture = new_capture()
    _attach_capture(client, capture)
    now = client._loop_time()
    client._status = status()
    client._status_monotonic = now
    client._settings_monotonic = now
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)

    await client.async_set_ac(True)
    assert len(fake.writes) == 1
    phase = [r for r in capture.events if r["event"].startswith("transaction_")]
    assert [r["event"] for r in phase] == [
        "transaction_accepted",
        "transaction_submitted",
    ]
    assert not any(r["event"] == "transaction_confirmed" for r in capture.events)
    tx_id = phase[0]["transaction_id"]
    assert tx_id and phase[1]["transaction_id"] == tx_id

    with pytest.raises(StateUnavailableError, match="pending"):
        await client.async_set_ac(False)
    assert len(fake.writes) == 1
    assert [row["event"] for row in capture.events[-2:]] == [
        "transaction_rejected",
        "control_rejected",
    ]
    assert capture.events[-2]["reason"] == "confirmation_pending"
    assert capture.events[-2]["transaction_id"] == tx_id
    assert capture.events[-1]["reason"] == "confirmation_pending"
    assert capture.events[-1]["control_kind"] == "output"

    mismatch = notification_builder(0x01, bytes((0x11, 73, 1, 44, 0, 150, 0, 120)))
    client._notification_handler(cast(Any, FakeCharacteristic()), bytearray(mismatch))
    assert any(r["event"] == "telemetry_mismatch" for r in capture.events)
    assert not any(r["event"] == "transaction_confirmed" for r in capture.events)
    client._notification_handler(
        cast(Any, FakeCharacteristic()), bytearray(status_frame)
    )
    confirmed = [r for r in capture.events if r["event"] == "transaction_confirmed"]
    assert len(confirmed) == 1
    assert confirmed[0]["transaction_id"] == tx_id
    assert confirmed[0]["reason"] == "matching_validated_telemetry"
    assert client._pending_output_transaction is None
    assert len(fake.writes) == 1


def test_connected_runtime_finalization_preserves_sending_phase_transaction() -> None:
    from custom_components.allpowers_ble.device_client.decisions.transactions import (
        PendingOutputTransaction,
        TransactionPhase,
    )
    from tests._client_runtime.support import make_client

    client = make_client()
    capture = new_capture()
    _attach_capture(client, capture)
    pending = PendingOutputTransaction(
        session_generation=1,
        source_version=0,
        target_dc=True,
        target_ac=False,
        target_light=False,
        sent_monotonic=10,
        confirm_deadline_monotonic=20,
        phase=TransactionPhase.SENDING,
        observation_id="tx-test-1",
    )
    client._pending_output_transaction = pending

    client._report_pending_observations(disconnected=False)

    assert client._pending_output_transaction is pending
    assert capture.dropped_events == 0


@pytest.mark.asyncio
async def test_late_matching_status_cannot_resurrect_timed_out_transaction(
    monkeypatch: Any, status_frame: Any
) -> None:
    from tests._client_runtime.support import connect_fake, make_client
    from tests.ha_stubs import FakeCharacteristic
    from tests.helpers import status

    client = make_client()
    fake = connect_fake(client)
    capture = new_capture()
    _attach_capture(client, capture)
    now = 1000.0
    monkeypatch.setattr(client, "_loop_time", lambda: now)
    client._status = status()
    client._status_monotonic = now
    client._settings_monotonic = now
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    await client.async_set_ac(True)
    pending_output = client._pending_output_transaction
    assert pending_output is not None
    tx_id = pending_output.observation_id
    now = pending_output.confirm_deadline_monotonic + 1
    client._notification_handler(
        cast(Any, FakeCharacteristic()), bytearray(status_frame)
    )
    assert any(
        r["event"] == "transaction_timed_out" and r["transaction_id"] == tx_id
        for r in capture.events
    )
    assert not any(r["event"] == "transaction_confirmed" for r in capture.events)
    assert len(fake.writes) == 1


def test_pending_trace_finalizer_is_read_only_and_skips_confirmed() -> None:
    from custom_components.allpowers_ble.client import TransactionPhase
    from tests._client_runtime.support import make_client

    client = make_client()
    _finalize_capture(client, cast(Any, _capture_of(client)))
    capture = new_capture()
    _attach_capture(client, capture)
    client._pending_output_transaction = None
    client._pending_settings_transaction = None
    _finalize_capture(client, cast(Any, _capture_of(client)))
    from custom_components.allpowers_ble.client import PendingOutputTransaction

    client._pending_output_transaction = PendingOutputTransaction(
        session_generation=1,
        source_version=0,
        target_dc=True,
        target_ac=True,
        target_light=False,
        sent_monotonic=1,
        confirm_deadline_monotonic=client._loop_time() + 60,
        phase=TransactionPhase.CONFIRMED,
        observation_id="tx-confirmed",
    )
    _finalize_capture(client, cast(Any, _capture_of(client)))
    assert not capture.events
    assert client._pending_output_transaction.phase is TransactionPhase.CONFIRMED


@pytest.mark.asyncio
async def test_interleaved_status_and_controls_join_exact_frame_id(
    monkeypatch: Any,
) -> None:
    from custom_components.allpowers_ble.protocol import encode_status_request
    from tests._client_runtime.support import connect_fake, make_client
    from tests.helpers import status

    client = make_client()
    fake = connect_fake(client)
    client._status = status()
    client._status_monotonic = client._loop_time()
    client._settings_monotonic = client._loop_time()
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    capture = new_capture()
    _attach_capture(client, capture)
    await client.async_request_status()
    await client.async_set_ac(True)
    await client.async_request_status()
    await client.async_set_eco(False)
    assert len(fake.writes) == 4
    assert fake.writes[0] == fake.writes[2] == encode_status_request()
    tx_frames = [row for row in capture.frames if row["event"] == "write_attempt"]
    assert len(tx_frames) == 4
    ids = [row["transaction_id"] for row in tx_frames]
    assert all(isinstance(value, str) for value in ids)
    assert [value.rsplit("-", 1)[1] for value in ids] == ["1", "2", "3", "4"]
    assert len({value.rsplit("-", 1)[0] for value in ids}) == 1
    assert capture.capture_id not in ids[0]
    assert [row["command_type"] for row in tx_frames] == [
        "status_request",
        "output_control",
        "status_request",
        "settings_control",
    ]
    for frame in tx_frames:
        assert any(
            event["seq"] == frame["seq"]
            and event["transaction_id"] == frame["transaction_id"]
            and event["event"] == "write_attempt"
            for event in capture.events
        )
        assert bytes.fromhex(frame["hex"]) in fake.writes
    write_ok = [
        row["transaction_id"] for row in capture.events if row["event"] == "write_ok"
    ]
    assert write_ok == ids
    assert len(set(ids)) == 4
    await client.async_stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["output", "settings"])
async def test_new_run_inherits_pending_transaction_without_replaying_tx(
    monkeypatch: Any, kind: Any, status_frame: Any, notification_builder: Any
) -> None:
    from tests._client_runtime.support import connect_fake, make_client
    from tests.ha_stubs import FakeCharacteristic
    from tests.helpers import status

    hass, connection, _ = _api_case()
    client = make_client()
    fake = connect_fake(client)
    hass.config_entries.async_get_entry.return_value.runtime_data.client = client
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    client._status = status()
    client._status_monotonic = client._loop_time()
    client._settings_monotonic = client._loop_time()
    request = {
        "id": 1,
        "entry_id": "entry",
        "run_id": "abc12345",
        "scenario_id": "capture-A",
        "requested_route": "auto",
    }
    await _call_ws(ws_start, hass, connection, request)
    first = _capture_of(client)
    assert first is not None
    pending: Any
    if kind == "output":
        await client.async_set_ac(True)
        pending = client._pending_output_transaction
    else:
        await client.async_set_eco(False)
        pending = client._pending_settings_transaction
    assert pending is not None and pending.observation_id is not None
    previous_id = pending.observation_id
    assert previous_id.startswith("tx-")
    assert first.capture_id not in previous_id
    assert len(fake.writes) == 1
    await _call_ws(
        ws_stop,
        hass,
        connection,
        {"id": 2, "entry_id": "entry", "capture_id": first.capture_id},
    )
    assert any(
        e["event"] == "transaction_unresolved" and e["transaction_id"] == previous_id
        for e in first.events
    )
    await _call_ws(
        ws_start, hass, connection, {**request, "id": 3, "scenario_id": "capture-B"}
    )
    second = _capture_of(client)
    assert second is not None
    inherited = [r for r in second.events if r["event"] == "transaction_inherited"]
    assert len(inherited) == 1
    assert inherited[0]["transaction_id"] == previous_id
    assert inherited[0]["origin"] == "preexisting"
    assert inherited[0]["attribution"] == "prior_capture"
    assert inherited[0]["session_generation"] == pending.session_generation
    assert inherited[0]["transaction_kind"] == kind
    assert not second.frames and len(fake.writes) == 1
    if kind == "output":
        notification = status_frame
    else:
        target = pending.target
        notification = notification_builder(
            0x03,
            bytes(
                (
                    target.raw_flags,
                    target.eco_timeout_hours,
                    0,
                    0,
                    target.raw_hardware_version,
                    target.raw_firmware_version,
                )
            ),
        )
    client._notification_handler(
        cast(Any, FakeCharacteristic()), bytearray(notification)
    )
    confirmed = [r for r in second.events if r["event"] == "transaction_confirmed"]
    assert len(confirmed) == 1 and confirmed[0]["transaction_id"] == previous_id
    assert len(fake.writes) == 1
    if kind == "output":
        await client.async_set_ac(False)
    else:
        await client.async_set_eco(True)
    assert len(fake.writes) == 2
    new = [r for r in second.events if r["event"] == "transaction_accepted"]
    assert len(new) == 1
    assert new[0]["transaction_id"].startswith("tx-")
    assert new[0]["transaction_id"].endswith("-1")
    assert second.capture_id not in new[0]["transaction_id"]
    assert new[0]["transaction_id"] != previous_id
    actual_tx = [row for row in second.frames if row["event"] == "write_attempt"]
    assert len(actual_tx) == 1
    assert actual_tx[0]["transaction_id"] == new[0]["transaction_id"]
    assert not any(row.get("transaction_id") == previous_id for row in second.frames)
    assert all(row["run_id"] == "abc12345" for row in second.events)
    assert all(row["scenario_id"] == "capture-B" for row in second.events)
    clear_entry_capture(hass, "entry")


@pytest.mark.asyncio
async def test_new_capture_marks_untraced_pending_write_as_unattributed(
    monkeypatch: Any, status_frame: Any
) -> None:
    from tests._client_runtime.support import connect_fake, make_client
    from tests.ha_stubs import FakeCharacteristic
    from tests.helpers import status

    hass, connection, _ = _api_case()
    client = make_client()
    fake = connect_fake(client)
    hass.config_entries.async_get_entry.return_value.runtime_data.client = client
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    client._status = status()
    client._status_monotonic = client._loop_time()
    client._settings_monotonic = client._loop_time()
    await client.async_set_ac(True)
    original = client._pending_output_transaction
    assert original is not None and original.observation_id is None
    await _call_ws(
        ws_start,
        hass,
        connection,
        {
            "id": 1,
            "entry_id": "entry",
            "run_id": "abc12345",
            "scenario_id": "unattributed",
            "requested_route": "auto",
        },
    )
    capture = _capture_of(client)
    assert capture is not None
    inherited = [r for r in capture.events if r["event"] == "transaction_inherited"]
    assert len(inherited) == 1
    assert inherited[0]["transaction_id"] is None
    assert inherited[0]["attribution"] == "unattributed"
    assert len(fake.writes) == 1 and not capture.frames
    client._notification_handler(
        cast(Any, FakeCharacteristic()), bytearray(status_frame)
    )
    assert any(
        r["event"] == "transaction_confirmed" and r["transaction_id"] is None
        for r in capture.events
    )
    await client.async_set_ac(False)
    assert len(fake.writes) == 2
    assert any(
        r["event"] == "transaction_accepted"
        and r["transaction_id"].startswith("tx-")
        and r["transaction_id"].endswith("-1")
        and capture.capture_id not in r["transaction_id"]
        for r in capture.events
    )
    clear_entry_capture(hass, "entry")


@pytest.mark.asyncio
async def test_attaching_trace_skips_already_confirmed_transaction() -> None:
    from custom_components.allpowers_ble.client import (
        PendingOutputTransaction,
        TransactionPhase,
    )
    from tests._client_runtime.support import make_client

    client = make_client()
    client._pending_output_transaction = PendingOutputTransaction(
        session_generation=1,
        source_version=0,
        target_dc=True,
        target_ac=True,
        target_light=True,
        sent_monotonic=1.0,
        confirm_deadline_monotonic=99999.0,
        phase=TransactionPhase.CONFIRMED,
        observation_id="tx-prior-1",
    )
    capture = new_capture()
    _attach_capture(client, capture)
    assert _capture_of(client) is capture
    assert not capture.events


@pytest.mark.asyncio
async def test_gatt_setup_first_write_failure_preserves_original_generation(
    monkeypatch: Any,
) -> None:
    from custom_components.allpowers_ble import client as client_module
    from tests._client_runtime.support import Services, make_client
    from tests.ha_stubs import FakeBleakError, FakeClient, FakeDevice

    client = make_client()
    capture = new_capture()
    _attach_capture(client, capture)
    fake = FakeClient()
    fake.services = Services()
    write_count = []

    async def establish(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        return fake

    async def fail_write(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        write_count.append(True)
        raise FakeBleakError("PRIVATE address or adapter")

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(fake, "write_gatt_char", fail_write)
    with pytest.raises(FakeBleakError):
        await client._connect_once()
    kinds = (
        "connect_attempt",
        "connected",
        "write_error",
        "connect_failed",
        "disconnected",
    )
    records = [r for r in capture.events if r["event"] in kinds]
    assert [r["event"] for r in records] == list(kinds)
    generation = records[0]["session_generation"]
    assert generation is not None
    assert all(r["session_generation"] == generation for r in records)
    assert records[-1]["reason_category"] == "write_failure"
    assert len(write_count) == 1 and not fake.is_connected
    assert client._client is None and client._active_session_generation is None
    assert "PRIVATE" not in str(capture.snapshot())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "case", "reason", "expected_key"),
    [
        ("output", "unsupported", "unsupported_capability", "command_unsupported"),
        ("settings", "unsupported", "unsupported_capability", "command_unsupported"),
        ("keepalive", "unsupported", "unsupported_capability", "command_unsupported"),
        ("output", "revoked", "revoked", "command_runtime_revoked"),
        ("settings", "revoked", "revoked", "command_runtime_revoked"),
        ("keepalive", "revoked", "revoked", "command_runtime_revoked"),
        ("output", "stale", "stale_telemetry", "command_stale_state"),
        ("settings", "stale", "stale_telemetry", "command_stale_state"),
        ("keepalive", "stale", "stale_telemetry", "command_stale_state"),
        ("output", "disconnected", "disconnected", "command_disconnected"),
        ("settings", "disconnected", "disconnected", "command_disconnected"),
        ("keepalive", "disconnected", "disconnected", "command_disconnected"),
        ("output", "ambiguous", "ambiguous_state", "command_unconfirmed"),
        ("settings", "ambiguous", "ambiguous_state", "command_unconfirmed"),
        ("output", "pending", "confirmation_pending", "command_unconfirmed"),
        ("settings", "pending", "confirmation_pending", "command_unconfirmed"),
        ("keepalive", "pending", "confirmation_pending", "command_unconfirmed"),
        ("output", "timed_out", "confirmation_timed_out", "command_unconfirmed"),
        ("settings", "timed_out", "confirmation_timed_out", "command_unconfirmed"),
        ("output", "invalid", "semantic_validation", "command_unsupported"),
        ("settings", "invalid", "semantic_validation", "command_unsupported"),
        ("keepalive", "invalid", "semantic_validation", "command_unsupported"),
    ],
)
async def test_pre_gatt_guards_record_safe_rejection_without_writes(
    monkeypatch: Any, kind: Any, case: Any, reason: Any, expected_key: Any
) -> None:
    from custom_components.allpowers_ble.client import (
        PendingOutputTransaction,
        PendingSettingsTransaction,
        TransactionPhase,
    )
    from custom_components.allpowers_ble.protocol import StateUnavailableError
    from custom_components.allpowers_ble.entity import raise_command_error
    from homeassistant.exceptions import HomeAssistantError
    from tests._client_runtime.support import connect_fake, make_client
    from tests.helpers import status

    client = make_client()
    fake = connect_fake(client)
    now = client._loop_time()
    client._status = status()
    client._status_monotonic = now
    client._settings_monotonic = now
    client._session_hardware_revision = ("0.3", 3)
    capture = new_capture()
    _attach_capture(client, capture)
    if case == "revoked":
        client.revoke_write_authority()
    elif case == "unsupported":
        client._identity_conflicted = True
    elif case == "stale":
        if kind == "output":
            client._status_monotonic = now - client._options.stale_timeout - 1
        else:
            client._settings_monotonic = (
                now - client._options.settings_stale_timeout - 1
            )
    elif case == "disconnected":
        client._disconnect_event.set()
    elif case == "ambiguous":
        if kind == "output":
            client._output_blocked_until_version = client._status_version + 1
        else:
            client._settings_blocked_until_version = client._settings_version + 1
    elif case in ("pending", "timed_out"):
        deadline = now + 10 if case == "pending" else now - 1
        if kind == "output":
            client._pending_output_transaction = PendingOutputTransaction(
                session_generation=1,
                source_version=0,
                target_dc=True,
                target_ac=True,
                target_light=True,
                sent_monotonic=now - 20,
                confirm_deadline_monotonic=deadline,
                phase=TransactionPhase.AWAITING_CONFIRMATION,
            )
        else:
            client._pending_settings_transaction = PendingSettingsTransaction(
                session_generation=1,
                source_version=0,
                target=cast(Any, client._settings),
                sent_monotonic=now - 20,
                confirm_deadline_monotonic=deadline,
                phase=TransactionPhase.AWAITING_CONFIRMATION,
            )
    elif case == "invalid":
        if kind == "output":
            monkeypatch.setattr(
                "custom_components.allpowers_ble.client.status_write_validation_errors",
                lambda *_: ["private invalid state"],
            )
        else:
            monkeypatch.setattr(
                "custom_components.allpowers_ble.client.settings_write_validation_errors",
                lambda *_: ["private invalid state"],
            )
    if case == "pending":
        from custom_components.allpowers_ble.device_client import transactions

        monkeypatch.setattr(
            transactions,
            "snapshot_readiness_message",
            lambda *_args, **_kwargs: "unsupported reserved diagnostic wording",
        )
    operation = {
        "output": lambda: client.async_set_ac(True),
        "settings": lambda: client.async_set_eco(False),
        "keepalive": client.async_send_settings_keepalive,
    }[kind]
    with pytest.raises(StateUnavailableError) as error:
        await operation()
    assert error.value.reason == reason
    with pytest.raises(HomeAssistantError) as translated:
        raise_command_error(error.value)
    assert translated.value.translation_key == expected_key
    assert translated.value.__cause__ is error.value
    rejected = [row for row in capture.events if row["event"] == "control_rejected"]
    assert len(rejected) == 1
    assert rejected[0]["control_kind"] == kind
    assert rejected[0]["reason"] == reason
    assert rejected[0]["session_generation"] == 1
    assert "private invalid state" not in str(capture.events)
    assert fake.writes == []
    transaction_rejected = [
        row for row in capture.events if row["event"] == "transaction_rejected"
    ]
    assert len(transaction_rejected) == (1 if case == "pending" else 0)


@pytest.mark.asyncio
async def test_optional_control_and_invalid_timeout_reject_before_gatt() -> None:
    from custom_components.allpowers_ble.protocol import StateUnavailableError
    from tests._client_runtime.support import connect_fake, make_client

    client = make_client()
    fake = connect_fake(client)
    capture = new_capture()
    _attach_capture(client, capture)
    with pytest.raises(StateUnavailableError):
        await client.async_set_car_charger(True)
    assert not fake.writes
    assert capture.events[-1]["event"] == "control_rejected"
    assert capture.events[-1]["control_kind"] == "settings"
    assert capture.events[-1]["reason"] == "unsupported_capability"
    client._settings_monotonic = client._loop_time()
    with pytest.raises(ValueError, match="Unsupported ECO timeout 42"):
        await client.async_set_eco_timeout(42)
    assert not fake.writes
    assert capture.events[-1]["event"] == "control_rejected"
    assert capture.events[-1]["reason"] == "semantic_validation"


@pytest.mark.asyncio
async def test_disabled_trace_does_not_add_pre_write_guard_observations() -> None:
    from custom_components.allpowers_ble.protocol import StateUnavailableError
    from tests._client_runtime.support import connect_fake, make_client

    client = make_client()
    fake = connect_fake(client)
    assert _capture_of(client) is None
    with pytest.raises(StateUnavailableError):
        await client.async_set_ac(True)
    assert fake.writes == []
    assert _capture_of(client) is None


def test_transaction_namespace_is_distinct_from_private_capture_capability() -> None:
    first = new_capture()
    second = new_capture()
    first_tx = first.new_transaction_id()
    second_tx = second.new_transaction_id()
    assert first_tx != second_tx
    assert first.capture_id not in first_tx
    assert second.capture_id not in second_tx
    assert first.new_transaction_id() != first_tx


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["output", "settings"])
@pytest.mark.parametrize("outcome", ["success", "error", "repeated", "contradiction"])
async def test_trace_inflight_matching_rx_cannot_confirm_failed_gatt_write(
    monkeypatch: Any, notification_builder: Any, kind: Any, outcome: Any
) -> None:
    """Only a successfully returned GATT call may make an early match terminal."""
    from tests._client_logic.support import _settings, _status
    from tests._client_runtime.support import connect_fake, make_client
    from tests.ha_stubs import FakeCharacteristic

    client = make_client()
    fake = connect_fake(client)
    client._status = _status()
    client._settings = _settings()
    client._status_monotonic = client._loop_time()
    client._settings_monotonic = client._loop_time()
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    capture = new_capture()
    _attach_capture(client, capture)
    is_output = kind == "output"
    matching = notification_builder(
        0x01 if is_output else 0x03,
        bytes((0x12, 50, 0, 100, 0, 25, 0, 90))
        if is_output
        else bytes((0xA1, 2, 0, 0, 0x03, 0x11)),
    )
    contradictory = notification_builder(
        0x01 if is_output else 0x03,
        bytes((0x10, 50, 0, 100, 0, 25, 0, 90))
        if is_output
        else bytes((0xA0, 2, 0, 0, 0x03, 0x11)),
    )
    original_write = fake.write_gatt_char

    async def inject_during_write(*args: Any, **kwargs: Any) -> Any:
        await original_write(*args, **kwargs)
        client._notification_handler(
            cast(Any, FakeCharacteristic()), bytearray(matching)
        )
        if outcome in ("repeated", "contradiction"):
            client._notification_handler(
                cast(Any, FakeCharacteristic()), bytearray(matching)
            )
        if outcome == "contradiction":
            client._notification_handler(
                cast(Any, FakeCharacteristic()), bytearray(contradictory)
            )
        # Any provisional match is observed before write submission completes.
        assert not any(r["event"] == "transaction_confirmed" for r in capture.events)
        if outcome == "error":
            raise RuntimeError("private failed write")

    monkeypatch.setattr(fake, "write_gatt_char", inject_during_write)
    command = client.async_set_ac if is_output else client.async_set_eco
    if outcome == "error":
        with pytest.raises(RuntimeError):
            await command(True)
    else:
        await command(True)

    tx = [r for r in capture.events if r["event"].startswith("transaction_")]
    identifier = tx[0]["transaction_id"]
    assert identifier is not None
    assert all(r["transaction_id"] == identifier for r in tx)
    assert tx[0]["event"] == "transaction_accepted"
    assert len(fake.writes) == 1
    provisional = [
        r for r in capture.events if r["event"] == "telemetry_match_pending_submission"
    ]
    assert len(provisional) == 1
    assert provisional[0]["transaction_id"] == identifier
    assert provisional[0]["seq"] < next(
        r["seq"]
        for r in capture.events
        if r["event"] in ("transaction_submitted", "transaction_failed")
    )
    confirmations = [r for r in tx if r["event"] == "transaction_confirmed"]
    if outcome in ("success", "repeated"):
        assert [r["event"] for r in tx] == [
            "transaction_accepted",
            "transaction_submitted",
            "transaction_confirmed",
        ]
        assert len(confirmations) == 1
        assert (
            client._pending_output_transaction
            if is_output
            else client._pending_settings_transaction
        ) is None
    elif outcome == "contradiction":
        assert [r["event"] for r in tx] == [
            "transaction_accepted",
            "transaction_submitted",
        ]
        assert not confirmations
        assert any(r["event"] == "telemetry_mismatch" for r in capture.events)
        pending = (
            client._pending_output_transaction
            if is_output
            else client._pending_settings_transaction
        )
        assert pending is not None and pending.phase.name == "AWAITING_CONFIRMATION"
    else:
        assert [r["event"] for r in tx] == [
            "transaction_accepted",
            "transaction_failed",
        ]
        assert not confirmations
        assert (
            client._pending_output_transaction
            if is_output
            else client._pending_settings_transaction
        ) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["status", "output"])
@pytest.mark.parametrize(
    ("failure", "exception_type", "reason"),
    [
        ("runtime", RuntimeError, "unexpected_failure"),
        ("cancel", asyncio.CancelledError, "cancelled"),
        ("generation", Exception, "session_changed"),
        ("timeout", TimeoutError, "transport_failure"),
    ],
)
async def test_all_attempted_gatt_failures_have_one_safe_terminal_error(
    monkeypatch: Any, kind: Any, failure: Any, exception_type: Any, reason: Any
) -> None:
    """A failed/cancelled session must never emit write_ok or change retry policy."""
    from custom_components.allpowers_ble.client import NotConnectedError
    from tests._client_runtime.support import connect_fake, make_client
    from tests.helpers import status

    client = make_client()
    fake = connect_fake(client)
    client._status = status()
    client._status_monotonic = client._loop_time()
    client._settings_monotonic = client._loop_time()
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    capture = new_capture()
    _attach_capture(client, capture)
    old_generation = client._active_session_generation
    assert old_generation is not None
    original_write = fake.write_gatt_char

    async def faulty_write(*args: Any, **kwargs: Any) -> Any:
        await original_write(*args, **kwargs)
        if failure == "generation":
            client._active_session_generation = old_generation + 1
        elif failure == "runtime":
            raise RuntimeError("private device addr")
        elif failure == "cancel":
            raise asyncio.CancelledError()
        elif failure == "timeout":
            raise TimeoutError("private IP address")

    monkeypatch.setattr(fake, "write_gatt_char", faulty_write)
    command = (
        client.async_request_status
        if kind == "status"
        else (lambda: client.async_set_ac(True))
    )
    expected = NotConnectedError if failure == "generation" else exception_type
    with pytest.raises(expected):
        await command()
    assert len(fake.writes) == 1
    attempts = [r for r in capture.events if r["event"] == "write_attempt"]
    errors = [r for r in capture.events if r["event"] == "write_error"]
    assert len(attempts) == len(errors) == 1
    assert errors[0]["seq"] > attempts[0]["seq"]
    assert errors[0]["session_generation"] == attempts[0]["session_generation"]
    assert errors[0]["session_generation"] == old_generation
    assert errors[0]["transaction_id"] == attempts[0]["transaction_id"]
    assert errors[0]["reason_category"] == reason
    assert errors[0]["error_type"] == expected.__name__
    for secret in ("private device addr", "private IP address"):
        assert secret not in str(capture.snapshot())
    assert not any(r["event"] == "write_ok" for r in capture.events)
    if kind == "output":
        assert attempts[0]["transaction_id"] is not None
        assert any(
            r["event"] == "transaction_failed"
            and r["transaction_id"] == attempts[0]["transaction_id"]
            for r in capture.events
        )
    else:
        assert attempts[0]["transaction_id"] is not None
