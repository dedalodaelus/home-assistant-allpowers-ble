"""Connection-loop, maintenance, probing, and lifecycle tests."""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Any
from unittest.mock import Mock

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.device_client.observer import ClientObserver
from custom_components.allpowers_ble.protocol import StateUnavailableError
from tests._client_runtime.support import (
    IterationStop,
    _emit_fake_notification,
    _encode_current_settings_control,
    _keepalive_retry_deadline_is_clear,
    _last_wait_is_positive,
    _make_fake_notification_handler,
    _pending_settings_transaction_is_clear,
    _pending_settings_transaction_is_present,
    _settings_blocked_version_is_clear,
    _status_poll_retry_deadline_is_clear,
    connect_client_with_fake_transport,
    connect_fake,
    fake_notification_characteristic,
    make_client,
    AutoStatusClient,
)
from tests.ha_stubs import (
    FakeBleakError,
    FakeCharacteristic,
    FakeClient,
)
from tests.helpers import settings, status


@pytest.mark.asyncio
async def test_maintenance_status_request_respects_configured_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(status_interval=30, watchdog_timeout=300)
    client = make_client(options)
    client._connected = True
    client._active_session_generation = 1
    client._connected_monotonic = 100.0
    client._status_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._last_status_request_monotonic = 100.0
    now = 120.0
    status_requests = 0
    waits: list[float | None] = []

    def loop_time() -> float:
        return now

    async def request_status() -> None:
        nonlocal status_requests
        status_requests += 1

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    client._loop_time = loop_time  # type: ignore[method-assign]
    monkeypatch.setattr(client, "async_request_status", request_status)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)

    await client._maintenance_loop()

    assert status_requests == 0
    assert waits == [pytest.approx(10.0)]

    due_client = make_client(options)
    due_client._connected = True
    due_client._active_session_generation = 1
    due_client._connected_monotonic = 100.0
    due_client._status_monotonic = 100.0
    due_client._last_packet_monotonic = 100.0
    due_client._last_status_request_monotonic = 100.0
    due_client._status_poll_retry_not_before_monotonic = 125.0
    due_now = 130.0
    due_requests = 0
    due_waits: list[float | None] = []

    def due_loop_time() -> float:
        return due_now

    async def due_request_status(**kwargs: Any) -> None:
        assert kwargs["_maintenance_poll_id"] > 0
        nonlocal due_requests
        due_requests += 1
        due_client._last_status_request_monotonic = due_now

    async def due_wait_for_wakeup(timeout: float | None) -> None:
        due_waits.append(timeout)
        due_client._stop_event.set()

    due_client._loop_time = due_loop_time  # type: ignore[method-assign]
    monkeypatch.setattr(due_client, "async_request_status", due_request_status)
    monkeypatch.setattr(
        due_client,
        "_wait_for_maintenance_wakeup",
        due_wait_for_wakeup,
    )

    await due_client._maintenance_loop()

    assert due_requests == 1
    assert due_waits == [pytest.approx(0.001)]
    assert due_client._status_poll_retry_not_before_monotonic is None


@pytest.mark.asyncio
async def test_due_status_poll_recovers_disconnected_current_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(status_interval=30, watchdog_timeout=300)
    client = make_client(options)
    fake = connect_fake(client)
    observer = Mock(spec=ClientObserver)
    client.attach_observer(observer)
    fake.is_connected = False  # disconnect callback delivery is delayed
    now = 130.0
    client._connected_monotonic = 100.0
    client._status_monotonic = now
    client._last_packet_monotonic = now
    client._last_status_request_monotonic = 100.0
    client._status_poll_retry_not_before_monotonic = 120.0
    waits: list[float | None] = []

    monkeypatch.setattr(client, "_loop_time", lambda: now)

    async def wait_for_wakeup(timeout: float | None) -> None:
        assert timeout is None
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)
    await client._maintenance_loop()

    assert fake.writes == []
    assert fake.disconnect_calls == 1
    assert client._active_session_generation is None
    assert _status_poll_retry_deadline_is_clear(client)
    observer.connection.assert_called_once_with(
        "disconnected", 1, stage="unsolicited_disconnect"
    )


@pytest.mark.asyncio
async def test_failed_due_status_poll_sets_bounded_retry_without_success_evidence(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    options = ConnectionOptions(
        status_interval=60,
        stale_timeout=120,
        watchdog_timeout=300,
    )
    client = make_client(options)
    fake = AutoStatusClient(status_frame)
    fake.status_requests = 1
    connect_fake(client, fake)
    fake.notification_callback = _make_fake_notification_handler(client, 1, fake)
    fake.raise_on_write = FakeBleakError("synthetic status transport rejection")
    client._status = status()
    client._connected_monotonic = 100.0
    client._status_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._last_status_request_monotonic = 40.0
    client._ready_event.set()
    client._runtime_failure_count = 1
    now = [100.0]
    monkeypatch.setattr(client, "_loop_time", lambda: now[0])
    waits: list[float | None] = []
    wait_calls = 0

    async def hold_connection_task() -> None:
        await asyncio.Event().wait()

    connection_task = asyncio.create_task(hold_connection_task())
    maintenance_task = asyncio.create_task(client._maintenance_loop())
    client._connection_task = connection_task
    client._maintenance_task = maintenance_task

    async def wait_for_wakeup(timeout: float | None) -> None:
        nonlocal wait_calls
        waits.append(timeout)
        wait_calls += 1
        if wait_calls == 1:
            assert client._disconnect_event.is_set()
            assert timeout == pytest.approx(30.0)
            assert fake.write_attempts == [client_module.encode_status_request()]
            assert client._last_status_request_monotonic == 40.0
            assert client._runtime_status_poll_id is None
            assert client.functional_recovery_count == 0
            assert not client._functional_health_event.is_set()
            assert client._status_poll_retry_not_before_monotonic == 130.0
            now[0] = 101.0
        elif wait_calls == 2:
            assert client._disconnect_event.is_set()
            assert timeout == pytest.approx(29.0)
            assert fake.write_attempts == [client_module.encode_status_request()]
            assert client._last_status_request_monotonic == 40.0
            assert client._runtime_status_poll_id is None
            assert client.functional_recovery_count == 0
            assert not client._functional_health_event.is_set()
            now[0] = 130.0
            # Clear the pending teardown only to isolate the scheduler's success path;
            # real supervision replaces the failed transport instead.
            client._disconnect_event.clear()
            fake.raise_on_write = None
        elif wait_calls == 3:
            assert timeout == pytest.approx(60.0)
            assert fake.write_attempts == [
                client_module.encode_status_request(),
                client_module.encode_status_request(),
            ]
            assert fake.writes == [client_module.encode_status_request()]
            assert client._last_status_request_monotonic == 130.0
            assert client._runtime_status_poll_id is None
            assert client.functional_recovery_count == 1
            assert client._functional_health_event.is_set()
            client._stop_event.set()
        else:
            raise AssertionError("maintenance loop exceeded its bounded iterations")

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)
    try:
        await maintenance_task
    finally:
        connection_task.cancel()
        await asyncio.gather(connection_task, return_exceptions=True)

    assert client._last_status_request_monotonic == 130.0
    assert client._status_poll_retry_not_before_monotonic is None
    assert not client._disconnect_event.is_set()
    assert waits == [pytest.approx(30.0), pytest.approx(29.0), pytest.approx(60.0)]


@pytest.mark.asyncio
async def test_obsolete_status_poll_does_not_recover_or_throttle_new_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(ConnectionOptions(status_interval=30, watchdog_timeout=300))
    fake = connect_fake(client)
    client._connected = True
    client._connected_monotonic = 100.0
    client._status_monotonic = 130.0
    client._last_packet_monotonic = 130.0
    client._last_status_request_monotonic = 100.0
    monkeypatch.setattr(client, "_loop_time", lambda: 130.0)
    recoveries: list[int | None] = []

    async def record_recovery(
        reason: str,
        *,
        category: str = "manual",
        expected_session_generation: int | None = None,
    ) -> None:
        del reason, category
        recoveries.append(expected_session_generation)

    async def wait_for_wakeup(timeout: float | None) -> None:
        del timeout
        client._stop_event.set()

    monkeypatch.setattr(client, "async_reconnect", record_recovery)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)
    await client._operation_lock.acquire()
    maintenance = asyncio.create_task(client._maintenance_loop())
    await asyncio.sleep(0)
    client._active_session_generation = 2
    client._operation_lock.release()
    await maintenance

    assert client._active_session_generation == 2
    assert client._status_poll_retry_not_before_monotonic is None
    assert recoveries == []
    assert fake.writes == []


@pytest.mark.asyncio
async def test_maintenance_settings_keepalive_respects_configured_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=300,
        watchdog_timeout=300,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client = make_client(options)
    client._connected = True
    client._active_session_generation = 1
    client._connected_monotonic = 100.0
    client._status_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._last_status_request_monotonic = 110.0
    client._settings = settings()
    client._settings_monotonic = 100.0
    client._last_settings_keepalive_monotonic = 100.0
    client._initial_settings_keepalive_pending = False
    now = 150.0
    keepalive_sends = 0
    waits: list[float | None] = []

    def loop_time() -> float:
        return now

    async def send_keepalive(*, automatic: bool = False) -> None:
        assert automatic
        nonlocal keepalive_sends
        keepalive_sends += 1

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    client._loop_time = loop_time  # type: ignore[method-assign]
    monkeypatch.setattr(client, "async_send_settings_keepalive", send_keepalive)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)

    await client._maintenance_loop()

    assert keepalive_sends == 0
    assert waits == [pytest.approx(10.0)]

    due_client = make_client(options)
    due_client._connected = True
    due_client._active_session_generation = 1
    due_client._connected_monotonic = 100.0
    due_client._status_monotonic = 100.0
    due_client._last_packet_monotonic = 100.0
    due_client._last_status_request_monotonic = 110.0
    due_client._settings = settings()
    due_client._settings_monotonic = 100.0
    due_client._last_settings_keepalive_monotonic = 100.0
    due_client._initial_settings_keepalive_pending = False
    due_now = 160.0
    due_keepalive_sends = 0
    due_waits: list[float | None] = []

    def due_loop_time() -> float:
        return due_now

    async def due_send_keepalive(
        *, expected_session_generation: int | None = None, automatic: bool = False
    ) -> None:
        assert expected_session_generation == 1
        assert automatic
        nonlocal due_keepalive_sends
        due_keepalive_sends += 1
        due_client._last_settings_keepalive_monotonic = due_now

    async def due_wait_for_wakeup(timeout: float | None) -> None:
        due_waits.append(timeout)
        due_client._stop_event.set()

    due_client._loop_time = due_loop_time  # type: ignore[method-assign]
    monkeypatch.setattr(due_client, "async_send_settings_keepalive", due_send_keepalive)
    monkeypatch.setattr(
        due_client,
        "_wait_for_maintenance_wakeup",
        due_wait_for_wakeup,
    )

    await due_client._maintenance_loop()

    assert due_keepalive_sends == 1
    assert due_waits == [pytest.approx(60.0)]


@pytest.mark.asyncio
async def test_maintenance_keepalive_sends_real_settings_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=300,
        watchdog_timeout=300,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client = make_client(options)
    fake = connect_fake(client)
    current_settings = settings()
    client._settings = current_settings
    client._connected_monotonic = 100.0
    client._status_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._last_status_request_monotonic = 110.0
    client._settings_monotonic = 100.0
    client._last_settings_keepalive_monotonic = 100.0
    client._settings_keepalive_retry_not_before_monotonic = 160.0
    client._initial_settings_keepalive_pending = False
    now = 160.0
    waits: list[float | None] = []

    def loop_time() -> float:
        return now

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    client._loop_time = loop_time  # type: ignore[method-assign]
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)

    await client._maintenance_loop()

    assert fake.writes == [client_module.encode_settings_control(current_settings)]
    assert client._last_settings_keepalive_monotonic == pytest.approx(now)
    assert client._last_settings_keepalive_attempt_monotonic is None
    assert _keepalive_retry_deadline_is_clear(client)
    assert _pending_settings_transaction_is_present(client)
    assert client._settings_keepalive_deadline(now) == pytest.approx(
        now + options.settings_keepalive_interval
    )
    assert waits == [pytest.approx(60.0)]


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["automatic_keepalive", "mutation"])
async def test_settings_status_only_cycles_renew_session_without_replaying_mutation(
    command: str,
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    options = ConnectionOptions(settings_keepalive=True)
    client = make_client(options)
    fake = connect_fake(client)
    now = 100.0
    client._connected_monotonic = now
    client._settings_monotonic = now
    client._status_monotonic = now
    client._last_packet_monotonic = now
    client._last_status_request_monotonic = now
    client._settings_keepalive_retry_not_before_monotonic = now
    monkeypatch.setattr(client, "_loop_time", lambda: now)
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    waits: list[float | None] = []

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)
    if command == "automatic_keepalive":
        await client._maintenance_loop()
    else:
        await client.async_set_eco(False)
    assert len(fake.writes) == 1
    assert _keepalive_retry_deadline_is_clear(client)
    assert _pending_settings_transaction_is_present(client)
    original_frame = fake.writes[0]
    original_version = client._settings_version

    for _ in range(3):
        client._stop_event.clear()
        now += options.settings_keepalive_interval
        _emit_fake_notification(client, status_frame)
        client._last_status_request_monotonic = now
        await client._maintenance_loop()
        assert fake.disconnect_calls == 1
        assert not client._connected
        assert client._pending_settings_transaction is None
        assert client._freshness(now) == (False, False)
        assert client._settings_version == original_version
        assert waits[-1] is None
        assert fake.writes in ([], [original_frame])
        with pytest.raises(
            StateUnavailableError, match="Unsupported settings keepalive"
        ):
            await client.async_send_settings_keepalive()

        old_handler = _make_fake_notification_handler(client, 1, fake)
        fake = connect_fake(client)
        client._settings = None
        client._settings_monotonic = None
        client._last_settings_keepalive_monotonic = None
        client._connected_monotonic = now
        old_handler(fake_notification_characteristic(), bytearray(settings_frame))
        assert client._settings is None
        client._stop_event.clear()
        now += options.status_interval
        _emit_fake_notification(client, status_frame)
        client._last_status_request_monotonic = now
        await client._maintenance_loop()
        assert fake.disconnect_calls == 0
        assert fake.writes == []
        assert _last_wait_is_positive(waits)

    client._stop_event.clear()
    _emit_fake_notification(client, settings_frame)
    client._initial_settings_keepalive_pending = True
    client._last_status_request_monotonic = now
    await client._maintenance_loop()
    assert fake.writes == [_encode_current_settings_control(client)]
    assert client._settings_blocked_until_version is None
    if command == "mutation":
        assert fake.writes[0] != original_frame


@pytest.mark.asyncio
async def test_maintenance_defers_pending_settings_then_renews_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=20,
        watchdog_timeout=300,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client = make_client(options)
    fake = connect_fake(client)
    now = 100.0
    monkeypatch.setattr(client, "_loop_time", lambda: now)
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    client._settings_monotonic = now
    await client.async_set_eco(False)
    pending = client._pending_settings_transaction
    assert pending is not None
    original_frame = fake.writes[0]
    waits: list[float | None] = []

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)
    now = 159.0
    client._status_monotonic = now
    client._last_packet_monotonic = now
    client._last_status_request_monotonic = now
    await client._maintenance_loop()
    assert fake.writes == [original_frame]
    assert client._pending_settings_transaction is pending
    assert waits == [pytest.approx(1.0)]

    client._stop_event.clear()
    now = pending.sent_monotonic + options.settings_keepalive_interval
    client._status_monotonic = now
    client._last_packet_monotonic = now
    client._last_status_request_monotonic = now
    await client._maintenance_loop()
    assert fake.writes == [original_frame]
    assert fake.disconnect_calls == 1
    assert not client._connected
    assert _pending_settings_transaction_is_clear(client)
    assert _settings_blocked_version_is_clear(client)
    assert waits[-1] is None


@pytest.mark.asyncio
async def test_maintenance_keepalive_renews_session_with_stale_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=20,
        watchdog_timeout=300,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client = make_client(options)
    fake = connect_fake(client)
    client._connected_monotonic = 100.0
    client._status_monotonic = 1000.0
    client._last_packet_monotonic = 1000.0
    client._last_status_request_monotonic = 995.0
    client._settings_monotonic = 100.0
    client._last_settings_keepalive_monotonic = 100.0
    client._initial_settings_keepalive_pending = False
    now = 1000.0
    waits: list[float | None] = []

    def loop_time() -> float:
        return now

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    client._loop_time = loop_time  # type: ignore[method-assign]
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)

    await client._maintenance_loop()

    assert fake.writes == []
    assert fake.disconnect_calls == 1
    assert not client._connected
    assert client._last_settings_keepalive_monotonic == pytest.approx(100.0)
    assert client._last_settings_keepalive_attempt_monotonic is None
    assert waits == [None]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport_error", [False, True])
async def test_initial_keepalive_invalid_settings_reads_with_bounded_backoff(
    transport_error: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = make_client(ConnectionOptions(settings_keepalive=True, status_interval=20))
    fake = connect_fake(client)
    now = 100.0
    client._connected_monotonic = now
    client._settings = settings(eco_timeout_hours=9)
    client._settings_monotonic = now
    client._status_monotonic = now
    client._last_packet_monotonic = now
    client._last_status_request_monotonic = now
    monkeypatch.setattr(client, "_loop_time", lambda: now)
    if transport_error:
        fake.raise_on_write = FakeBleakError("read recovery failed")
    waits: list[float | None] = []

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)
    for _ in range(1 if transport_error else 2):
        client._stop_event.clear()
        await client._maintenance_loop()
        assert client._settings_keepalive_deadline(now) == pytest.approx(now + 20)
        assert waits[-1] == pytest.approx(20.0)
        assert fake.disconnect_calls == 0
        assert client._pending_settings_transaction is None
        now += 20
        client._status_monotonic = now
        client._last_packet_monotonic = now
    assert fake.writes == (
        [] if transport_error else [client_module.encode_status_request()] * 2
    )
    assert client._disconnect_event.is_set() is transport_error


@pytest.mark.asyncio
@pytest.mark.parametrize("sustained_invalid", [False, True])
async def test_invalid_settings_notifications_preserve_keepalive_retry_budget(
    sustained_invalid: bool,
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

    valid_settings = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    invalid_settings = notification_builder(0x03, bytes((0xA1, 9, 0, 0, 0x03, 0x11)))
    callback = fake.notification_callback
    callback(FakeCharacteristic(), bytearray(status_frame))
    callback(FakeCharacteristic(), bytearray(valid_settings))
    keepalive_settings = client._settings
    assert keepalive_settings is not None
    callback(FakeCharacteristic(), bytearray(invalid_settings))
    assert client._runtime_model_support().capabilities.write_settings_keepalive

    fake.writes.clear()
    fake.write_responses.clear()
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
    original_status = client.async_request_status
    recovering = False
    status_requests: list[tuple[str, float]] = []

    async def send_keepalive(
        *, expected_session_generation: int | None = None, automatic: bool = False
    ) -> None:
        nonlocal recovering
        assert automatic
        try:
            if expected_session_generation is None:
                await original_keepalive(automatic=automatic)
            else:
                await original_keepalive(
                    expected_session_generation=expected_session_generation,
                    automatic=automatic,
                )
        except StateUnavailableError:
            recovering = True
            raise

    async def request_status(
        *,
        expected_session_generation: int | None = None,
        _maintenance_poll_id: int | None = None,
    ) -> None:
        nonlocal recovering
        assert _maintenance_poll_id is not None
        kind = "recovery" if recovering else "ordinary"
        recovering = False
        status_requests.append((kind, clock[0]))
        kwargs: dict[str, int] = {}
        if expected_session_generation is not None:
            kwargs["expected_session_generation"] = expected_session_generation
        if _maintenance_poll_id is not None:
            kwargs["_maintenance_poll_id"] = _maintenance_poll_id
        await original_status(**kwargs)

    monkeypatch.setattr(client, "async_send_settings_keepalive", send_keepalive)
    monkeypatch.setattr(client, "async_request_status", request_status)
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    iterations = 61 if sustained_invalid else 41
    client._stop_event = IterationStop(iterations=iterations)  # type: ignore[assignment]
    waits: list[float | None] = []

    async def notify_each_second(timeout: float | None) -> None:
        waits.append(timeout)
        clock[0] += 1
        callback(FakeCharacteristic(), bytearray(status_frame))
        notification = invalid_settings
        if not sustained_invalid:
            notification = (
                invalid_settings
                if client._stop_event.count % 2 == 0  # type: ignore[attr-defined]
                else valid_settings
            )
        callback(FakeCharacteristic(), bytearray(notification))
        client._stop_event.count += 1  # type: ignore[attr-defined]

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", notify_each_second)
    await client._maintenance_loop()

    assert len(waits) == iterations
    assert all(timeout is not None and timeout > 0 for timeout in waits)
    assert sum(timeout <= 0.001 for timeout in waits if timeout is not None) <= 1
    assert fake.disconnect_calls == 0

    if not sustained_invalid:
        assert transmissions == [
            (100.0, client_module.encode_status_request()),
            (120.0, client_module.encode_settings_control(keepalive_settings)),
            (121.0, client_module.encode_status_request()),
        ]
        assert status_requests == [
            ("recovery", 100.0),
            ("ordinary", 121.0),
        ]
        return

    status_request = client_module.encode_status_request()
    assert transmissions == [
        (100.0, status_request),
        (120.0, status_request),
        (140.0, status_request),
        (160.0, status_request),
    ]
    assert status_requests == [
        ("recovery", 100.0),
        ("recovery", 120.0),
        ("recovery", 140.0),
        ("recovery", 160.0),
    ]

    async def stop_after_iteration(timeout: float | None) -> None:
        del timeout
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_iteration)
    client._stop_event.clear()
    callback(FakeCharacteristic(), bytearray(status_frame))
    callback(FakeCharacteristic(), bytearray(valid_settings))
    assert client._settings == keepalive_settings
    await client._maintenance_loop()
    assert len(transmissions) == 4

    client._stop_event.clear()
    clock[0] = 179.9
    callback(FakeCharacteristic(), bytearray(status_frame))
    await client._maintenance_loop()
    assert len(transmissions) == 4

    client._stop_event.clear()
    clock[0] = 180.0
    callback(FakeCharacteristic(), bytearray(status_frame))
    await client._maintenance_loop()
    assert transmissions == [
        (100.0, status_request),
        (120.0, status_request),
        (140.0, status_request),
        (160.0, status_request),
        (180.0, client_module.encode_settings_control(keepalive_settings)),
    ]
    assert fake.disconnect_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("unknown_revision", [False, True])
async def test_volix_keepalive_recovery_requires_current_revision_evidence(
    unknown_revision: bool,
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
    client = make_client(options, name="VOLIX P1800")
    client._settings = None
    fake = FakeClient()
    clock = [100.0]
    await connect_client_with_fake_transport(client, fake, monkeypatch, clock)
    assert fake.notification_callback is not None
    callback = fake.notification_callback
    callback(FakeCharacteristic(), bytearray(status_frame))
    if unknown_revision:
        settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x99, 0x11)))
        callback(FakeCharacteristic(), bytearray(settings_frame))
        assert client._session_hardware_revision is not None
    else:
        assert client._session_hardware_revision is None

    client._last_status_request_monotonic = clock[0]
    fake.writes.clear()
    deadline = client._settings_keepalive_deadline(160.0)
    assert deadline == (None if unknown_revision else pytest.approx(160.0))

    async def stop_after_iteration(timeout: float | None) -> None:
        del timeout
        client._stop_event.set()

    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_after_iteration)
    clock[0] = 160.0
    callback(FakeCharacteristic(), bytearray(status_frame))
    await client._maintenance_loop()

    assert all(
        frame != _encode_current_settings_control(client) for frame in fake.writes
    )
    if unknown_revision:
        assert fake.writes == [client_module.encode_status_request()]
        assert fake.disconnect_calls == 0
        assert client._connected
    else:
        assert fake.writes == []
        assert fake.disconnect_calls == 1
        assert not client._connected


class ReturnStop:
    """Event-like object whose wait completes and then stops the loop."""

    def __init__(self) -> None:
        self.stopped = False

    def is_set(self) -> bool:
        return self.stopped

    async def wait(self) -> None:
        self.stopped = True


@pytest.mark.asyncio
async def test_maintenance_stop_disconnected_and_keepalive_not_due() -> None:
    stopped = make_client()
    stopped._stop_event = ReturnStop()  # type: ignore[assignment]
    await stopped._maintenance_loop()

    disconnected = make_client()
    disconnected._stop_event = IterationStop()  # type: ignore[assignment]
    await disconnected._maintenance_loop()

    options = ConnectionOptions(settings_keepalive=True)
    not_due = make_client(options)
    not_due._connected = True
    not_due._connected_monotonic = monotonic()
    not_due._last_packet_monotonic = monotonic()
    not_due._last_status_request_monotonic = monotonic()
    not_due._settings = settings()
    not_due._settings_monotonic = monotonic()
    not_due._last_settings_keepalive_monotonic = monotonic()
    not_due._initial_settings_keepalive_pending = False
    not_due._stop_event = IterationStop()  # type: ignore[assignment]
    await not_due._maintenance_loop()
