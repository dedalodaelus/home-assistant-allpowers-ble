"""Connection-loop, maintenance, probing, and lifecycle tests."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import (
    NotConnectedError,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.device_client import (
    maintenance as maintenance_module,
)
from custom_components.allpowers_ble.protocol import StateUnavailableError

from tests.ha_stubs import (
    FakeCharacteristic,
    FakeClient,
)


from tests._client_runtime.support import (
    _encode_current_settings_control,
    _set_client_transport,
    _set_device_identity,
    connect_client_with_fake_transport,
    connect_fake,
    make_client,
)


@pytest.mark.asyncio
async def test_keepalive_recovery_cooldown_starts_after_lock_released(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Any,
    status_frame: bytes,
) -> None:
    options = ConnectionOptions(
        status_interval=20,
        watchdog_timeout=300,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client = make_client(options)
    fake = FakeClient()
    clock = [100.0]
    await connect_client_with_fake_transport(client, fake, monkeypatch, clock)
    assert fake.notification_callback is not None
    callback = fake.notification_callback
    invalid_settings = notification_builder(0x03, bytes((0xA1, 9, 0, 0, 0x03, 0x11)))
    callback(FakeCharacteristic(), bytearray(status_frame))
    callback(FakeCharacteristic(), bytearray(invalid_settings))
    client._last_status_request_monotonic = clock[0]
    fake.writes.clear()

    transmissions: list[tuple[float, bytes]] = []
    original_write = fake.write_gatt_char

    async def record_write(
        characteristic: object,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        transmissions.append((clock[0], bytes(data)))
        await original_write(characteristic, data, response=response)

    monkeypatch.setattr(fake, "write_gatt_char", record_write)
    original_keepalive = client.async_send_settings_keepalive
    attempt_started = asyncio.Event()

    async def block_on_operation_lock(
        *, expected_session_generation: int | None = None, automatic: bool = False
    ) -> None:
        attempt_started.set()
        await original_keepalive(
            expected_session_generation=expected_session_generation,
            automatic=automatic,
        )

    monkeypatch.setattr(
        client, "async_send_settings_keepalive", block_on_operation_lock
    )
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)

    async def stop_after_iteration(timeout: float | None) -> None:
        del timeout
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_iteration)
    await client._operation_lock.acquire()
    maintenance = asyncio.create_task(client._maintenance_loop())
    await attempt_started.wait()
    clock[0] = 125.0
    client._operation_lock.release()
    await maintenance

    assert transmissions == [(125.0, client_module.encode_status_request())]
    assert client._settings_keepalive_retry_not_before_monotonic == pytest.approx(145.0)

    client._stop_event.clear()
    clock[0] = 144.0
    callback(FakeCharacteristic(), bytearray(status_frame))
    callback(FakeCharacteristic(), bytearray(invalid_settings))
    await client._maintenance_loop()
    assert len(transmissions) == 1

    client._stop_event.clear()
    clock[0] = 145.0
    callback(FakeCharacteristic(), bytearray(status_frame))
    await client._maintenance_loop()
    assert transmissions == [
        (125.0, client_module.encode_status_request()),
        (145.0, client_module.encode_status_request()),
    ]
    assert transmissions[1][0] - transmissions[0][0] == pytest.approx(20.0)
    assert fake.disconnect_calls == 0


@pytest.mark.asyncio
async def test_settings_notification_after_keepalive_snapshot_time_stays_fresh(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Any,
) -> None:
    options = ConnectionOptions(
        status_interval=20,
        watchdog_timeout=300,
        settings_stale_timeout=180,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client = make_client(options)
    fake = FakeClient()
    clock = [100.0]
    await connect_client_with_fake_transport(client, fake, monkeypatch, clock)
    assert fake.notification_callback is not None
    callback = fake.notification_callback
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    conflict_frame = notification_builder(0x35, b"AP R1500 LITE")
    callback(FakeCharacteristic(), bytearray(settings_frame))
    callback(FakeCharacteristic(), bytearray(conflict_frame))
    support = client._runtime_model_support()
    assert client._identity_conflicted
    assert client._settings_keepalive_authorization_pending(support)
    fake.writes.clear()
    client._initial_settings_keepalive_pending = False
    client._last_settings_keepalive_monotonic = clock[0] - 541.0
    client._last_status_request_monotonic = clock[0]

    attempt_started = asyncio.Event()
    original_keepalive = client.async_send_settings_keepalive

    async def block_on_operation_lock(
        *, expected_session_generation: int | None = None, automatic: bool = False
    ) -> None:
        attempt_started.set()
        await original_keepalive(
            expected_session_generation=expected_session_generation,
            automatic=automatic,
        )

    monkeypatch.setattr(
        client, "async_send_settings_keepalive", block_on_operation_lock
    )
    await client._operation_lock.acquire()
    task = asyncio.create_task(
        maintenance_module._handle_due_settings_keepalive(client, clock[0])
    )
    await attempt_started.wait()
    clock[0] += 0.5
    callback(FakeCharacteristic(), bytearray(settings_frame))
    client._operation_lock.release()

    handled, poll_id = await task

    assert handled
    assert poll_id is not None
    assert fake.writes == [client_module.encode_status_request()]
    assert fake.disconnect_calls == 0


@pytest.mark.asyncio
async def test_disabling_keepalive_while_automatic_write_is_queued_blocks_tx(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Any,
    status_frame: bytes,
) -> None:
    options = ConnectionOptions(
        status_interval=20,
        watchdog_timeout=300,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client = make_client(options)
    fake = FakeClient()
    clock = [100.0]
    await connect_client_with_fake_transport(client, fake, monkeypatch, clock)
    assert fake.notification_callback is not None
    callback = fake.notification_callback
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    callback(FakeCharacteristic(), bytearray(status_frame))
    callback(FakeCharacteristic(), bytearray(settings_frame))
    client._last_status_request_monotonic = clock[0]
    fake.writes.clear()
    before = client._settings

    queued = asyncio.Event()
    original_keepalive = client.async_send_settings_keepalive

    async def signal_queued(
        *, expected_session_generation: int | None = None, automatic: bool = False
    ) -> None:
        queued.set()
        assert automatic
        await original_keepalive(
            expected_session_generation=expected_session_generation,
            automatic=automatic,
        )

    waits: list[float | None] = []

    async def stop_after_iteration(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "async_send_settings_keepalive", signal_queued)
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_iteration)
    await client._operation_lock.acquire()
    maintenance = asyncio.create_task(client._maintenance_loop())
    prepared = False
    try:
        await asyncio.wait_for(queued.wait(), timeout=1)
        await client.async_apply_options(
            ConnectionOptions(
                status_interval=20,
                watchdog_timeout=300,
                settings_keepalive=False,
                settings_keepalive_interval=60,
            )
        )
        prepared = True
    finally:
        if not prepared and not maintenance.done():
            maintenance.cancel()
            await asyncio.gather(maintenance, return_exceptions=True)
        client._operation_lock.release()
    try:
        await asyncio.wait_for(maintenance, timeout=1)
    except BaseException:
        if not maintenance.done():
            maintenance.cancel()
        await asyncio.gather(maintenance, return_exceptions=True)
        raise

    assert fake.writes == []
    assert client._settings is before
    assert client._pending_settings_transaction is None
    assert client._settings_keepalive_retry_not_before_monotonic is None
    assert client._last_settings_keepalive_attempt_monotonic is None
    assert fake.disconnect_calls == 0
    assert len(waits) == 1


@pytest.mark.asyncio
async def test_keepalive_authorization_is_rechecked_after_session_evidence(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Any,
    status_frame: bytes,
) -> None:
    options = ConnectionOptions(
        status_interval=20,
        watchdog_timeout=300,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client = make_client(options)
    _set_device_identity(client, None)
    client._settings = None
    fake = FakeClient()
    clock = [100.0]
    await connect_client_with_fake_transport(client, fake, monkeypatch, clock)
    assert fake.notification_callback is not None
    callback = fake.notification_callback
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    name_frame = notification_builder(0x35, b"AP R600 V2.0")
    callback(FakeCharacteristic(), bytearray(status_frame))
    callback(FakeCharacteristic(), bytearray(settings_frame))
    assert not client._runtime_model_support().capabilities.write_settings_keepalive

    fake.writes.clear()
    client._last_status_request_monotonic = clock[0]

    async def stop_after_iteration(timeout: float | None) -> None:
        del timeout
        client._stop_event.set()

    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_iteration)
    await client._maintenance_loop()
    assert fake.writes == [client_module.encode_status_request()]
    assert fake.disconnect_calls == 0

    client._stop_event.clear()
    clock[0] = 101.0
    callback(FakeCharacteristic(), bytearray(name_frame))
    callback(FakeCharacteristic(), bytearray(settings_frame))
    assert client._runtime_model_support().capabilities.write_settings_keepalive
    await client._maintenance_loop()
    assert fake.writes == [client_module.encode_status_request()]
    assert fake.disconnect_calls == 0

    client._stop_event.clear()
    clock[0] = 120.0
    callback(FakeCharacteristic(), bytearray(status_frame))
    await client._maintenance_loop()
    assert fake.writes == [
        client_module.encode_status_request(),
        _encode_current_settings_control(client),
    ]
    assert client._pending_settings_transaction is not None
    assert fake.disconnect_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["AP R1500 LITE"])
async def test_unauthorized_profiles_keep_ordinary_status_polling(
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    notification_builder: Any,
    status_frame: bytes,
) -> None:
    options = ConnectionOptions(
        status_interval=20,
        watchdog_timeout=300,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client = make_client(options, name=name)
    fake = FakeClient()
    clock = [100.0]
    await connect_client_with_fake_transport(client, fake, monkeypatch, clock)
    assert fake.notification_callback is not None
    callback = fake.notification_callback
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    callback(FakeCharacteristic(), bytearray(status_frame))
    callback(FakeCharacteristic(), bytearray(settings_frame))
    client._last_status_request_monotonic = clock[0]
    fake.writes.clear()

    async def stop_after_iteration(timeout: float | None) -> None:
        del timeout
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_iteration)
    await client._maintenance_loop()
    assert fake.writes == []
    assert fake.disconnect_calls == 0

    client._stop_event.clear()
    clock[0] = 120.0
    callback(FakeCharacteristic(), bytearray(status_frame))
    await client._maintenance_loop()
    assert fake.writes == [client_module.encode_status_request()]
    assert fake.disconnect_calls == 0


def test_protocol_incompatible_profile_does_not_schedule_keepalive() -> None:
    client = make_client(ConnectionOptions(settings_keepalive=True), name="AP S500")

    support = client._runtime_model_support()

    assert not support.supported
    assert client._settings_keepalive_deadline(100.0) is None


@pytest.mark.asyncio
async def test_stale_recovery_calls_cannot_write_or_disconnect_new_session() -> None:
    client = make_client(ConnectionOptions(settings_keepalive=True))
    old_fake = connect_fake(client)
    new_fake = FakeClient()
    _set_client_transport(client, new_fake)
    client._active_session_generation = 2
    client._connected = True

    with pytest.raises(NotConnectedError):
        await client.async_request_status(expected_session_generation=1)
    with pytest.raises(NotConnectedError):
        await client.async_send_settings_keepalive(expected_session_generation=1)
    await client.async_reconnect(
        "Settings confirmation unavailable; renewing BLE session",
        category="settings_recovery",
        expected_session_generation=1,
    )

    assert new_fake.writes == []
    assert new_fake.disconnect_calls == 0
    assert old_fake.disconnect_calls == 0
    assert client._connected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "missing_generation",
        "generation_replaced",
        "status_generation_replaced",
        "status_time_unchanged",
        "transport_generation_replaced",
    ],
)
async def test_keepalive_recovery_is_scoped_to_current_session_generation(
    scenario: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = ConnectionOptions(
        status_interval=20,
        stale_timeout=120,
        watchdog_timeout=300,
        settings_stale_timeout=180,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client = make_client(options)
    fake = connect_fake(client)
    _set_device_identity(client, None)
    client._session_hardware_revision = None
    clock = [160.0]
    client._connected_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._status_monotonic = 100.0
    client._settings_monotonic = 100.0
    client._last_status_request_monotonic = 100.0
    client._last_settings_keepalive_monotonic = 100.0
    client._initial_settings_keepalive_pending = False
    monkeypatch.setattr(client, "_loop_time", lambda: clock[0])
    assert client._settings_keepalive_deadline(clock[0]) == pytest.approx(160.0)
    if scenario == "missing_generation":
        client._active_session_generation = None

    async def send_keepalive(
        *, expected_session_generation: int | None = None, automatic: bool = False
    ) -> None:
        assert expected_session_generation == 1
        assert automatic
        if scenario in {"generation_replaced", "transport_generation_replaced"}:
            client._active_session_generation = 2
        if scenario == "transport_generation_replaced":
            raise TimeoutError("session changed during keepalive write")
        raise StateUnavailableError("settings authorization is unavailable")

    status_requests = 0

    async def request_status(
        *,
        expected_session_generation: int | None = None,
        _maintenance_poll_id: int | None = None,
    ) -> None:
        nonlocal status_requests
        assert _maintenance_poll_id is not None
        assert expected_session_generation == 1
        status_requests += 1
        if scenario == "status_generation_replaced":
            client._active_session_generation = 2

    async def stop_after_iteration(timeout: float | None) -> None:
        del timeout
        client._stop_event.set()

    monkeypatch.setattr(client, "async_send_settings_keepalive", send_keepalive)
    monkeypatch.setattr(client, "async_request_status", request_status)
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_iteration)
    await client._maintenance_loop()

    assert status_requests == int(
        scenario in {"status_generation_replaced", "status_time_unchanged"}
    )
    assert fake.writes == []
    assert fake.disconnect_calls == 0
    if scenario == "status_time_unchanged":
        assert client._settings_keepalive_retry_not_before_monotonic == pytest.approx(
            180.0
        )
    else:
        assert client._settings_keepalive_retry_not_before_monotonic is None


@pytest.mark.asyncio
async def test_guarded_reconnect_preserves_existing_disconnect_reason_category(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(ConnectionOptions(settings_keepalive=True))
    fake = connect_fake(client)
    client._disconnect_reason_category = "transport_watchdog"
    categories: list[str | None] = []
    monkeypatch.setattr(
        client,
        "_request_disconnect",
        lambda generation: categories.append(client._disconnect_reason_category),
    )

    await client.async_reconnect(
        "Settings confirmation unavailable; renewing BLE session",
        category="settings_recovery",
        expected_session_generation=1,
    )

    assert categories == ["transport_watchdog"]
    assert fake.disconnect_calls == 1
    assert not client._connected
