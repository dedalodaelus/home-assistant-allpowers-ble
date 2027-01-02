"""BLE client capture session and disconnect contracts."""

import asyncio
from time import monotonic
from typing import Any, cast

import pytest

from custom_components.allpowers_ble.hil.core import CaptureStore, classify_tx
from custom_components.allpowers_ble.hil.trace import (
    clear_entry_capture,
    ws_fetch,
    ws_start,
    ws_stop,
)
from tests.hil.support.capture_fixtures import (
    _api_case,
    _attach_capture,
    _capture_of,
    new_capture,
)


@pytest.mark.asyncio
async def test_client_runtime_records_success_and_private_bytes(
    status_frame: bytes, settings_frame: bytes
) -> None:
    from tests._client_runtime.support import connect_fake, make_client
    from tests.ha_stubs import FakeCharacteristic
    from tests.helpers import status

    client = make_client()
    fake = connect_fake(client)
    capture = new_capture()
    _attach_capture(client, capture)
    client._status = status()
    client._status_monotonic = monotonic()
    client._settings_monotonic = monotonic()
    cast(Any, client)._schedule_status_refresh = lambda: None
    await client.async_set_ac(True)
    assert fake.writes
    client._notification_handler(
        cast(Any, FakeCharacteristic()), bytearray(status_frame)
    )
    client._notification_handler(
        cast(Any, FakeCharacteristic()), bytearray(settings_frame)
    )
    assert any(
        row["event"] == "notification_decoded"
        and row["inferred_model_profile"] == "r600-hw-0.3"
        and row["session_hardware_revision"] == "0.3"
        for row in capture.events
    )
    assert any(row["event"] == "notification_received" for row in capture.events)
    assert any(row["event"] == "notification_decoded" for row in capture.events)
    assert any(row["event"] == "transaction_submitted" for row in capture.events)
    assert any(row["event"] == "write_ok" for row in capture.events)
    assert capture.frames
    await client.async_stop()
    assert any(row["event"] == "disconnected" for row in capture.events)
    assert any(row["event"] == "client_stopped" for row in capture.events)


@pytest.mark.asyncio
async def test_client_trace_disconnected_guard_and_write_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.allpowers_ble.client import NotConnectedError
    from tests._client_runtime.support import connect_fake, make_client
    from tests.ha_stubs import FakeBleakError
    from tests.helpers import status

    client = make_client()
    capture = new_capture()
    _attach_capture(client, capture)
    with pytest.raises(NotConnectedError):
        await client._write_frame_unlocked(b"request")
    fake = connect_fake(client)
    client._status = status()
    client._status_monotonic = monotonic()
    client._settings_monotonic = monotonic()

    async def reject(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise FakeBleakError("test write failure")

    cast(Any, fake).write_gatt_char = reject
    with pytest.raises(FakeBleakError):
        await client.async_set_ac(True)
    assert any(row["event"] == "write_error" for row in capture.events)
    assert any(row["event"] == "transaction_failed" for row in capture.events)
    assert any(row["event"] == "write_rejected" for row in capture.events)


@pytest.mark.asyncio
async def test_connect_and_failed_setup_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.allpowers_ble import client as client_module
    from custom_components.allpowers_ble.client import UnsupportedDeviceError
    from tests._client_runtime.support import Services, make_client
    from tests.ha_stubs import FakeClient, FakeDevice

    client = make_client()
    _attach_capture(client, new_capture())
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    await client._connect_once()
    captured = _capture_of(client)
    assert captured is not None
    assert any(row["event"] == "connect_attempt" for row in captured.events)
    assert any(
        row["event"] == "model_profile_selected"
        and row["inferred_model_profile"] == "r600-unverified-revision"
        for row in captured.events
    )
    assert any(row["event"] == "connected" for row in captured.events)
    await client.async_stop()

    failing = make_client()
    _attach_capture(failing, new_capture())
    invalid = FakeClient()
    invalid.services = Services(service=False)

    async def establish_invalid(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        return invalid

    monkeypatch.setattr(client_module, "establish_connection", establish_invalid)
    monkeypatch.setattr(failing, "_fresh_ble_device", lambda: FakeDevice())
    with pytest.raises(UnsupportedDeviceError):
        await failing._connect_once()
    failed_capture = _capture_of(failing)
    assert failed_capture is not None
    assert any(row["event"] == "connect_failed" for row in failed_capture.events)


@pytest.mark.asyncio
async def test_expired_capture_preserves_unrelated_runtime_attachment() -> None:
    hass, connection, client = _api_case()
    capture = new_capture()
    capture.started -= 121
    store = CaptureStore()
    store.active = capture
    hass.data["allpowers_ble_hil_capture"] = store
    unrelated = new_capture()
    _attach_capture(client, unrelated)
    await cast(Any, ws_fetch)(
        hass,
        connection,
        {"id": 2, "entry_id": "entry", "capture_id": capture.capture_id},
    )
    assert _capture_of(client) is unrelated
    assert "allpowers_ble_hil_capture" not in hass.data


@pytest.mark.parametrize(
    ("factory", "expected"),
    [
        ("status", "status_request"),
        ("output", "output_control"),
        ("settings", "settings_control"),
    ],
)
def test_protocol_golden_tx_vectors_are_classified(factory: str, expected: str) -> None:
    from custom_components.allpowers_ble.protocol import (
        encode_output_control,
        encode_settings_control,
        encode_status_request,
    )
    from tests.helpers import settings

    frames = {
        "status": encode_status_request(),
        "output": encode_output_control(dc=True, ac=False, light=True),
        "settings": encode_settings_control(settings()),
    }
    frame = frames[factory]
    assert frame[:2] == bytes((0xA5, 0x65))
    assert classify_tx(frame) == expected
    capture = new_capture()
    capture.record("write_attempt", frame=frame, direction="tx")
    assert bytes.fromhex(capture.frames[0]["hex"]) == frame
    assert capture.frames[0]["command_type"] == expected
    assert capture.frames[0]["frame_validation"] == "validated_tx"


def test_invalid_or_fragmentary_tx_and_raw_rx_never_claim_opcode(
    status_frame: bytes,
) -> None:
    from custom_components.allpowers_ble.protocol import encode_output_control
    from custom_components.allpowers_ble.protocol.codec import append_xor_checksum

    frame = encode_output_control(dc=True, ac=True, light=True)
    corrupted = frame[:-1] + bytes((frame[-1] ^ 0xFF,))
    assert classify_tx(corrupted) == "unknown"
    assert classify_tx(frame[:6]) == "unknown"
    assert classify_tx(b"noise-bytes") == "unknown"
    assert classify_tx(bytes((0xA5, 0x65)) + b"abcdefg") == "unknown"
    assert classify_tx(frame) == "output_control"
    unsupported = append_xor_checksum(frame[:5] + bytes((0x7F, 0x00)) + frame[7:-1])
    assert classify_tx(unsupported) == "unknown"
    altered_reserved = append_xor_checksum(frame[:2] + bytes((0xF1,)) + frame[3:-1])
    assert classify_tx(altered_reserved) == "unknown"

    capture = new_capture()
    for raw in (status_frame, status_frame[:5], corrupted, b"noise"):
        capture.record("notification_received", frame=raw, direction="rx")
    assert all(row["command_type"] == "unknown" for row in capture.frames)
    assert all(row["frame_validation"] == "unvalidated_chunk" for row in capture.frames)
    assert [bytes.fromhex(row["hex"]) for row in capture.frames] == [
        status_frame,
        status_frame[:5],
        corrupted,
        b"noise",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fault", "reason", "exception_type"),
    [
        ("missing", "device_selection", "DeviceNotFoundError"),
        ("unsupported", "model_support", "UnsupportedDeviceError"),
        ("bleak", "gatt_connection", "FakeBleakError"),
        ("timeout", "gatt_connection", "TimeoutError"),
        ("cancel", "gatt_connection", "CancelledError"),
        ("bad_services", "gatt_validation", "UnsupportedDeviceError"),
    ],
)
async def test_failed_connect_has_terminal_typed_event(
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
    reason: str,
    exception_type: str,
) -> None:
    from custom_components.allpowers_ble import client as client_module
    from custom_components.allpowers_ble.client import (
        DeviceNotFoundError,
        UnsupportedDeviceError,
    )
    from tests._client_runtime.support import Services, make_client
    from tests.ha_stubs import FakeBleakError, FakeClient, FakeDevice

    client = make_client(name="AP S700" if fault == "unsupported" else "ALLPOWERS R600")
    capture = new_capture()
    _attach_capture(client, capture)
    monkeypatch.setattr(
        client,
        "_fresh_ble_device",
        lambda: None if fault == "missing" else FakeDevice(),
    )
    fake = FakeClient()
    fake.services = Services(service=fault != "bad_services")

    async def establish(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        if fault == "bleak":
            raise FakeBleakError("PRIVATE:AA:BB:CC")
        if fault == "timeout":
            raise TimeoutError("PRIVATE:10.0.0.1")
        if fault == "cancel":
            raise asyncio.CancelledError()
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    errors = {
        "missing": DeviceNotFoundError,
        "unsupported": UnsupportedDeviceError,
        "bleak": FakeBleakError,
        "timeout": TimeoutError,
        "cancel": asyncio.CancelledError,
        "bad_services": UnsupportedDeviceError,
    }
    with pytest.raises(errors[fault]):
        await client._connect_once()
    attempt, failure = [
        row
        for row in capture.events
        if row["event"] in ("connect_attempt", "connect_failed")
    ]
    assert [attempt["event"], failure["event"]] == [
        "connect_attempt",
        "connect_failed",
    ]
    assert attempt["seq"] < failure["seq"]
    assert attempt["session_generation"] == failure["session_generation"]
    assert failure["reason_category"] == reason
    assert failure["exception_type"] == exception_type
    assert "PRIVATE" not in str(capture.snapshot())
    assert client._active_session_generation is None


@pytest.mark.asyncio
async def test_connection_recovers_with_new_generation_after_missing_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.allpowers_ble import client as client_module
    from custom_components.allpowers_ble.client import DeviceNotFoundError
    from tests._client_runtime.support import Services, make_client
    from tests.ha_stubs import FakeClient, FakeDevice

    client = make_client()
    capture = new_capture()
    _attach_capture(client, capture)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: None)
    with pytest.raises(DeviceNotFoundError):
        await client._connect_once()
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    await client._connect_once()
    terminal = [
        (row["event"], row["session_generation"])
        for row in capture.events
        if row["event"] in ("connect_attempt", "connect_failed", "connected")
    ]
    assert [event for event, _ in terminal] == [
        "connect_attempt",
        "connect_failed",
        "connect_attempt",
        "connected",
    ]
    assert terminal[0][1] == terminal[1][1]
    assert terminal[2][1] == terminal[3][1]
    assert terminal[2][1] != terminal[0][1]
    await client.async_stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["output", "settings"])
@pytest.mark.parametrize("deadline_passed", [False, True])
@pytest.mark.parametrize("action", ["reconnect", "stop"])
async def test_real_disconnect_records_one_terminal_pending_transaction(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    deadline_passed: bool,
    action: str,
    status_frame: bytes,
) -> None:
    from tests._client_runtime.support import connect_fake, make_client
    from tests.ha_stubs import FakeCharacteristic
    from tests.helpers import status

    client = make_client()
    fake = connect_fake(client)
    clock = [1000.0]
    monkeypatch.setattr(client, "_loop_time", lambda: clock[0])
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    client._status = status()
    client._status_monotonic = clock[0]
    client._settings_monotonic = clock[0]
    capture = new_capture()
    _attach_capture(client, capture)
    if kind == "output":
        await client.async_set_ac(True)
        transaction: Any = client._pending_output_transaction
    else:
        await client.async_set_eco(False)
        transaction = client._pending_settings_transaction
    assert transaction is not None
    identifier = transaction.observation_id
    generation = transaction.session_generation
    assert identifier is not None
    assert len(fake.writes) == 1
    old_callback = client._make_notification_handler(generation, cast(Any, fake))
    clock[0] = (
        transaction.confirm_deadline_monotonic + 1
        if deadline_passed
        else transaction.confirm_deadline_monotonic - 1
    )
    if action == "reconnect":
        await client.async_reconnect("Manual reconnect")
    else:
        await client.async_stop()
    rows = [
        row
        for row in capture.events
        if row.get("transaction_id") == identifier
        and row["event"].startswith("transaction_")
    ]
    terminal = "transaction_timed_out" if deadline_passed else "transaction_abandoned"
    assert [row["event"] for row in rows] == [
        "transaction_accepted",
        "transaction_submitted",
        terminal,
    ]
    assert all(row["session_generation"] == generation for row in rows)
    assert rows[-1]["reason"] == (
        "deadline_passed" if deadline_passed else "session_disconnected"
    )
    disconnected = [row for row in capture.events if row["event"] == "disconnected"]
    assert len(disconnected) == 1
    assert disconnected[0]["seq"] > rows[-1]["seq"]
    assert disconnected[0]["session_generation"] == generation
    assert disconnected[0]["reason_category"] == "manual"
    old_callback(cast(Any, FakeCharacteristic()), bytearray(status_frame))
    assert len(fake.writes) == 1
    assert not any(row["event"] == "transaction_confirmed" for row in capture.events)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["output", "settings"])
@pytest.mark.parametrize("deadline_passed", [False, True])
async def test_user_stop_records_silent_pending_state_without_mutating_it(
    monkeypatch: pytest.MonkeyPatch, kind: str, deadline_passed: bool
) -> None:
    from tests._client_runtime.support import connect_fake, make_client
    from tests.helpers import status

    hass, connection, _ = _api_case()
    client = make_client()
    fake = connect_fake(client)
    hass.config_entries.async_get_entry.return_value.runtime_data.client = client
    clock = [1000.0]
    monkeypatch.setattr(client, "_loop_time", lambda: clock[0])
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    client._status = status()
    client._status_monotonic = clock[0]
    client._settings_monotonic = clock[0]
    await cast(Any, ws_start)(
        hass,
        connection,
        {
            "id": 1,
            "entry_id": "entry",
            "run_id": "abc12345",
            "scenario_id": "silence",
            "requested_route": "auto",
        },
    )
    capture = _capture_of(client)
    assert capture is not None
    original: Any
    if kind == "output":
        await client.async_set_ac(True)
        original = client._pending_output_transaction
    else:
        await client.async_set_eco(False)
        original = client._pending_settings_transaction
    assert original is not None
    clock[0] = (
        original.confirm_deadline_monotonic + 1
        if deadline_passed
        else original.confirm_deadline_monotonic - 1
    )
    stop = {"id": 2, "entry_id": "entry", "capture_id": capture.capture_id}
    await cast(Any, ws_stop)(hass, connection, stop)
    first = connection.send_result.call_args.args[1]
    assert first["complete"] is True
    assert first["termination_reason"] == "requested_stop"
    assert first["qualification_allowed"] is False
    terminal = "transaction_timed_out" if deadline_passed else "transaction_unresolved"
    tx_events = [
        row
        for row in first["events"]
        if row.get("transaction_id") == original.observation_id
        and row["event"].startswith("transaction_")
    ]
    assert [row["event"] for row in tx_events] == [
        "transaction_accepted",
        "transaction_submitted",
        terminal,
    ]
    assert tx_events[-1]["seq"] < first["events"][-1]["seq"]
    assert first["events"][-1]["event"] == "capture_stopped"
    assert tx_events[-1]["session_generation"] == original.session_generation
    assert tx_events[-1]["reason"] == (
        "deadline_passed" if deadline_passed else "deadline_open"
    )
    assert (
        client._pending_output_transaction
        if kind == "output"
        else client._pending_settings_transaction
    ) is original
    assert len(fake.writes) == 1
    await cast(Any, ws_stop)(hass, connection, stop)
    assert connection.send_result.call_args.args[1] == first
    clear_entry_capture(hass, "entry")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("traffic", "expected"),
    [
        ("status", "transport_watchdog"),
        ("settings", "telemetry_watchdog"),
    ],
)
async def test_watchdog_disconnect_records_reachable_cause(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
    traffic: str,
    expected: str,
) -> None:
    from tests._client_runtime.support import (
        connect_client_with_fake_transport,
        make_client,
    )
    from tests.ha_stubs import FakeCharacteristic, FakeClient

    client = make_client()
    fake = FakeClient()
    capture = new_capture()
    _attach_capture(client, capture)
    clock = [1000.0]
    await connect_client_with_fake_transport(client, fake, monkeypatch, clock)
    callback = fake.notification_callback
    assert callback is not None
    watchdog = client._options.watchdog_timeout

    if traffic == "status":
        callback(cast(Any, FakeCharacteristic()), bytearray(status_frame))
        assert client._last_packet_monotonic == clock[0]
        clock[0] += watchdog + 1
    else:
        callback(cast(Any, FakeCharacteristic()), bytearray(status_frame))
        status_time = client._status_monotonic
        assert status_time == clock[0]
        clock[0] += watchdog + 1
        callback(cast(Any, FakeCharacteristic()), bytearray(settings_frame))
        assert client._last_packet_monotonic == clock[0]
        assert client._status_monotonic == status_time

    decoded = [row for row in capture.events if row["event"] == "notification_decoded"]
    assert len(decoded) == (1 if traffic == "status" else 2)

    async def one_iteration(timeout: float) -> None:
        del timeout
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", one_iteration)
    original_reconnect = client.async_reconnect

    async def reworded_reconnect(
        reason: str,
        *,
        category: str = "manual",
        expected_session_generation: int | None = None,
    ) -> None:
        del reason
        await original_reconnect(
            "Reworded maintenance diagnostic",
            category=cast(Any, category),
            expected_session_generation=expected_session_generation,
        )

    monkeypatch.setattr(client, "async_reconnect", reworded_reconnect)
    await client._maintenance_loop()
    disconnected = [row for row in capture.events if row["event"] == "disconnected"]
    assert len(disconnected) == 1
    assert disconnected[0]["reason_category"] == expected
    assert client.snapshot().last_error == "Reworded maintenance diagnostic"
    assert disconnected[0]["session_generation"] == 1
    assert client._active_session_generation is None
    assert not fake.is_connected


@pytest.mark.asyncio
async def test_external_disconnect_has_safe_cause_even_with_private_data() -> None:
    from tests._client_runtime.support import connect_fake, make_client

    client = make_client()
    fake = connect_fake(client)
    client._loop = asyncio.get_running_loop()
    capture = new_capture()
    _attach_capture(client, capture)
    callback = client._make_disconnected_callback(1)
    fake.is_connected = False
    callback(cast(Any, fake))
    await asyncio.sleep(0)
    await client._disconnect_client()
    rows = [row for row in capture.events if row["event"] == "disconnected"]
    assert len(rows) == 1
    assert rows[0]["reason_category"] == "unsolicited_disconnect"
    assert "aa:bb" not in str(capture.snapshot()).lower()
    assert client._active_session_generation is None


@pytest.mark.asyncio
async def test_settings_recovery_maintenance_disconnect_emits_guarded_category(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.allpowers_ble.device_client.options import ConnectionOptions
    from tests._client_runtime.support import connect_fake, make_client
    from tests.helpers import status

    options = ConnectionOptions(
        status_interval=10,
        stale_timeout=120,
        watchdog_timeout=180,
        settings_stale_timeout=180,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client = make_client(options)
    fake = connect_fake(client)
    capture = new_capture()
    _attach_capture(client, capture)
    now = [100.0]
    monkeypatch.setattr(client, "_loop_time", lambda: now[0])
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    client._status = status()
    client._status_monotonic = now[0]
    client._settings_monotonic = now[0]
    client._connected_monotonic = now[0]
    client._last_packet_monotonic = now[0]
    client._last_status_request_monotonic = now[0]

    await client.async_set_eco(False)
    assert len(fake.writes) == 1
    now[0] += options.settings_keepalive_interval + 0.1

    original_reconnect = client.async_reconnect

    async def reworded_reconnect(reason: str, **kwargs: Any) -> None:
        del reason
        await original_reconnect("Reworded maintenance diagnostic", **kwargs)

    monkeypatch.setattr(client, "async_reconnect", reworded_reconnect)

    async def stop_after_disconnect(timeout: float | None) -> None:
        del timeout
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_disconnect)
    await client._maintenance_loop()

    disconnected = [row for row in capture.events if row["event"] == "disconnected"]
    assert len(disconnected) == 1
    assert disconnected[0]["reason_category"] == "settings_recovery"
    assert disconnected[0]["session_generation"] == 1
    assert client._active_session_generation is None
    assert not client._connected
    assert len(fake.writes) == 1


@pytest.mark.asyncio
async def test_reconnect_unknown_reason_and_settings_recovery_use_safe_categories() -> (
    None
):
    from tests._client_runtime.support import connect_fake, make_client

    for reason, expected, category in (
        ("Contains private 192.168.0.18", "manual", "manual"),
        (
            "Settings confirmation unavailable; renewing BLE session",
            "settings_recovery",
            "settings_recovery",
        ),
    ):
        client = make_client()
        connect_fake(client)
        capture = new_capture()
        _attach_capture(client, capture)
        await client.async_reconnect(reason, category=cast(Any, category))
        rows = [row for row in capture.events if row["event"] == "disconnected"]
        assert len(rows) == 1
        assert rows[0]["reason_category"] == expected
        assert "192.168" not in str(capture.snapshot())


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["stop", "reconnect"])
async def test_existing_disconnect_cause_is_not_overwritten(operation: str) -> None:
    from tests._client_runtime.support import connect_fake, make_client

    client = make_client()
    connect_fake(client)
    capture = new_capture()
    _attach_capture(client, capture)
    client._disconnect_reason_category = "unsolicited_disconnect"
    if operation == "stop":
        await client.async_stop()
    else:
        await client.async_reconnect(
            "Telemetry watchdog expired", category="telemetry_watchdog"
        )
    rows = [row for row in capture.events if row["event"] == "disconnected"]
    assert len(rows) == 1
    assert rows[0]["reason_category"] == "unsolicited_disconnect"
    assert client._disconnect_reason_category is None


@pytest.mark.asyncio
async def test_write_error_cannot_replace_an_existing_disconnect_cause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests._client_runtime.support import connect_fake, make_client
    from tests.ha_stubs import FakeBleakError

    client = make_client()
    fake = connect_fake(client)
    capture = new_capture()
    _attach_capture(client, capture)
    client._disconnect_reason_category = "manual"

    async def reject(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise FakeBleakError("private BLE message")

    cast(Any, fake).write_gatt_char = reject
    with pytest.raises(FakeBleakError):
        await client.async_request_status()
    assert client._disconnect_reason_category == "manual"
    assert any(
        row["event"] == "write_error" and isinstance(row["transaction_id"], str)
        for row in capture.events
    )
    await client._disconnect_client()
    rows = [row for row in capture.events if row["event"] == "disconnected"]
    assert len(rows) == 1
    assert rows[0]["reason_category"] == "manual"
    assert "private BLE message" not in str(capture.snapshot())
