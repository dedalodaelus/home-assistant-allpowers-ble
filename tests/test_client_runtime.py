"""Connection-loop, maintenance, probing, and lifecycle tests."""

from __future__ import annotations

import asyncio
from time import monotonic
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import (
    AllpowersBLEClient,
    DeviceNotFoundError,
    NotConnectedError,
    ProbeConnectionTimeoutError,
    ProbeGattValidationError,
    ProbeNotificationSetupError,
    RuntimeTaskFailureError,
    UnsupportedDeviceError,
)
from custom_components.allpowers_ble.client_observer import ClientObserver
from custom_components.allpowers_ble.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import StateUnavailableError
from custom_components.allpowers_ble.route_attribution import ConnectedRoute

from tests.ha_stubs import (
    FakeBleakError,
    FakeCharacteristic,
    FakeClient,
    FakeDevice,
)
from tests.helpers import FakeHass, settings, status


class Services:
    """GATT collection with service-owned characteristics."""

    def __init__(
        self,
        *,
        service: bool = True,
        characteristics: bool = True,
        notify_properties: tuple[str, ...] = ("notify",),
        write_properties: tuple[str, ...] = ("write-without-response",),
    ) -> None:
        self.notify = FakeCharacteristic(notify_properties)
        self.write = FakeCharacteristic(write_properties)
        self.service = service
        self.characteristics = characteristics
        self.required_service = SimpleNamespace(
            get_characteristic=self._get_characteristic
        )

    def _get_characteristic(self, uuid: str) -> object | None:
        if not self.characteristics:
            return None
        return {
            client_module.NOTIFY_UUID: self.notify,
            client_module.WRITE_UUID: self.write,
        }.get(uuid)

    def get_service(self, uuid: str) -> object | None:
        if self.service and uuid == client_module.SERVICE_UUID:
            return self.required_service
        return None

    def get_characteristic(self, uuid: str) -> object | None:
        return self._get_characteristic(uuid)


class IterationStop:
    """Event-like object that permits a fixed number of maintenance iterations."""

    def __init__(self, iterations: int = 1) -> None:
        self.iterations = iterations
        self.count = 0

    def is_set(self) -> bool:
        return self.count >= self.iterations

    async def wait(self) -> None:
        self.count += 1
        raise TimeoutError

    def set(self) -> None:
        self.count = self.iterations

    def clear(self) -> None:
        self.count = 0


def make_client(
    options: ConnectionOptions | None = None,
    *,
    name: str = "ALLPOWERS R600",
) -> AllpowersBLEClient:
    client = AllpowersBLEClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name=name,
        device_identity=name,
        options=options or ConnectionOptions(),
    )
    client._settings = settings()
    return client


def connect_fake(client: AllpowersBLEClient) -> FakeClient:
    fake = FakeClient()
    client._client = fake
    client._write_characteristic = FakeCharacteristic()
    client._connected = True
    client._active_session_generation = 1
    client._disconnect_event.clear()
    client._settings = settings()
    client._connected_monotonic = monotonic()
    return fake


async def connect_client_with_fake_transport(
    client: AllpowersBLEClient,
    fake: FakeClient,
    monkeypatch: pytest.MonkeyPatch,
    clock: list[float],
) -> None:
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_loop_time", lambda: clock[0])
    await client._connect_once()
    assert fake.notification_callback is not None


class AutoStatusClient(FakeClient):
    """GATT fake that emits status only after an observed status request."""

    def __init__(
        self,
        status_frame: bytes,
        *,
        fail_maintenance_requests: int = 0,
        disconnect_failures: int = 0,
    ) -> None:
        super().__init__()
        self.services = Services()
        self.status_frame = status_frame
        self.fail_maintenance_requests = fail_maintenance_requests
        self.disconnect_failures = disconnect_failures
        self.status_requests = 0
        self.notify_started = asyncio.Event()
        self.maintenance_failed = asyncio.Event()
        self.maintenance_status_received = asyncio.Event()

    async def start_notify(
        self,
        characteristic: object,
        callback: Any,
    ) -> None:
        await super().start_notify(characteristic, callback)
        self.notify_started.set()

    async def write_gatt_char(
        self,
        characteristic: object,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        await super().write_gatt_char(
            characteristic,
            data,
            response=response,
        )
        if data != client_module.encode_status_request():
            return
        self.status_requests += 1
        if self.status_requests >= 2 and self.fail_maintenance_requests:
            self.fail_maintenance_requests -= 1
            self.maintenance_failed.set()
            raise RuntimeError("injected maintenance transport failure")
        if self.status_requests >= 2:
            self.maintenance_status_received.set()
        assert self.notification_callback is not None
        self.notification_callback(
            FakeCharacteristic(),
            bytearray(self.status_frame),
        )

    async def disconnect(self) -> None:
        if self.disconnect_failures:
            self.disconnect_failures -= 1
            self.disconnect_calls += 1
            raise RuntimeError("injected disconnect failure")
        await super().disconnect()


def test_observed_route_is_scoped_to_the_live_session() -> None:
    client = make_client()
    assert client.observed_route == "unverified"

    connect_fake(client)
    assert client.observed_route == "unverified"

    client._connected_route = (
        1,
        ConnectedRoute("local_adapter", "bluez", "bluez_device_path", "hci0"),
    )
    assert client.observed_route == "local_adapter"

    client._active_session_generation = 2
    assert client.observed_route == "unverified"

    client._active_session_generation = 1
    client._connected = False
    assert client.observed_route == "unverified"


@pytest.mark.asyncio
async def test_start_is_idempotent_and_stop_cancels_owned_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()

    async def long_running() -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(client, "_connection_loop", long_running)
    monkeypatch.setattr(client, "_maintenance_loop", long_running)
    updates = 0

    def update() -> None:
        nonlocal updates
        updates += 1

    client.set_update_callback(update)
    await client.async_start()
    first_task = client._connection_task
    await client.async_start()
    assert client._connection_task is first_task
    assert client._maintenance_task is not None

    await client.async_stop()
    assert client._connection_task is None
    assert client._maintenance_task is None
    assert client._refresh_task is None
    assert client._update_callback is None
    assert updates == 0


@pytest.mark.asyncio
async def test_unexpected_maintenance_failure_recovers_through_public_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    observer = Mock(spec=ClientObserver)
    client = make_client(
        ConnectionOptions(
            status_interval=20,
            stale_timeout=60,
            watchdog_timeout=300,
        )
    )
    client.attach_observer(observer)
    first = AutoStatusClient(status_frame, fail_maintenance_requests=1)
    recovered = AutoStatusClient(status_frame)
    clients = iter((first, recovered))
    connect_calls = 0
    monkeypatch.setattr(client, "_unexpected_task_recovery_delay", lambda count: 0.0)

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        nonlocal connect_calls
        del args, kwargs
        connect_calls += 1
        return next(clients)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    try:
        await client.async_start()
        await asyncio.wait_for(first.notify_started.wait(), timeout=1)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)
        old_generation = client.active_session_generation
        assert old_generation is not None
        before_disconnect = client.snapshot()
        client._last_status_request_monotonic = None
        client._wake_maintenance_loop()

        await asyncio.wait_for(first.maintenance_failed.wait(), timeout=1)
        await asyncio.wait_for(recovered.notify_started.wait(), timeout=3)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)
        assert client.functional_recovery_count == 0
        assert not client._functional_health_event.is_set()
        client._last_status_request_monotonic = None
        client._wake_maintenance_loop()
        await asyncio.wait_for(recovered.maintenance_status_received.wait(), timeout=2)
        await asyncio.wait_for(client._functional_health_event.wait(), timeout=1)

        recovered_snapshot = client.snapshot()
        assert (
            recovered_snapshot.statistics.disconnects
            == before_disconnect.statistics.disconnects + 1
        )
        assert recovered_snapshot.last_disconnected_at is not None
        assert (
            recovered_snapshot.last_disconnected_at
            != before_disconnect.last_disconnected_at
        )
        disconnected_events = [
            call
            for call in observer.connection.call_args_list
            if call.args[0] == "disconnected"
        ]
        assert len(disconnected_events) == 1
        assert disconnected_events[0].args[1] == old_generation

        assert connect_calls == 2
        assert first.disconnect_calls == 1
        assert not first.is_connected
        assert client.snapshot().connected
        assert client._maintenance_task is not None
        assert not client._maintenance_task.done()
        assert client._runtime_failure_count == 0

        recovered_generation = client.active_session_generation
        assert recovered_generation is not None
        disconnects_before_concurrent_cleanup = client.snapshot().statistics.disconnects
        await asyncio.gather(
            client._disconnect_client(),
            client._disconnect_client(),
        )
        assert recovered.disconnect_calls == 1
        assert not recovered.is_connected
        assert (
            client.snapshot().statistics.disconnects
            == disconnects_before_concurrent_cleanup + 1
        )
        disconnected_events = [
            call
            for call in observer.connection.call_args_list
            if call.args[0] == "disconnected"
        ]
        assert [call.args[1] for call in disconnected_events] == [
            old_generation,
            recovered_generation,
        ]
    finally:
        await client.async_stop()


@pytest.mark.asyncio
async def test_stop_during_runtime_recovery_backoff_releases_client_without_reconnect(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    client = make_client(
        ConnectionOptions(
            status_interval=20,
            stale_timeout=60,
            watchdog_timeout=300,
        )
    )
    fake = AutoStatusClient(status_frame, fail_maintenance_requests=1)
    connect_calls = 0
    backoff_started = asyncio.Event()
    connection_waiting_for_recovery = asyncio.Event()
    recovery_done = client._runtime_recovery_done
    original_recovery_wait = recovery_done.wait

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        nonlocal connect_calls
        del args, kwargs
        connect_calls += 1
        return fake

    async def recovery_wait() -> None:
        if not recovery_done.is_set():
            connection_waiting_for_recovery.set()
        await original_recovery_wait()

    async def immediate_retry_wait(
        *,
        after_generation: int,
        timeout: float,
    ) -> bool:
        del after_generation, timeout
        return False

    def recovery_delay(failure_count: int) -> float:
        assert failure_count == 1
        backoff_started.set()
        return 30

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_unexpected_task_recovery_delay", recovery_delay)
    monkeypatch.setattr(client, "_wait_for_retry_trigger", immediate_retry_wait)
    monkeypatch.setattr(recovery_done, "wait", recovery_wait)

    try:
        await client.async_start()
        await asyncio.wait_for(fake.notify_started.wait(), timeout=1)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)
        client._last_status_request_monotonic = None
        client._wake_maintenance_loop()

        await asyncio.wait_for(fake.maintenance_failed.wait(), timeout=1)
        await asyncio.wait_for(backoff_started.wait(), timeout=1)
        await asyncio.wait_for(connection_waiting_for_recovery.wait(), timeout=1)
        assert not fake.is_connected
        assert client._client is None
        connection_task = client._connection_task
        maintenance_task = client._maintenance_task
        assert connection_task is not None
        assert maintenance_task is not None

        await client.async_stop()

        assert connection_task.done()
        assert maintenance_task.done()
        assert connection_task.cancelled()
        assert maintenance_task.cancelled()
        assert connect_calls == 1
        assert client._client is None
        assert client.functional_recovery_count == 0
        assert client.runtime_failure_reason is None
    finally:
        await client.async_stop()


@pytest.mark.asyncio
async def test_connection_loop_resumes_after_coalesced_recovery_completes() -> None:
    client = make_client()
    client._runtime_recovery_in_progress = True
    client._runtime_recovery_done.clear()

    connection_task = asyncio.create_task(client._connection_loop())
    await asyncio.sleep(0)
    assert not connection_task.done()

    client._stop_event.set()
    client._runtime_recovery_done.set()
    await connection_task


@pytest.mark.asyncio
async def test_unexpected_connection_failure_recovers_functionally(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    client = make_client(
        ConnectionOptions(
            status_interval=20,
            stale_timeout=60,
            watchdog_timeout=300,
        )
    )
    fake = AutoStatusClient(status_frame)
    connect_calls = 0

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        nonlocal connect_calls
        del args, kwargs
        connect_calls += 1
        if connect_calls == 1:
            raise RuntimeError("injected connection-attempt failure")
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_unexpected_task_recovery_delay", lambda count: 0.0)

    try:
        await client.async_start()
        await asyncio.wait_for(fake.notify_started.wait(), timeout=2)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)
        assert client.functional_recovery_count == 0
        client._last_status_request_monotonic = None
        client._wake_maintenance_loop()
        await asyncio.wait_for(fake.maintenance_status_received.wait(), timeout=1)
        await asyncio.wait_for(client._functional_health_event.wait(), timeout=1)

        assert connect_calls == 2
        assert client.functional_recovery_count == 1
        assert client._runtime_failure_count == 0
        assert client.snapshot().connected
        assert client._connection_task is not None
        assert not client._connection_task.done()
    finally:
        await client.async_stop()


@pytest.mark.asyncio
async def test_connection_loop_exit_during_retry_wait_is_supervised(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    client = make_client(
        ConnectionOptions(
            status_interval=20,
            stale_timeout=60,
            watchdog_timeout=300,
        )
    )
    first = AutoStatusClient(status_frame)
    recovered = AutoStatusClient(status_frame)
    clients = iter((first, recovered))
    connect_calls = 0
    retry_wait_failed = asyncio.Event()

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        nonlocal connect_calls
        del args, kwargs
        connect_calls += 1
        return next(clients)

    original_wait = client._wait_for_retry_trigger
    fail_retry_wait_once = True

    async def fail_retry_wait(
        *,
        after_generation: int,
        timeout: float,
    ) -> bool:
        nonlocal fail_retry_wait_once
        if fail_retry_wait_once:
            fail_retry_wait_once = False
            retry_wait_failed.set()
            raise RuntimeError("injected retry-wait failure")
        return await original_wait(
            after_generation=after_generation,
            timeout=timeout,
        )

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_wait_for_retry_trigger", fail_retry_wait)
    monkeypatch.setattr(client, "_unexpected_task_recovery_delay", lambda count: 0.0)

    try:
        await client.async_start()
        await asyncio.wait_for(first.notify_started.wait(), timeout=1)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)
        client._request_disconnect(client._advertisement_generation)
        await asyncio.wait_for(retry_wait_failed.wait(), timeout=1)
        await asyncio.wait_for(recovered.notify_started.wait(), timeout=2)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)
        client._last_status_request_monotonic = None
        client._wake_maintenance_loop()
        await asyncio.wait_for(recovered.maintenance_status_received.wait(), timeout=1)
        await asyncio.wait_for(client._functional_health_event.wait(), timeout=1)

        assert connect_calls == 2
        assert first.disconnect_calls == 1
        assert not first.is_connected
        assert client.snapshot().connected
        assert client._runtime_failure_count == 0
    finally:
        await client.async_stop()


@pytest.mark.asyncio
async def test_runtime_failure_invalidates_pending_authority_before_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder,
    status_frame: bytes,
) -> None:
    from custom_components.allpowers_ble.hil_write import KEY, GrantStore

    client = make_client(
        ConnectionOptions(
            status_interval=20,
            stale_timeout=60,
            watchdog_timeout=300,
        )
    )
    client._config_entry_id = "entry-414"
    first = AutoStatusClient(status_frame)
    recovered = AutoStatusClient(status_frame)
    clients = iter((first, recovered))

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        del args, kwargs
        return next(clients)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_unexpected_task_recovery_delay", lambda count: 0.0)

    await client.async_start()
    await asyncio.wait_for(first.notify_started.wait(), timeout=1)
    await asyncio.wait_for(client._ready_event.wait(), timeout=1)
    generation = client.active_session_generation
    assert generation is not None
    old_callback = first.notification_callback
    assert old_callback is not None

    grant_store = GrantStore()
    client._hass.data[KEY] = grant_store
    grant = grant_store.issue(
        connection_id="connection",
        user_id="user",
        entry_id="entry-414",
        identity="R600",
        hardware="0.3",
        firmware="0.2",
        generation=generation,
        feature="ac_output",
        target=True,
    )
    client._pending_output_transaction = client_module.PendingOutputTransaction(
        session_generation=generation,
        source_version=client._status_version,
        target_dc=False,
        target_ac=True,
        target_light=False,
        sent_monotonic=monotonic(),
        confirm_deadline_monotonic=monotonic() + 10,
    )
    previous_status = client.snapshot().status
    invalidated = asyncio.Event()
    client.set_update_callback(
        lambda: invalidated.set() if not client._connected else None
    )
    original_wait = client._wait_for_maintenance_wakeup
    fail_wait_once = True

    async def fail_maintenance_wait(timeout: float | None) -> None:
        nonlocal fail_wait_once
        if fail_wait_once:
            fail_wait_once = False
            raise RuntimeError("injected maintenance wait failure")
        await original_wait(timeout)

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", fail_maintenance_wait)
    await client._operation_lock.acquire()
    write = asyncio.create_task(client.async_set_ac(True))
    try:
        client._maintenance_wakeup.set()
        await asyncio.wait_for(invalidated.wait(), timeout=1)
        assert client.active_session_generation is None
        assert not client._ready_event.is_set()
        assert not client.snapshot().connected
        assert client._pending_output_transaction is None
        assert grant.token not in grant_store.grants
        assert first.is_connected

        stale_status = notification_builder(
            0x01,
            bytes((0x13, 88, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
        )
        old_callback(FakeCharacteristic(), bytearray(stale_status))
        assert client.snapshot().status == previous_status
    finally:
        client._operation_lock.release()

    with pytest.raises((NotConnectedError, StateUnavailableError)):
        await write
    await asyncio.wait_for(recovered.notify_started.wait(), timeout=3)
    await asyncio.wait_for(client._ready_event.wait(), timeout=1)
    client._last_status_request_monotonic = None
    client._wake_maintenance_loop()
    await asyncio.wait_for(recovered.maintenance_status_received.wait(), timeout=1)
    await asyncio.wait_for(client._functional_health_event.wait(), timeout=1)
    assert first.writes == [client_module.encode_status_request()]
    await client.async_stop()


@pytest.mark.asyncio
async def test_three_unrecovered_task_failures_stop_without_another_connection(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    client = make_client(
        ConnectionOptions(
            status_interval=20,
            stale_timeout=60,
            watchdog_timeout=300,
        )
    )
    fakes = [
        AutoStatusClient(status_frame, fail_maintenance_requests=1) for _ in range(3)
    ]
    next_fake = iter(fakes)
    connect_calls = 0

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        nonlocal connect_calls
        del args, kwargs
        connect_calls += 1
        return next(next_fake)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_unexpected_task_recovery_delay", lambda count: 0.0)

    try:
        await client.async_start()
        for fake in fakes:
            await asyncio.wait_for(fake.notify_started.wait(), timeout=3)
            await asyncio.wait_for(client._ready_event.wait(), timeout=1)
            client._last_status_request_monotonic = None
            client._wake_maintenance_loop()
            await asyncio.wait_for(fake.maintenance_failed.wait(), timeout=1)

        await asyncio.wait_for(client._runtime_terminal_event.wait(), timeout=1)
        assert client.runtime_failure_reason is not None
        assert client._runtime_failure_count == 3
        assert not client.snapshot().connected
        assert client._active_session_generation is None
        assert client._connection_task is not None
        assert client._maintenance_task is not None
        await asyncio.wait_for(client._connection_task, timeout=1)
        await asyncio.wait_for(client._maintenance_task, timeout=1)
        assert connect_calls == 3
        with pytest.raises(RuntimeError, match="stopped after repeated"):
            await client.async_start()
    finally:
        if client._client is not None:
            client._client.is_connected = False
        await client.async_stop()


@pytest.mark.asyncio
async def test_concurrent_task_failures_share_one_recovery_incident(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = connect_fake(client)
    monkeypatch.setattr(client, "_unexpected_task_recovery_delay", lambda count: 0.0)

    await asyncio.gather(
        client._recover_unexpected_task_failure(
            "connection",
            RuntimeError("shared failure"),
        ),
        client._recover_unexpected_task_failure(
            "maintenance",
            RuntimeError("shared failure"),
        ),
    )

    assert client._runtime_failure_count == 1
    assert client.runtime_failure_reason is None
    assert fake.disconnect_calls == 1
    assert client._client is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("task_name", "loop_name", "outcome"),
    [
        ("connection", "_connection_loop", "return"),
        ("connection", "_connection_loop", "cancel"),
        ("maintenance", "_maintenance_loop", "return"),
        ("maintenance", "_maintenance_loop", "cancel"),
    ],
)
async def test_supervisor_recovers_unexpected_loop_exit_or_cancellation(
    monkeypatch: pytest.MonkeyPatch,
    task_name: str,
    loop_name: str,
    outcome: str,
) -> None:
    client = make_client()
    recovered: list[tuple[str, BaseException]] = []
    loop_called = False

    async def unexpected_loop() -> None:
        nonlocal loop_called
        assert not loop_called
        loop_called = True
        if outcome == "cancel":
            raise asyncio.CancelledError

    async def stop_after_recovery(name: str, error: BaseException) -> None:
        recovered.append((name, error))
        client._stop_event.set()

    monkeypatch.setattr(client, loop_name, unexpected_loop)
    monkeypatch.setattr(client, "_recover_unexpected_task_failure", stop_after_recovery)
    supervisor = (
        client._run_connection_task
        if task_name == "connection"
        else client._run_maintenance_task
    )

    await supervisor()

    assert loop_called
    assert len(recovered) == 1
    assert recovered[0][0] == task_name
    if outcome == "cancel":
        assert isinstance(recovered[0][1], asyncio.CancelledError)
    else:
        assert "exited unexpectedly" in str(recovered[0][1])


@pytest.mark.asyncio
async def test_maintenance_supervisor_returns_when_loop_exits_during_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()

    async def stop_then_return() -> None:
        client._stop_event.set()

    async def unexpected_recovery(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise AssertionError("shutdown must not trigger runtime recovery")

    monkeypatch.setattr(client, "_maintenance_loop", stop_then_return)
    monkeypatch.setattr(
        client,
        "_recover_unexpected_task_failure",
        unexpected_recovery,
    )

    await client._run_maintenance_task()

    assert client._stop_event.is_set()


@pytest.mark.asyncio
async def test_runtime_recovery_stops_when_shutdown_finishes_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()

    async def finish_cleanup_then_stop() -> None:
        client._stop_event.set()

    monkeypatch.setattr(client, "_disconnect_client", finish_cleanup_then_stop)

    await client._recover_unexpected_task_failure(
        "maintenance",
        RuntimeError("injected maintenance failure"),
    )

    assert client._stop_event.is_set()
    assert client._runtime_failure_count == 1
    assert client.runtime_failure_reason is None
    assert not client._runtime_recovery_in_progress


@pytest.mark.asyncio
async def test_runtime_recovery_rejects_cleanup_that_leaves_client_connected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = connect_fake(client)

    async def incomplete_cleanup() -> None:
        return

    monkeypatch.setattr(client, "_disconnect_client", incomplete_cleanup)

    await client._recover_unexpected_task_failure(
        "maintenance",
        RuntimeError("injected maintenance failure"),
    )

    assert client.runtime_failure_reason is not None
    assert "BLE cleanup failed" in client.runtime_failure_reason
    assert client._client is fake
    assert fake.is_connected


@pytest.mark.asyncio
async def test_unpublished_client_cleanup_must_disconnect_before_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()

    class StillConnectedClient(FakeClient):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1

    fake = StillConnectedClient()
    fake.services = Services(characteristics=False)
    establish_calls = 0

    async def establish(*args: Any, **kwargs: Any) -> StillConnectedClient:
        nonlocal establish_calls
        del args, kwargs
        establish_calls += 1
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    with pytest.raises(UnsupportedDeviceError, match="Required characteristics"):
        await client._connect_once()

    assert fake.disconnect_calls == 1
    assert fake.is_connected
    assert client._client is fake
    assert client.runtime_failure_reason is not None
    assert "GATT cleanup failed" in client.runtime_failure_reason
    assert establish_calls == 1
    with pytest.raises(RuntimeTaskFailureError):
        await client.async_wait_ready(0.1)
    with pytest.raises(RuntimeError, match="stopped after repeated"):
        await client.async_start()
    assert establish_calls == 1


@pytest.mark.asyncio
async def test_unexpected_cancellation_during_recovery_is_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    cleanup_started = asyncio.Event()

    async def blocked_cleanup() -> None:
        cleanup_started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(client, "_disconnect_client", blocked_cleanup)
    recovery = asyncio.create_task(
        client._recover_unexpected_task_failure(
            "connection",
            RuntimeError("injected connection failure"),
        )
    )
    await cleanup_started.wait()
    recovery.cancel()

    with pytest.raises(asyncio.CancelledError):
        await recovery

    assert client.runtime_failure_reason is not None
    assert "cancelled during BLE cleanup" in client.runtime_failure_reason
    assert client._runtime_terminal_event.is_set()
    assert not client._runtime_recovery_in_progress
    with pytest.raises(RuntimeError, match="stopped after repeated"):
        await client.async_start()


@pytest.mark.asyncio
async def test_cancelled_coalesced_recovery_is_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    client._runtime_recovery_in_progress = True
    client._runtime_recovery_done.clear()
    waiting_for_recovery = asyncio.Event()
    wait_for_recovery = client._runtime_recovery_done.wait

    async def signal_recovery_wait_started() -> bool:
        waiting_for_recovery.set()
        return await wait_for_recovery()

    monkeypatch.setattr(
        client._runtime_recovery_done,
        "wait",
        signal_recovery_wait_started,
    )
    recovery = asyncio.create_task(
        client._recover_unexpected_task_failure(
            "maintenance",
            RuntimeError("another recovery is active"),
        )
    )
    await waiting_for_recovery.wait()
    recovery.cancel()

    with pytest.raises(asyncio.CancelledError):
        await recovery

    assert client.runtime_failure_reason is not None
    assert "cancelled while waiting" in client.runtime_failure_reason
    assert client._runtime_terminal_event.is_set()
    assert client._stop_event.is_set()


@pytest.mark.asyncio
async def test_shutdown_cancellation_while_waiting_for_recovery_is_not_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    client._runtime_recovery_in_progress = True
    client._runtime_recovery_done.clear()
    waiting_for_recovery = asyncio.Event()
    wait_for_recovery = client._runtime_recovery_done.wait

    async def signal_recovery_wait_started() -> bool:
        waiting_for_recovery.set()
        return await wait_for_recovery()

    monkeypatch.setattr(
        client._runtime_recovery_done,
        "wait",
        signal_recovery_wait_started,
    )
    recovery = asyncio.create_task(
        client._recover_unexpected_task_failure(
            "maintenance",
            RuntimeError("another recovery is active"),
        )
    )
    await waiting_for_recovery.wait()
    client._stop_event.set()
    recovery.cancel()

    with pytest.raises(asyncio.CancelledError):
        await recovery

    assert client.runtime_failure_reason is None
    assert not client._runtime_terminal_event.is_set()


@pytest.mark.parametrize(
    ("failure_count", "expected_delay"),
    [(1, 1.0), (2, 2.0), (4, 8.0), (8, 8.0), (0, 1.0)],
)
def test_unexpected_task_recovery_backoff_is_bounded(
    failure_count: int,
    expected_delay: float,
) -> None:
    assert (
        AllpowersBLEClient._unexpected_task_recovery_delay(failure_count)
        == expected_delay
    )


@pytest.mark.asyncio
async def test_failed_runtime_disconnect_is_terminal_and_blocks_reconnect(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    client = make_client(
        ConnectionOptions(
            status_interval=20,
            stale_timeout=60,
            watchdog_timeout=300,
        )
    )
    fake = AutoStatusClient(
        status_frame,
        fail_maintenance_requests=1,
        disconnect_failures=2,
    )
    connect_calls = 0

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        nonlocal connect_calls
        del args, kwargs
        connect_calls += 1
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_unexpected_task_recovery_delay", lambda count: 0.0)

    try:
        await client.async_start()
        await asyncio.wait_for(fake.notify_started.wait(), timeout=1)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)
        client._last_status_request_monotonic = None
        client._wake_maintenance_loop()
        await asyncio.wait_for(fake.maintenance_failed.wait(), timeout=1)
        await asyncio.wait_for(client._runtime_terminal_event.wait(), timeout=1)
        assert client.runtime_failure_reason is not None
        assert "cleanup failed" in client.runtime_failure_reason
        assert client._client is fake
        assert fake.is_connected
        assert not client.snapshot().connected
        assert connect_calls == 1
    finally:
        fake.is_connected = False
        await client.async_stop()


@pytest.mark.asyncio
async def test_stop_without_running_tasks_is_safe() -> None:
    client = make_client()

    await client.async_stop()

    assert client._connection_task is None
    assert client._maintenance_task is None
    assert client._refresh_task is None


@pytest.mark.asyncio
async def test_start_rejects_runtime_with_an_unexpectedly_stopped_task() -> None:
    client = make_client()

    async def completed() -> None:
        return

    task = asyncio.create_task(completed())
    await task
    client._connection_task = task

    with pytest.raises(RuntimeError, match="task has stopped"):
        await client.async_start()

    client._connection_task = None


@pytest.mark.asyncio
async def test_wait_ready_apply_options_reconnect_and_wrappers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    client._ready_event.set()
    await client.async_wait_ready(0.1)
    failed = make_client()
    failed._set_terminal_runtime_failure("injected terminal failure")
    with pytest.raises(RuntimeTaskFailureError, match="stopped before initial"):
        await failed.async_wait_ready(0.1)
    timed_out = make_client()
    with pytest.raises(TimeoutError):
        await timed_out.async_wait_ready(0.001)

    enabled = ConnectionOptions(settings_keepalive=True)
    await client.async_apply_options(enabled)
    assert client._initial_settings_keepalive_pending
    disabled = ConnectionOptions(settings_keepalive=False)
    await client.async_apply_options(disabled)
    assert not client._initial_settings_keepalive_pending

    unchanged = make_client(ConnectionOptions(settings_keepalive=True))
    unchanged._initial_settings_keepalive_pending = False
    await unchanged.async_apply_options(ConnectionOptions(settings_keepalive=True))
    assert not unchanged._initial_settings_keepalive_pending

    disconnected = 0

    async def disconnect() -> None:
        nonlocal disconnected
        disconnected += 1

    monkeypatch.setattr(client, "_disconnect_client", disconnect)
    await client.async_reconnect("manual")
    assert client._disconnect_event.is_set()
    assert client.snapshot().last_error == "manual"
    assert disconnected == 1

    fake = connect_fake(client)
    client._status = status()
    client._status_monotonic = monotonic()
    client._settings = settings()
    client._settings_monotonic = monotonic()
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    await client.async_set_light(False)
    await client.async_set_eco_timeout(6)
    assert len(fake.writes) == 2


@pytest.mark.asyncio
async def test_expired_pending_transactions_require_fresh_updates(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    client = make_client()
    fake = connect_fake(client)
    now = monotonic()
    client._status = status(dc_enabled=False, ac_enabled=False, light_enabled=False)
    client._status_monotonic = now
    client._status_version = 1
    client._pending_output_transaction = client_module.PendingOutputTransaction(
        session_generation=1,
        source_version=1,
        target_dc=True,
        target_ac=True,
        target_light=True,
        sent_monotonic=now - 10,
        confirm_deadline_monotonic=now - 1,
    )
    client._settings = settings(raw_flags=0xA0)
    client._settings_monotonic = now
    client._settings_version = 1
    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=1,
        source_version=1,
        target=settings(raw_flags=0xFF),
        sent_monotonic=now - 10,
        confirm_deadline_monotonic=now - 1,
    )
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)

    with pytest.raises(StateUnavailableError, match="timed out"):
        await client.async_set_ac(True)
    with pytest.raises(StateUnavailableError, match="timed out"):
        await client.async_set_eco(True)

    client._notification_handler(FakeCharacteristic(), bytearray(status_frame))
    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))

    await client.async_set_ac(False)
    await client.async_set_eco(False)

    assert len(fake.writes) == 2


@pytest.mark.asyncio
async def test_connection_loop_success_reconnect_and_error_boundaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    attempts = 0
    disconnects = 0

    async def connect() -> None:
        nonlocal attempts
        attempts += 1
        client._disconnect_event.set()
        if attempts == 2:
            client._stop_event.set()

    async def disconnect() -> None:
        nonlocal disconnects
        disconnects += 1

    async def no_wait(*, after_generation: int, timeout: float) -> bool:
        del after_generation, timeout
        return False

    monkeypatch.setattr(client, "_connect_once", connect)
    monkeypatch.setattr(client, "_disconnect_client", disconnect)
    monkeypatch.setattr(client, "_wait_for_retry_trigger", no_wait)
    await client._connection_loop()
    assert attempts == 2
    assert disconnects == 2
    assert client.snapshot().statistics.reconnects == 1

    another = make_client()

    async def fail_expected() -> None:
        another._stop_event.set()
        raise DeviceNotFoundError("missing")

    monkeypatch.setattr(another, "_connect_once", fail_expected)
    monkeypatch.setattr(another, "_disconnect_client", disconnect)
    await another._connection_loop()
    assert "DeviceNotFoundError" in (another.snapshot().last_error or "")

    unexpected = make_client()

    async def fail_unexpected() -> None:
        unexpected._stop_event.set()
        raise RuntimeError("boom")

    monkeypatch.setattr(unexpected, "_connect_once", fail_unexpected)
    monkeypatch.setattr(unexpected, "_disconnect_client", disconnect)
    with pytest.raises(RuntimeError, match="boom"):
        await unexpected._connection_loop()


@pytest.mark.asyncio
@pytest.mark.parametrize("advertisement_triggered", [False, True])
async def test_failed_connection_retry_trigger_controls_backoff(
    monkeypatch: pytest.MonkeyPatch,
    advertisement_triggered: bool,
) -> None:
    client = make_client(ConnectionOptions(reconnect_max_delay=10))
    attempts = 0
    waits: list[tuple[int, float]] = []

    async def fail() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            client._stop_event.set()
        raise DeviceNotFoundError("missing")

    async def disconnect() -> None:
        return None

    async def wait(*, after_generation: int, timeout: float) -> bool:
        waits.append((after_generation, timeout))
        return advertisement_triggered

    monkeypatch.setattr(client, "_connect_once", fail)
    monkeypatch.setattr(client, "_disconnect_client", disconnect)
    monkeypatch.setattr(client, "_wait_for_retry_trigger", wait)
    monkeypatch.setattr(client, "_retry_delay_with_jitter", lambda delay: delay)

    await client._connection_loop()

    assert attempts == 2
    assert waits == [(0, 1.0)]


def test_retry_delay_with_jitter_is_bounded_and_seeded_per_client() -> None:
    options = ConnectionOptions(reconnect_max_delay=60)
    first = make_client(options)
    second = make_client(options)
    other = make_client(options, name="ALLPOWERS S700")
    other.address = "11:22:33:44:55:66"
    other._reconnect_jitter = client_module.Random(other.address).uniform

    base_delay = 40.0
    first_values = [first._retry_delay_with_jitter(base_delay) for _ in range(5)]
    second_values = [second._retry_delay_with_jitter(base_delay) for _ in range(5)]
    other_values = [other._retry_delay_with_jitter(base_delay) for _ in range(5)]

    assert first_values == second_values
    assert first_values != other_values
    assert all(0.0 <= value <= options.reconnect_max_delay for value in first_values)
    capped = first._retry_delay_with_jitter(120.0)
    assert 0.0 <= capped <= options.reconnect_max_delay


@pytest.mark.asyncio
async def test_connection_loop_propagates_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    entered = asyncio.Event()

    async def block() -> None:
        entered.set()
        await asyncio.Event().wait()

    async def disconnect() -> None:
        return None

    monkeypatch.setattr(client, "_connect_once", block)
    monkeypatch.setattr(client, "_disconnect_client", disconnect)
    task = asyncio.create_task(client._connection_loop())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_connection_loop_exits_immediately_when_stop_already_set() -> None:
    client = make_client()
    client._stop_event.set()

    await client._connection_loop()

    assert client.snapshot().statistics.connection_attempts == 0


@pytest.mark.asyncio
async def test_connect_once_success_missing_route_and_unsupported_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = FakeClient()
    fake.services = Services()
    captured: dict[str, Any] = {}

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        captured.update(kwargs)
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    await client._connect_once()
    assert client.snapshot().connected
    assert fake.notification_callback is not None
    assert fake.writes[-1] == client_module.encode_status_request()
    callback = captured["ble_device_callback"]
    assert callable(callback)
    assert isinstance(callback(), FakeDevice)
    assert captured["max_attempts"] == client_module.CONNECTION_ATTEMPTS == 1
    assert client.snapshot().statistics.successful_connections == 1

    missing = make_client()
    monkeypatch.setattr(missing, "_fresh_ble_device", lambda: None)
    with pytest.raises(DeviceNotFoundError):
        await missing._connect_once()

    unsupported = make_client(name="AP S700")
    monkeypatch.setattr(unsupported, "_fresh_ble_device", lambda: FakeDevice())
    with pytest.raises(UnsupportedDeviceError):
        await unsupported._connect_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("notify_properties", "write_properties", "response"),
    [
        (("notify",), ("write",), True),
        (("indicate",), ("write-without-response",), False),
        (("notify", "indicate"), ("write", "write-without-response"), True),
    ],
)
async def test_connection_initial_status_uses_discovered_write_mode(
    monkeypatch: pytest.MonkeyPatch,
    notify_properties: tuple[str, ...],
    write_properties: tuple[str, ...],
    response: bool,
) -> None:
    client = make_client()
    fake = FakeClient()
    fake.services = Services(
        notify_properties=notify_properties,
        write_properties=write_properties,
    )

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    await client._connect_once()

    assert fake.notification_callback is not None
    assert fake.writes == [client_module.encode_status_request()]
    assert fake.write_responses == [response]
    await client._disconnect_client()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "properties"),
    [
        ("notify", ()),
        ("notify", ("read",)),
        ("write", ()),
        ("write", ("read",)),
    ],
)
async def test_connection_rejects_invalid_gatt_properties_before_io(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    properties: tuple[str, ...],
) -> None:
    client = make_client()
    fake = FakeClient()
    fake.services = Services()
    getattr(fake.services, kind).properties = list(properties)

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    try:
        with pytest.raises(
            UnsupportedDeviceError, match=f"fff{1 if kind == 'notify' else 2}"
        ):
            await client._connect_once()
    finally:
        assert fake.notification_callback is None, (
            "invalid GATT properties reached notification setup"
        )
        assert fake.writes == [], "invalid GATT properties reached GATT write"

    assert fake.notification_callback is None
    assert fake.writes == []
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
async def test_reconnect_reselects_gatt_write_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    first = FakeClient()
    first.services = Services(write_properties=("write-without-response",))
    second = FakeClient()
    second.services = Services(write_properties=("write",))
    clients = iter((first, second))

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return next(clients)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    for fake, response in ((first, False), (second, True)):
        await client._connect_once()
        assert fake.write_responses == [response]
        await client._disconnect_client()

    assert first.disconnect_calls == second.disconnect_calls == 1


@pytest.mark.asyncio
async def test_notifications_during_start_notify_persist_identity_once_and_restore(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder,
) -> None:
    name_frame = notification_builder(0x35, b"AP R600 V2.0")
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))

    class EarlyNotifyClient(FakeClient):
        async def start_notify(
            self,
            characteristic: object,
            callback: Any,
        ) -> None:
            await super().start_notify(characteristic, callback)
            callback(characteristic, bytearray(name_frame))
            callback(characteristic, bytearray(settings_frame))

    client = make_client(name="ALLPOWERS power station")
    client._device_identity = ""
    persisted: list[str] = []
    client._model_identity_callback = persisted.append
    fake = EarlyNotifyClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> EarlyNotifyClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    await client._connect_once()

    assert persisted == ["R600"]
    assert client.snapshot().model_identity == "R600"

    restarted = AllpowersBLEClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS power station",
        device_identity=persisted[0],
        options=ConnectionOptions(),
    )
    restarted._settings = settings()
    restarted._connected = True
    restarted.update_advertisement(SimpleNamespace(name="aa:bb:cc:dd:ee:ff", rssi=-54))

    assert restarted.snapshot().model_identity == "R600"
    assert not restarted._runtime_model_support().capabilities.write_output_controls


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["AP S500", "AP S700"])
async def test_conflicted_rejected_identity_reconnects_read_only(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    client = make_client(name=name)
    client._identity_conflicted = True
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    await client._connect_once()

    assert client.snapshot().connected
    assert client._runtime_model_support().classification == "identity_conflict"
    assert not client._runtime_model_support().capabilities.write_output_controls


@pytest.mark.asyncio
async def test_generic_identity_with_persisted_conflict_can_reconnect_read_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(name="ALLPOWERS power station")
    client._device_identity = ""
    client._identity_conflicted = True
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    await client._connect_once()

    assert client.snapshot().connected
    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    assert not client._runtime_model_support().capabilities.write_output_controls


@pytest.mark.asyncio
@pytest.mark.parametrize("rejected_identity", ["AP S500", "AP S700"])
async def test_rejected_persisted_identity_recovers_after_current_session_settings(
    rejected_identity: str,
    monkeypatch: pytest.MonkeyPatch,
    notification_builder,
) -> None:
    persisted = {"identity": rejected_identity, "conflict": True}
    client = AllpowersBLEClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS power station",
        device_identity=persisted["identity"],
        identity_conflicted=persisted["conflict"],
        model_identity_callback=lambda identity: persisted.update(identity=identity),
        identity_conflict_callback=lambda conflicted: persisted.update(
            conflict=conflicted
        ),
        options=ConnectionOptions(),
    )
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    await client._connect_once()

    assert client.snapshot().model_identity == ""
    assert client.snapshot().identity_conflicted
    assert not client._runtime_model_support().capabilities.write_output_controls
    assert not client._runtime_model_support().capabilities.write_settings_controls
    assert fake.writes == [client_module.encode_status_request()]

    client.update_advertisement(SimpleNamespace(name="AP R600 V2.0", rssi=-55))
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    assert fake.notification_callback is not None
    fake.notification_callback(FakeCharacteristic(), bytearray(settings_frame))

    assert persisted == {"identity": "R600", "conflict": False}
    assert client._runtime_model_support().capabilities.write_output_controls
    assert client._runtime_model_support().capabilities.write_settings_controls

    restarted = AllpowersBLEClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS power station",
        device_identity=persisted["identity"],
        identity_conflicted=persisted["conflict"],
        options=ConnectionOptions(),
    )
    restarted._connected = True
    restarted._settings = settings()
    restarted.update_advertisement(SimpleNamespace(name="aa:bb:cc:dd:ee:ff", rssi=-54))

    assert restarted.snapshot().model_identity == "R600"
    assert not restarted._runtime_model_support().capabilities.write_output_controls

    restarted._notification_handler(FakeCharacteristic(), bytearray(settings_frame))
    assert restarted._runtime_model_support().capabilities.write_output_controls


@pytest.mark.asyncio
async def test_reconnect_requires_current_session_settings_for_write_capability(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder,
) -> None:
    client = make_client()
    client._settings_monotonic = monotonic()
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    await client._connect_once()

    assert client._settings is not None
    assert client._settings_monotonic is None
    assert fake.notification_callback is not None

    status_frame = notification_builder(0x01, bytes((0x10, 50, 0, 100, 0, 25, 0, 90)))
    fake.notification_callback(FakeCharacteristic(), bytearray(status_frame))
    output_write_capability = (
        client._runtime_model_support().capabilities.write_output_controls
    )
    try:
        with pytest.raises(StateUnavailableError):
            await client.async_set_ac(True)
    finally:
        assert fake.writes == [client_module.encode_status_request()], (
            "stale prior-session settings authorized an output GATT write"
        )
    assert not output_write_capability
    assert fake.writes == [client_module.encode_status_request()]

    settings_notification = notification_builder(
        0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11))
    )
    fake.notification_callback(FakeCharacteristic(), bytearray(settings_notification))
    assert client._runtime_model_support().capabilities.write_output_controls


@pytest.mark.asyncio
async def test_connect_once_disconnects_when_gatt_validation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = FakeClient()
    fake.services = Services(service=False)

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    with pytest.raises(UnsupportedDeviceError):
        await client._connect_once()
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
async def test_disconnect_failure_retains_transport_ownership() -> None:
    class ErrorDisconnectClient(FakeClient):
        async def disconnect(self) -> None:
            raise FakeBleakError("disconnect failed")

    client = make_client()
    fake = ErrorDisconnectClient()
    client._client = fake
    client._write_characteristic = FakeCharacteristic()
    client._connected = True
    client._active_session_generation = 1
    client._ready_event.set()
    client._pending_output_transaction = client_module.PendingOutputTransaction(
        session_generation=1,
        source_version=1,
        target_dc=True,
        target_ac=True,
        target_light=True,
        sent_monotonic=monotonic(),
        confirm_deadline_monotonic=monotonic() + 10,
    )
    client._pending_settings_transaction = client_module.PendingSettingsTransaction(
        session_generation=1,
        source_version=1,
        target=settings(),
        sent_monotonic=monotonic(),
        confirm_deadline_monotonic=monotonic() + 10,
    )
    refresh = asyncio.create_task(asyncio.sleep(100))
    client._refresh_task = refresh

    with pytest.raises(FakeBleakError, match="disconnect failed"):
        await client._disconnect_client()

    assert refresh.cancelled() or refresh.cancelling()
    assert client._client is fake
    assert fake.is_connected
    assert not client.snapshot().connected
    assert not client._ready_event.is_set()
    assert client._pending_output_transaction is None
    assert client._pending_settings_transaction is None
    fake.is_connected = False
    await client._disconnect_client()
    assert client._client is None


@pytest.mark.asyncio
async def test_disconnect_that_returns_while_connected_retains_ownership(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = connect_fake(client)

    async def remain_connected() -> None:
        fake.disconnect_calls += 1

    monkeypatch.setattr(fake, "disconnect", remain_connected)

    with pytest.raises(RuntimeError, match="remained connected"):
        await client._disconnect_client()

    assert fake.disconnect_calls == 1
    assert fake.is_connected
    assert client._client is fake
    assert not client.snapshot().connected


@pytest.mark.asyncio
async def test_disconnect_does_not_clear_replacement_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = connect_fake(client)
    replacement = FakeClient()
    replacement.is_connected = False

    async def replace_owner_during_disconnect() -> None:
        fake.disconnect_calls += 1
        fake.is_connected = False
        client._client = replacement

    monkeypatch.setattr(fake, "disconnect", replace_owner_during_disconnect)

    await client._disconnect_client()

    assert fake.disconnect_calls == 1
    assert client._client is replacement


@pytest.mark.asyncio
async def test_failed_runtime_status_request_clears_its_recovery_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    client._active_session_generation = 1

    async def fail_request(**kwargs: Any) -> None:
        del kwargs
        raise RuntimeError("injected status request failure")

    monkeypatch.setattr(client, "async_request_status", fail_request)

    with pytest.raises(RuntimeError, match="injected status request failure"):
        await client._request_maintenance_status(expected_session_generation=1)

    assert client._runtime_status_poll_id is None
    assert client._runtime_status_poll_response_id is None


@pytest.mark.asyncio
async def test_stale_status_request_failure_preserves_newer_recovery_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    request_started = asyncio.Event()
    fail_request = asyncio.Event()

    async def blocked_request(**kwargs: Any) -> None:
        del kwargs
        request_started.set()
        await fail_request.wait()
        raise RuntimeError("stale request failed")

    monkeypatch.setattr(client, "async_request_status", blocked_request)
    request = asyncio.create_task(
        client._request_maintenance_status(expected_session_generation=1)
    )
    await request_started.wait()
    client._arm_runtime_status_poll(2, 2)
    fail_request.set()

    with pytest.raises(RuntimeError, match="stale request failed"):
        await request

    assert client._runtime_status_poll_id == 2
    assert client._runtime_status_poll_generation == 2


@pytest.mark.asyncio
async def test_status_notification_during_failed_write_cannot_recover_runtime(
    status_frame: bytes,
) -> None:
    client = make_client()

    class NotifyThenFailClient(FakeClient):
        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            await super().write_gatt_char(
                characteristic,
                data,
                response=response,
            )
            assert self.notification_callback is not None
            self.notification_callback(
                FakeCharacteristic(),
                bytearray(status_frame),
            )
            raise RuntimeError("write failed after status notification")

    fake = NotifyThenFailClient()
    client._client = fake
    client._write_characteristic = FakeCharacteristic()
    client._connected = True
    client._active_session_generation = 1
    client._disconnect_event.clear()
    client._settings = settings()
    client._connected_monotonic = monotonic()
    fake.notification_callback = client._make_notification_handler(1, fake)
    client._status = status()
    client._status_monotonic = monotonic()
    client._ready_event.set()
    client._connection_task = asyncio.current_task()
    client._maintenance_task = asyncio.current_task()
    client._runtime_failure_count = 1
    client._runtime_status_poll_counter = 1
    client._arm_runtime_status_poll(1, 1)
    client._runtime_status_poll_write_completed_id = 1
    client._runtime_status_poll_response_id = 1
    client._runtime_status_poll_cycle_completed_id = 1

    with pytest.raises(RuntimeError, match="write failed after"):
        await client._request_maintenance_status(expected_session_generation=1)

    assert client._runtime_failure_count == 1
    assert client.functional_recovery_count == 0
    assert not client._functional_health_event.is_set()
    assert client._runtime_status_poll_id is None


@pytest.mark.asyncio
async def test_delayed_status_response_completes_successful_maintenance_poll(
    status_frame: bytes,
) -> None:
    client = make_client()
    fake = connect_fake(client)
    fake.notification_callback = client._make_notification_handler(1, fake)
    client._status = status()
    client._status_monotonic = monotonic()
    client._ready_event.set()
    client._connection_task = asyncio.current_task()
    client._maintenance_task = asyncio.current_task()
    client._runtime_failure_count = 1

    poll_id = await client._request_maintenance_status(expected_session_generation=1)
    assert client._runtime_status_poll_write_completed_id == poll_id
    assert client.functional_recovery_count == 0

    client._runtime_status_poll_cycle_completed_id = poll_id
    client._notification_handler(
        FakeCharacteristic(),
        bytearray(status_frame),
    )

    assert client.functional_recovery_count == 1
    assert client._runtime_failure_count == 0
    assert client._functional_health_event.is_set()


@pytest.mark.asyncio
async def test_replaced_status_poll_is_not_marked_as_write_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = connect_fake(client)
    original_write = fake.write_gatt_char

    async def replace_poll_during_write(
        characteristic: object,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        await original_write(characteristic, data, response=response)
        client._runtime_status_poll_id = -1

    monkeypatch.setattr(fake, "write_gatt_char", replace_poll_during_write)
    poll_id = await client._request_maintenance_status(expected_session_generation=1)

    assert client._runtime_status_poll_id == -1
    assert client._runtime_status_poll_write_completed_id is None
    assert poll_id != client._runtime_status_poll_id


@pytest.mark.asyncio
async def test_failed_maintenance_status_write_clears_poll_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    fake = connect_fake(client)

    async def fail_write(
        characteristic: object,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        raise RuntimeError("status write failed")

    monkeypatch.setattr(fake, "write_gatt_char", fail_write)

    with pytest.raises(RuntimeError, match="status write failed"):
        await client._request_maintenance_status(expected_session_generation=1)

    assert client._runtime_status_poll_id is None
    assert client._runtime_status_poll_write_completed_id is None


@pytest.mark.asyncio
async def test_maintenance_status_poll_requires_active_session() -> None:
    client = make_client()

    with pytest.raises(NotConnectedError, match="No active BLE session"):
        await client._request_maintenance_status()

    assert client._runtime_status_poll_counter == 0


def test_update_callback_failure_is_logged_without_escaping(caplog) -> None:
    client = make_client()

    def fail_update() -> None:
        raise RuntimeError("injected update publication failure")

    client.set_update_callback(fail_update)
    client._emit_update()

    assert "update callback failed" in caplog.text
    assert "injected update publication failure" in caplog.text


@pytest.mark.asyncio
async def test_disconnected_callback_handles_loop_states() -> None:
    client = make_client()
    client._disconnected_callback(FakeClient())
    assert not client._disconnect_event.is_set()

    client._loop = asyncio.get_running_loop()
    client._disconnected_callback(FakeClient())
    await asyncio.sleep(0)
    assert client._disconnect_event.is_set()

    client._disconnect_event.clear()
    client._loop = SimpleNamespace(is_closed=lambda: True)  # type: ignore[assignment]
    client._disconnected_callback(FakeClient())
    assert not client._disconnect_event.is_set()


@pytest.mark.asyncio
async def test_disconnect_waits_for_in_flight_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BlockingWriteClient(FakeClient):
        def __init__(self) -> None:
            super().__init__()
            self.write_started = asyncio.Event()
            self.release_write = asyncio.Event()

        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            self.write_started.set()
            await self.release_write.wait()
            await super().write_gatt_char(characteristic, data, response=response)

    client = make_client()
    fake = BlockingWriteClient()
    client._client = fake
    client._write_characteristic = FakeCharacteristic()
    client._connected = True
    client._active_session_generation = 1
    client._status = status(dc_enabled=False, ac_enabled=False, light_enabled=False)
    client._status_monotonic = monotonic()
    client._settings = settings()
    client._settings_monotonic = monotonic()
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)

    write_task = asyncio.create_task(client.async_set_ac(True))
    await fake.write_started.wait()

    disconnect_task = asyncio.create_task(client._disconnect_client())
    await asyncio.sleep(0)
    assert not disconnect_task.done()

    fake.release_write.set()
    await write_task
    await disconnect_task

    assert fake.disconnect_calls == 1
    assert not client.snapshot().connected


@pytest.mark.asyncio
async def test_cancelled_transport_write_releases_operation_lock() -> None:
    class BlockingWriteClient(FakeClient):
        def __init__(self) -> None:
            super().__init__()
            self.write_started = asyncio.Event()
            self.release_write = asyncio.Event()

        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            self.write_started.set()
            await self.release_write.wait()
            await super().write_gatt_char(characteristic, data, response=response)

    client = make_client()
    fake = BlockingWriteClient()
    client._client = fake
    client._write_characteristic = FakeCharacteristic()
    client._connected = True
    client._active_session_generation = 1

    first = asyncio.create_task(client.async_request_status())
    await fake.write_started.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    fake.release_write.set()
    await client.async_request_status()

    assert len(fake.writes) == 1


@pytest.mark.asyncio
async def test_session_generation_rejects_stale_disconnect_and_notifications(
    status_frame: bytes,
) -> None:
    client = make_client()
    loop = asyncio.get_running_loop()
    client._loop = loop
    assert client.session_status_notification_count is None

    first = FakeClient()
    second = FakeClient()

    generation_one = client._activate_session_generation()
    assert client.session_status_notification_count == 0
    client._client = first
    stale_disconnect = client._make_disconnected_callback(generation_one)
    stale_notify = client._make_notification_handler(generation_one, first)

    generation_two = client._activate_session_generation()
    assert client.session_status_notification_count == 0
    client._client = second
    client._connected = True
    active_disconnect = client._make_disconnected_callback(generation_two)
    active_notify = client._make_notification_handler(generation_two, second)

    stale_notify(FakeCharacteristic(), bytearray(status_frame))
    assert client._status is None
    assert not client._ready_event.is_set()
    assert client.session_status_notification_count == 0

    active_notify(FakeCharacteristic(), bytearray(status_frame))
    assert client._status is not None
    assert client._ready_event.is_set()
    assert client.session_status_notification_count == 1
    active_notify(FakeCharacteristic(), bytearray(status_frame))
    assert client.session_status_notification_count == 2
    assert client.session_status_notification_count == 2
    active_notify(FakeCharacteristic(), bytearray(b"malformed"))
    assert client.session_status_notification_count == 2

    client._disconnect_event.clear()
    stale_disconnect(first)
    await asyncio.sleep(0)
    assert not client._disconnect_event.is_set()

    active_disconnect(second)
    await asyncio.sleep(0)
    assert client._disconnect_event.is_set()

    generation_three = client._activate_session_generation()
    assert generation_three != generation_two
    assert client.session_status_notification_count == 0
    active_notify(FakeCharacteristic(), bytearray(status_frame))
    assert client.session_status_notification_count == 0


@pytest.mark.asyncio
async def test_scheduled_status_refresh_runs_and_handles_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    connect_fake(client)
    monkeypatch.setattr(client_module, "COMMAND_REFRESH_DELAY", 0)
    calls = 0

    async def request() -> None:
        nonlocal calls
        calls += 1

    monkeypatch.setattr(client, "async_request_status", request)
    client._schedule_status_refresh()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert calls == 1
    assert client._refresh_task is None

    old = asyncio.create_task(asyncio.sleep(100))
    client._refresh_task = old
    client._schedule_status_refresh()
    assert old.cancelling()
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    async def disconnected() -> None:
        raise NotConnectedError("offline")

    monkeypatch.setattr(client, "async_request_status", disconnected)
    await client._delayed_status_refresh()


@pytest.mark.asyncio
async def test_maintenance_status_request_and_ble_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requester = make_client()
    requester._connected = True
    requester._connected_monotonic = monotonic()
    requester._last_packet_monotonic = monotonic()
    requester._active_session_generation = 1
    requester._stop_event = IterationStop()  # type: ignore[assignment]
    requests = 0

    async def request(**kwargs: Any) -> None:
        assert kwargs["_maintenance_poll_id"] > 0
        nonlocal requests
        requests += 1

    monkeypatch.setattr(requester, "async_request_status", request)
    await requester._maintenance_loop()
    assert requests == 1

    requester._stop_event = IterationStop()  # type: ignore[assignment]

    async def fail_request(**kwargs: Any) -> None:
        assert kwargs["_maintenance_poll_id"] > 0
        raise FakeBleakError("radio")

    monkeypatch.setattr(requester, "async_request_status", fail_request)
    await requester._maintenance_loop()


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

    async def send_keepalive() -> None:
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
        *, expected_session_generation: int | None = None
    ) -> None:
        assert expected_session_generation == 1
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
    assert client._settings_keepalive_retry_not_before_monotonic is None
    assert client._pending_settings_transaction is not None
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
    assert client._settings_keepalive_retry_not_before_monotonic is None
    assert client._pending_settings_transaction is not None
    original_frame = fake.writes[0]
    original_version = client._settings_version

    for _ in range(3):
        client._stop_event.clear()
        now += options.settings_keepalive_interval
        client._notification_handler(FakeCharacteristic(), bytearray(status_frame))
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

        old_handler = client._make_notification_handler(1, fake)
        fake = connect_fake(client)
        client._settings = None
        client._settings_monotonic = None
        client._last_settings_keepalive_monotonic = None
        client._connected_monotonic = now
        old_handler(FakeCharacteristic(), bytearray(settings_frame))
        assert client._settings is None
        client._stop_event.clear()
        now += options.status_interval
        client._notification_handler(FakeCharacteristic(), bytearray(status_frame))
        client._last_status_request_monotonic = now
        await client._maintenance_loop()
        assert fake.disconnect_calls == 0
        assert fake.writes == []
        assert waits[-1] > 0

    client._stop_event.clear()
    client._notification_handler(FakeCharacteristic(), bytearray(settings_frame))
    client._initial_settings_keepalive_pending = True
    client._last_status_request_monotonic = now
    await client._maintenance_loop()
    assert fake.writes == [client_module.encode_settings_control(client._settings)]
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
    assert client._pending_settings_transaction is None
    assert client._settings_blocked_until_version is None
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
    notification_builder,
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

    async def send_keepalive(*, expected_session_generation: int | None = None) -> None:
        nonlocal recovering
        try:
            if expected_session_generation is None:
                await original_keepalive()
            else:
                await original_keepalive(
                    expected_session_generation=expected_session_generation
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
    notification_builder,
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
        frame != client_module.encode_settings_control(client._settings)
        for frame in fake.writes
    )
    if unknown_revision:
        assert fake.writes == [client_module.encode_status_request()]
        assert fake.disconnect_calls == 0
        assert client._connected
    else:
        assert fake.writes == []
        assert fake.disconnect_calls == 1
        assert not client._connected


@pytest.mark.asyncio
async def test_keepalive_recovery_cooldown_starts_after_lock_released(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder,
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
        *, expected_session_generation: int | None = None
    ) -> None:
        attempt_started.set()
        await original_keepalive(
            expected_session_generation=expected_session_generation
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
async def test_keepalive_authorization_is_rechecked_after_session_evidence(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder,
    status_frame: bytes,
) -> None:
    options = ConnectionOptions(
        status_interval=20,
        watchdog_timeout=300,
        settings_keepalive=True,
        settings_keepalive_interval=60,
    )
    client = make_client(options)
    client._device_identity = None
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
        client_module.encode_settings_control(client._settings),
    ]
    assert client._pending_settings_transaction is not None
    assert fake.disconnect_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["AP R1500 LITE"])
async def test_unauthorized_profiles_keep_ordinary_status_polling(
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    notification_builder,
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
    client._client = new_fake
    client._active_session_generation = 2
    client._connected = True

    with pytest.raises(NotConnectedError):
        await client.async_request_status(expected_session_generation=1)
    with pytest.raises(NotConnectedError):
        await client.async_send_settings_keepalive(expected_session_generation=1)
    await client.async_reconnect(
        "Settings confirmation unavailable; renewing BLE session",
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
    client._device_identity = None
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

    async def send_keepalive(*, expected_session_generation: int | None = None) -> None:
        assert expected_session_generation == 1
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
        expected_session_generation=1,
    )

    assert categories == ["transport_watchdog"]
    assert fake.disconnect_calls == 1
    assert not client._connected


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["bleak", "timeout"])
async def test_automatic_keepalive_failed_write_does_not_confirm_settings(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = make_client(ConnectionOptions(settings_keepalive=True, status_interval=20))
    fake = connect_fake(client)
    now = 100.0
    client._connected_monotonic = now
    client._settings_monotonic = now
    client._status_monotonic = now
    client._last_packet_monotonic = now
    client._last_status_request_monotonic = now
    monkeypatch.setattr(client, "_loop_time", lambda: now)
    fake.raise_on_write = (
        FakeBleakError("keepalive failed")
        if failure == "bleak"
        else TimeoutError("keepalive timed out")
    )
    waits: list[float | None] = []

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)
    await client._maintenance_loop()
    assert fake.writes == []
    assert client._disconnect_event.is_set()
    assert client._pending_settings_transaction is None
    assert client._settings_blocked_until_version == client._settings_version + 1
    assert client._last_settings_keepalive_monotonic is None
    assert client._statistics.write_errors == 1
    assert waits == [pytest.approx(20.0)]


@pytest.mark.asyncio
async def test_maintenance_keepalive_is_not_starved_by_due_status_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=60,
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
    client._last_status_request_monotonic = 100.0
    client._settings = settings()
    client._settings_monotonic = 100.0
    client._last_settings_keepalive_monotonic = 100.0
    client._initial_settings_keepalive_pending = False
    now = 160.0
    calls: list[str] = []

    def loop_time() -> float:
        return now

    async def send_keepalive(*, expected_session_generation: int | None = None) -> None:
        assert expected_session_generation == 1
        calls.append("keepalive")
        client._last_settings_keepalive_monotonic = now

    async def request_status(
        *,
        expected_session_generation: int | None = None,
        _maintenance_poll_id: int | None = None,
    ) -> None:
        assert _maintenance_poll_id is not None
        if expected_session_generation is not None:
            assert expected_session_generation == 1
        calls.append("status")
        client._last_status_request_monotonic = now

    async def wait_for_wakeup(timeout: float | None) -> None:
        if len(calls) == 2:
            client._stop_event.set()

    client._loop_time = loop_time  # type: ignore[method-assign]
    monkeypatch.setattr(client, "async_send_settings_keepalive", send_keepalive)
    monkeypatch.setattr(client, "async_request_status", request_status)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)

    await client._maintenance_loop()

    assert calls == ["keepalive", "status"]


def test_next_maintenance_deadline_prefers_earliest_deadline() -> None:
    options = ConnectionOptions(
        status_interval=60,
        watchdog_timeout=120,
        settings_keepalive=False,
        stale_timeout=300,
    )
    client = make_client(options)
    client._connected = True
    now = 100.0
    client._connected_monotonic = 50.0
    client._last_packet_monotonic = 70.0
    client._last_status_request_monotonic = 80.0

    deadline = client._next_maintenance_deadline(now)

    assert deadline == pytest.approx(140.0)


def test_next_maintenance_deadline_handles_simultaneous_deadlines() -> None:
    options = ConnectionOptions(
        status_interval=30,
        watchdog_timeout=30,
        settings_keepalive=False,
    )
    client = make_client(options)
    client._connected = True
    now = 100.0
    client._connected_monotonic = 90.0
    client._last_packet_monotonic = 90.0
    client._last_status_request_monotonic = 90.0

    deadline = client._next_maintenance_deadline(now)

    assert deadline == pytest.approx(120.0)


def test_next_maintenance_deadline_keepalive_initial_uses_now() -> None:
    options = ConnectionOptions(settings_keepalive=True, status_interval=300)
    client = make_client(options)
    now = 100.0
    client._last_status_request_monotonic = 10_000.0
    client._initial_settings_keepalive_pending = True
    client._settings = settings()
    client._settings_monotonic = now

    deadline = client._next_maintenance_deadline(now)

    assert deadline == pytest.approx(now)


def test_next_maintenance_deadline_covers_false_branches() -> None:
    options = ConnectionOptions(
        settings_keepalive=True,
        status_interval=30,
        stale_timeout=10,
        settings_stale_timeout=10,
    )
    client = make_client(options)
    now = 100.0
    client._connected_monotonic = None
    client._status_monotonic = now - 20.0
    client._last_packet_monotonic = None
    client._last_status_request_monotonic = 50.0
    client._initial_settings_keepalive_pending = False
    client._settings = None
    client._settings_monotonic = now - 20.0
    client._last_settings_keepalive_monotonic = None

    deadline = client._next_maintenance_deadline(now)

    assert deadline == pytest.approx(80.0)


def test_next_maintenance_deadline_keepalive_without_reference() -> None:
    options = ConnectionOptions(settings_keepalive=True, status_interval=30)
    client = make_client(options)
    now = 100.0
    client._connected_monotonic = None
    client._last_status_request_monotonic = 50.0
    client._initial_settings_keepalive_pending = False
    client._settings = None
    client._settings_monotonic = None
    client._last_settings_keepalive_monotonic = None

    deadline = client._next_maintenance_deadline(now)

    assert deadline == pytest.approx(80.0)


@pytest.mark.asyncio
async def test_maintenance_loop_waits_until_computed_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(
        status_interval=45,
        watchdog_timeout=120,
        settings_keepalive=False,
    )
    client = make_client(options)
    client._connected = True
    client._connected_monotonic = 100.0
    client._last_packet_monotonic = 100.0
    client._last_status_request_monotonic = 100.0
    now = 110.0

    def loop_time() -> float:
        return now

    waits: list[float | None] = []

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    client._loop_time = loop_time  # type: ignore[method-assign]
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)

    await client._maintenance_loop()

    assert waits == [pytest.approx(35.0)]


@pytest.mark.asyncio
async def test_wait_for_maintenance_wakeup_clears_event() -> None:
    class NeverStop:
        def is_set(self) -> bool:
            return False

        async def wait(self) -> None:
            await asyncio.sleep(10)

    client = make_client()
    client._stop_event = NeverStop()  # type: ignore[assignment]
    client._maintenance_wakeup.set()

    await client._wait_for_maintenance_wakeup(timeout=0.1)

    assert not client._maintenance_wakeup.is_set()


@pytest.mark.asyncio
async def test_wait_for_maintenance_wakeup_propagates_non_timeout_exception() -> None:
    class ErrorStop:
        def is_set(self) -> bool:
            return False

        async def wait(self) -> None:
            raise RuntimeError("boom")

    client = make_client()
    client._stop_event = ErrorStop()  # type: ignore[assignment]

    with pytest.raises(RuntimeError, match="boom"):
        await client._wait_for_maintenance_wakeup(timeout=0.1)


@pytest.mark.asyncio
async def test_apply_options_wakes_maintenance_scheduler() -> None:
    client = make_client()
    client._loop = asyncio.get_running_loop()
    client._maintenance_wakeup.clear()

    await client.async_apply_options(ConnectionOptions(status_interval=15))
    await asyncio.sleep(0)

    assert client._maintenance_wakeup.is_set()


@pytest.mark.asyncio
async def test_maintenance_transport_watchdog_uses_any_packet_clock(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    transport_expired = "Transport watchdog expired"
    telemetry_expired = "Telemetry watchdog expired"
    cases = (
        ("no_packet", (), transport_expired, 0, 1, 0),
        ("total_silence", (("status", 110.0),), transport_expired, 1, 1, 0),
        ("non_status_only", (("settings", 160.0),), telemetry_expired, 1, 0, 1),
        (
            "stale_status_recent_packet",
            (("status", 110.0), ("settings", 160.0)),
            telemetry_expired,
            2,
            0,
            1,
        ),
        (
            "invalid_after_last_packet",
            (("status", 110.0), ("invalid", 160.0)),
            transport_expired,
            1,
            1,
            0,
        ),
        ("fresh_status", (("status", 160.0),), None, 1, 0, 0),
        ("exact_timeout", (), None, 0, 0, 0),
    )

    for (
        name,
        notifications,
        expected_reason,
        valid_packets,
        transport,
        telemetry,
    ) in cases:
        options = ConnectionOptions(watchdog_timeout=50)
        client = make_client(options)
        fake = FakeClient()
        clock = [100.0]
        await connect_client_with_fake_transport(client, fake, monkeypatch, clock)
        callback = fake.notification_callback
        assert callback is not None

        for kind, received_at in notifications:
            clock[0] = received_at
            frame = {
                "status": status_frame,
                "settings": settings_frame,
                "invalid": b"malformed notification",
            }[kind]
            callback(FakeCharacteristic(), bytearray(frame))

        assert client.snapshot().statistics.valid_packets == valid_packets, name
        clock[0] = 150.0 if name == "exact_timeout" else 161.0

        reasons: list[str] = []

        async def reconnect(reason: str, *, reasons: list[str] = reasons) -> None:
            reasons.append(reason)

        monkeypatch.setattr(client, "async_reconnect", reconnect)
        client._last_status_request_monotonic = clock[0] - options.status_interval
        client._stop_event = IterationStop()  # type: ignore[assignment]
        writes_before_maintenance = len(fake.writes)
        await client._maintenance_loop()

        assert reasons == ([] if expected_reason is None else [expected_reason]), name
        expected_writes = (
            []
            if expected_reason is not None
            else [client_module.encode_status_request()]
        )
        assert fake.writes[writes_before_maintenance:] == expected_writes, name
        statistics = client.snapshot().statistics
        assert statistics.watchdog_resets == transport + telemetry, name
        assert statistics.transport_watchdog_resets == transport, name
        assert statistics.telemetry_watchdog_resets == telemetry, name


@pytest.mark.asyncio
async def test_watchdog_reconnect_disconnects_and_invalidates_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(ConnectionOptions(watchdog_timeout=50))
    fake = FakeClient()
    clock = [100.0]
    await connect_client_with_fake_transport(client, fake, monkeypatch, clock)
    generation = client._active_session_generation
    assert generation is not None

    clock[0] = 151.0
    client._stop_event = IterationStop()  # type: ignore[assignment]
    await client._maintenance_loop()

    assert fake.disconnect_calls == 1
    assert not client._connected
    assert client._active_session_generation is None
    assert client.snapshot().statistics.watchdog_resets == 1

    client._stop_event = IterationStop()  # type: ignore[assignment]
    await client._maintenance_loop()

    assert client.snapshot().statistics.watchdog_resets == 1
    assert client.snapshot().statistics.transport_watchdog_resets == 1
    assert client.snapshot().statistics.telemetry_watchdog_resets == 0


@pytest.mark.asyncio
async def test_recovered_status_prevents_telemetry_watchdog_reconnect(
    monkeypatch: pytest.MonkeyPatch,
    notification_builder,
) -> None:
    options = ConnectionOptions(
        status_interval=10,
        stale_timeout=20,
        watchdog_timeout=30,
    )
    client = make_client(options)
    fake = FakeClient()
    fake.services = Services()
    now = [100.0]
    client._loop_time = lambda: now[0]

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    await client._connect_once()
    assert fake.notification_callback is not None
    assert client.snapshot().connected
    status_request = client_module.encode_status_request()
    assert fake.writes == [status_request]

    reasons: list[str] = []

    async def reconnect(reason: str) -> None:
        reasons.append(reason)

    monkeypatch.setattr(client, "async_reconnect", reconnect)

    async def maintenance_at(timestamp: float) -> None:
        now[0] = timestamp
        client._stop_event = IterationStop()  # type: ignore[assignment]
        await client._maintenance_loop()

    await maintenance_at(110.0)
    await maintenance_at(120.0)
    assert fake.writes == [status_request] * 3

    invalid_prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    first_status = bytes.fromhex("A5 65 B1 00 01 08 01 00 32 00 64 00 32 00 78 65")
    second_status = notification_builder(
        0x01,
        bytes((0x03, 62, 0, 155, 0, 44, 0, 90)),
    )
    split = len(second_status) // 2

    now[0] = 124.0
    fake.notification_callback(
        fake.services.notify,
        bytearray(invalid_prefix + first_status + second_status[:split]),
    )
    assert client._status is None
    assert client.snapshot().statistics.valid_packets == 0

    now[0] = 124.9
    fake.notification_callback(fake.services.notify, bytearray(second_status[split:]))
    assert client._status is not None
    assert client._status.battery_percent == 62
    assert client._status_version == 2
    assert client._status_monotonic == 124.9
    assert client.snapshot().statistics.valid_packets == 2
    assert client._session_status_notification_count == 2

    await maintenance_at(131.0)

    assert reasons == []
    snapshot = client.snapshot()
    assert snapshot.connected
    assert snapshot.status is not None
    assert snapshot.status.battery_percent == 62
    assert snapshot.status_monotonic == 124.9
    assert snapshot.statistics.watchdog_resets == 0
    assert snapshot.statistics.telemetry_watchdog_resets == 0
    assert fake.writes == [status_request] * 4
    assert all(frame == status_request for frame in fake.writes)


@pytest.mark.asyncio
async def test_maintenance_initial_and_periodic_settings_keepalive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ConnectionOptions(settings_keepalive=True)
    client = make_client(options)
    client._connected = True
    client._active_session_generation = 1
    client._connected_monotonic = monotonic()
    client._last_packet_monotonic = monotonic()
    client._last_status_request_monotonic = monotonic()
    client._settings = settings()
    client._settings_monotonic = monotonic()
    client._initial_settings_keepalive_pending = True
    client._stop_event = IterationStop()  # type: ignore[assignment]
    sends = 0

    async def send(*, expected_session_generation: int | None = None) -> None:
        nonlocal sends
        assert expected_session_generation == 1
        sends += 1
        client._initial_settings_keepalive_pending = False
        client._last_settings_keepalive_monotonic = monotonic()
        client._last_settings_keepalive_attempt_monotonic = None

    monkeypatch.setattr(client, "async_send_settings_keepalive", send)
    await client._maintenance_loop()
    assert sends == 1

    client._stop_event = IterationStop()  # type: ignore[assignment]
    client._initial_settings_keepalive_pending = False
    client._last_settings_keepalive_monotonic = (
        monotonic() - options.settings_keepalive_interval - 1
    )
    await client._maintenance_loop()
    assert sends == 2

    client._stop_event = IterationStop()  # type: ignore[assignment]
    client._last_settings_keepalive_monotonic = (
        monotonic() - options.settings_keepalive_interval - 1
    )

    async def fail_send(*, expected_session_generation: int | None = None) -> None:
        assert expected_session_generation == 1
        raise StateUnavailableError("stale")

    monkeypatch.setattr(client, "async_send_settings_keepalive", fail_send)
    await client._maintenance_loop()

    client._stop_event = IterationStop()  # type: ignore[assignment]
    client._last_settings_keepalive_monotonic = (
        monotonic() - options.settings_keepalive_interval - 1
    )
    client._last_settings_keepalive_attempt_monotonic = None

    async def fail_direct_send() -> None:
        raise NotConnectedError("offline")

    monkeypatch.setattr(client, "async_send_settings_keepalive", fail_direct_send)
    await client._maintenance_loop()


@pytest.mark.asyncio
async def test_maintenance_waits_without_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client()
    client._connected = True
    client._connected_monotonic = monotonic()
    client._last_packet_monotonic = monotonic()
    client._last_status_request_monotonic = monotonic()
    waits: list[float | None] = []

    async def wait_for_wakeup(timeout: float | None) -> None:
        waits.append(timeout)
        client._stop_event.set()

    monkeypatch.setattr(client, "_next_maintenance_deadline", lambda now: None)
    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", wait_for_wakeup)

    await client._maintenance_loop()

    assert waits == [None]


@pytest.mark.asyncio
async def test_sleep_fresh_device_and_freshness_notifications(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = make_client(ConnectionOptions(stale_timeout=20, settings_stale_timeout=10))
    await client._sleep_until_retry(0.001)
    client._stop_event.set()
    await client._sleep_until_retry(1)

    sentinel = FakeDevice()
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda hass, address, connectable: sentinel,
    )
    assert client._fresh_ble_device() is sentinel

    client._connected = True
    updates = Mock()
    client.set_update_callback(updates)
    transitions = (
        (100.0, 100.0, 100.0, 1),
        (111.0, 111.0, 100.0, 2),
        (112.0, 111.0, 112.0, 3),
        (132.0, 111.0, 132.0, 4),
    )
    for now, status_time, settings_time, expected_updates in transitions:
        client._status_monotonic = status_time
        client._settings_monotonic = settings_time
        for _ in range(2):
            client._emit_freshness_change(now)
            assert updates.call_count == expected_updates


@pytest.mark.asyncio
async def test_retry_wait_is_woken_by_a_fresh_advertisement() -> None:
    client = make_client()
    generation = client._advertisement_generation
    wait = asyncio.create_task(
        client._wait_for_retry_trigger(
            after_generation=generation,
            timeout=1,
        )
    )
    await asyncio.sleep(0)

    client.update_advertisement(SimpleNamespace(name=client.advertised_name, rssi=None))

    assert await wait is True


@pytest.mark.asyncio
async def test_retry_wait_handles_immediate_timeout_stop_and_clear_race() -> None:
    client = make_client()
    client._advertisement_generation = 2
    assert await client._wait_for_retry_trigger(
        after_generation=1,
        timeout=1,
    )

    assert not await client._wait_for_retry_trigger(
        after_generation=2,
        timeout=0,
    )
    assert not await client._wait_for_retry_trigger(
        after_generation=2,
        timeout=0.001,
    )

    stopped = make_client()
    stop_wait = asyncio.create_task(
        stopped._wait_for_retry_trigger(
            after_generation=0,
            timeout=1,
        )
    )
    await asyncio.sleep(0)
    stopped._stop_event.set()
    stopped._advertisement_event.set()
    assert await stop_wait is False

    raced = make_client()

    class AdvertisementOnClear:
        def clear(self) -> None:
            raced._advertisement_generation += 1

        async def wait(self) -> None:
            raise AssertionError("the generation check should avoid waiting")

        def set(self) -> None:
            return None

    raced._advertisement_event = AdvertisementOnClear()  # type: ignore[assignment]
    assert await raced._wait_for_retry_trigger(
        after_generation=0,
        timeout=1,
    )


class ProbeClient(FakeClient):
    """Fake client that can emit notifications in response to a status request."""

    def __init__(
        self,
        frames: list[bytes],
        *,
        disconnect_error: Exception | None = None,
    ) -> None:
        super().__init__()
        self.services = Services()
        self.frames = frames
        self.disconnect_error = disconnect_error

    async def write_gatt_char(
        self,
        characteristic: object,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        await super().write_gatt_char(characteristic, data, response=response)
        assert self.notification_callback is not None
        for frame in self.frames:
            self.notification_callback(FakeCharacteristic(), bytearray(frame))

    async def disconnect(self) -> None:
        if self.disconnect_error is not None:
            raise self.disconnect_error
        await super().disconnect()


class ProbeClientWithStopNotify(ProbeClient):
    """Probe client variant that records stop_notify cleanup calls."""

    def __init__(self, frames: list[bytes]) -> None:
        super().__init__(frames)
        self.stop_notify_calls = 0

    async def stop_notify(self, characteristic: object) -> None:
        del characteristic
        self.stop_notify_calls += 1


@pytest.mark.asyncio
async def test_probe_success_and_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
    notification_builder,
) -> None:
    fake = ProbeClient([settings_frame, status_frame])

    async def establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args
        callback = kwargs["ble_device_callback"]
        monkeypatch.setattr(
            client_module.bluetooth,
            "async_ble_device_from_address",
            lambda *args, **kwargs: None,
        )
        assert isinstance(callback(), FakeDevice)
        monkeypatch.setattr(
            client_module.bluetooth,
            "async_ble_device_from_address",
            lambda *args, **kwargs: FakeDevice(),
        )
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )

    result = await client_module.async_probe_device(
        FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        timeout=0.1,
    )
    assert result.status.battery_percent == 73
    assert result.settings is not None
    assert result.model_support.verified

    mixed = ProbeClient([notification_builder(0x35, b"ProbeName"), status_frame])

    async def establish_mixed(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return mixed

    monkeypatch.setattr(client_module, "establish_connection", establish_mixed)
    result = await client_module.async_probe_device(
        FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        timeout=0.1,
    )
    assert result.status.battery_percent == 73
    assert not result.model_support.verified
    assert result.model_support.classification == "experimental_read_only"
    assert fake.disconnect_calls == 1

    tolerant = ProbeClient([status_frame], disconnect_error=FakeBleakError("bye"))

    async def establish_tolerant(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return tolerant

    monkeypatch.setattr(client_module, "establish_connection", establish_tolerant)
    result = await client_module.async_probe_device(
        FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        timeout=0.1,
    )
    assert result.status.battery_percent == 73


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("notify_properties", "write_properties", "response"),
    [
        (("notify",), ("write",), True),
        (("indicate",), ("write-without-response",), False),
        (("notify", "indicate"), ("write", "write-without-response"), True),
    ],
)
async def test_probe_status_uses_discovered_write_mode(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    notify_properties: tuple[str, ...],
    write_properties: tuple[str, ...],
    response: bool,
) -> None:
    fake = ProbeClient([status_frame])
    fake.services = Services(
        notify_properties=notify_properties,
        write_properties=write_properties,
    )

    result = await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)

    assert result.status.battery_percent == 73
    assert fake.write_responses == [response]
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "properties"),
    [
        ("notify", ()),
        ("notify", ("read",)),
        ("write", ()),
        ("write", ("read",)),
    ],
)
async def test_probe_rejects_invalid_gatt_properties_before_io(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    properties: tuple[str, ...],
) -> None:
    fake = ProbeClientWithStopNotify([])
    fake.services = Services()
    getattr(fake.services, kind).properties = list(properties)

    with pytest.raises(
        ProbeGattValidationError, match=f"fff{1 if kind == 'notify' else 2}"
    ):
        await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)

    assert fake.notification_callback is None
    assert fake.writes == []
    assert fake.stop_notify_calls == 0
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
async def test_probe_rejects_model_route_gatt_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(UnsupportedDeviceError):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="AP S700",
            timeout=0.01,
        )

    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: None,
    )
    with pytest.raises(DeviceNotFoundError):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.01,
        )

    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    invalid_gatt = FakeClient()
    invalid_gatt.services = Services(service=False)

    async def establish_invalid(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return invalid_gatt

    monkeypatch.setattr(client_module, "establish_connection", establish_invalid)
    with pytest.raises(ProbeGattValidationError):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.01,
        )
    assert invalid_gatt.disconnect_calls == 1

    silent = ProbeClient([])

    async def establish_silent(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return silent

    monkeypatch.setattr(client_module, "establish_connection", establish_silent)
    with pytest.raises(TimeoutError):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.001,
        )
    assert silent.disconnect_calls == 1


@pytest.mark.asyncio
async def test_probe_reports_connection_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )

    async def establish_slow(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        await asyncio.sleep(0.02)
        return FakeClient()

    monkeypatch.setattr(client_module, "establish_connection", establish_slow)
    with pytest.raises(ProbeConnectionTimeoutError):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.001,
        )


@pytest.mark.asyncio
async def test_probe_reports_notification_setup_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class NotifyFailClient(ProbeClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            del characteristic, callback
            raise FakeBleakError("notify failed")

    failing = NotifyFailClient([])

    async def establish_notify_fail(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return failing

    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    monkeypatch.setattr(client_module, "establish_connection", establish_notify_fail)

    with pytest.raises(ProbeNotificationSetupError):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.05,
        )
    assert failing.disconnect_calls == 1


@pytest.mark.asyncio
async def test_probe_reports_notification_setup_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class NotifyTimeoutClient(ProbeClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            del characteristic, callback
            await asyncio.sleep(0.02)

    timing_out = NotifyTimeoutClient([])

    async def establish_notify_timeout(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return timing_out

    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    monkeypatch.setattr(client_module, "establish_connection", establish_notify_timeout)

    with pytest.raises(ProbeNotificationSetupError, match="timed out"):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.001,
        )
    assert timing_out.disconnect_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["timeout", "ble_error"])
async def test_probe_reports_status_request_failures(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    class WriteFailureProbeClient(ProbeClient):
        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            del characteristic, data, response
            if mode == "timeout":
                await asyncio.sleep(0.02)
                return
            raise FakeBleakError("write failed")

    failing = WriteFailureProbeClient([])

    async def establish_write_failure(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return failing

    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    monkeypatch.setattr(client_module, "establish_connection", establish_write_failure)

    if mode == "timeout":
        error_match = "status request timed out"
    else:
        error_match = "status request failed"

    with pytest.raises(ProbeNotificationSetupError, match=error_match):
        await client_module.async_probe_device(
            FakeHass(),  # type: ignore[arg-type]
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            timeout=0.001,
        )
    assert failing.disconnect_calls == 1


@pytest.mark.asyncio
async def test_probe_cleanup_stops_notifications_when_available(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    fake = ProbeClientWithStopNotify([status_frame])

    async def establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )

    result = await client_module.async_probe_device(
        FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        timeout=0.1,
    )

    assert result.status.battery_percent == 73
    assert fake.stop_notify_calls == 1
    assert fake.disconnect_calls == 1


async def _probe_for_cleanup_test(
    monkeypatch: pytest.MonkeyPatch,
    fake: ProbeClient,
    *,
    timeout: float,
) -> client_module.ProbeResult:
    """Run a real probe against a controlled temporary BLE client."""

    async def establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    return await client_module.async_probe_device(
        FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        timeout=timeout,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_failure", ["ble_error", "unexpected", "timeout"])
@pytest.mark.parametrize("probe_succeeds", [True, False])
async def test_probe_stop_notify_failure_still_disconnects(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    stop_failure: str,
    probe_succeeds: bool,
) -> None:
    """Stop-notify failures cannot skip disconnect or mask the probe outcome."""

    class FailingStopClient(ProbeClientWithStopNotify):
        async def stop_notify(self, characteristic: object) -> None:
            await super().stop_notify(characteristic)
            if stop_failure == "ble_error":
                raise FakeBleakError("stop notifications failed")
            if stop_failure == "unexpected":
                raise RuntimeError("unexpected stop failure")
            await asyncio.Event().wait()

    fake = FailingStopClient([status_frame] if probe_succeeds else [])
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)

    if probe_succeeds:
        result = await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)
        assert result.status.battery_percent == 73
    else:
        with pytest.raises(client_module.ProbeStatusTimeoutError):
            await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.01)

    assert fake.stop_notify_calls == 1
    assert fake.disconnect_calls == 1
    assert not fake.is_connected


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect_failure", ["ble_error", "unexpected", "timeout"])
@pytest.mark.parametrize("probe_succeeds", [True, False])
async def test_probe_disconnect_failure_does_not_mask_original_outcome(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    disconnect_failure: str,
    probe_succeeds: bool,
) -> None:
    """Disconnect failures are bounded and do not replace probe outcomes."""

    class FailingDisconnectClient(ProbeClientWithStopNotify):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            if disconnect_failure == "ble_error":
                raise FakeBleakError("disconnect failed")
            if disconnect_failure == "unexpected":
                raise RuntimeError("unexpected disconnect failure")
            await asyncio.Event().wait()

    fake = FailingDisconnectClient([status_frame] if probe_succeeds else [])
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)

    if probe_succeeds:
        result = await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)
        assert result.status.battery_percent == 73
    else:
        with pytest.raises(client_module.ProbeStatusTimeoutError):
            await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.01)

    assert fake.stop_notify_calls == 1
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
async def test_probe_cancellation_during_stop_notify_attempts_disconnect(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    """Task cancellation still enters disconnect cleanup and propagates."""

    entered_stop = asyncio.Event()

    class CancellingStopClient(ProbeClientWithStopNotify):
        async def stop_notify(self, characteristic: object) -> None:
            await super().stop_notify(characteristic)
            entered_stop.set()
            await asyncio.Event().wait()

    fake = CancellingStopClient([status_frame])
    probe = asyncio.create_task(_probe_for_cleanup_test(monkeypatch, fake, timeout=0.1))
    try:
        await asyncio.wait_for(entered_stop.wait(), timeout=1.0)
        probe.cancel()
        with pytest.raises(asyncio.CancelledError):
            await probe
    finally:
        if not probe.done():
            probe.cancel()
            await asyncio.gather(probe, return_exceptions=True)

    assert fake.stop_notify_calls == 1
    assert fake.disconnect_calls == 1
    assert not fake.is_connected


@pytest.mark.asyncio
async def test_probe_cleanup_omits_stop_when_notifications_never_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failed subscription still disconnects without stopping notifications."""

    class FailedStartClient(ProbeClientWithStopNotify):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            del characteristic, callback
            raise FakeBleakError("notification setup failed")

    fake = FailedStartClient([])
    with pytest.raises(ProbeNotificationSetupError):
        await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)

    assert fake.stop_notify_calls == 0
    assert fake.disconnect_calls == 1
    assert not fake.is_connected


@pytest.mark.asyncio
async def test_probe_cleanup_skips_disconnected_temporary_client(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    """Do not call teardown methods if the transport is already disconnected."""

    class AlreadyDisconnectedClient(ProbeClientWithStopNotify):
        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            await super().write_gatt_char(characteristic, data, response=response)
            self.is_connected = False

    fake = AlreadyDisconnectedClient([status_frame])
    result = await _probe_for_cleanup_test(monkeypatch, fake, timeout=0.1)

    assert result.status.battery_percent == 73
    assert fake.stop_notify_calls == 0
    assert fake.disconnect_calls == 0


@pytest.mark.asyncio
async def test_connect_cancellation_before_client_registration_disconnects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connected, unpublished client must be released on lock cancellation."""
    client = make_client()
    fake = FakeClient()
    fake.services = Services()
    established = asyncio.Event()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        established.set()
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    async with client._operation_lock:
        task = asyncio.create_task(client._connect_once())
        await established.wait()
        assert client._client is None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    assert client._client is None
    await client._disconnect_client()
    assert client._active_session_generation is None
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["notify", "write"])
async def test_connect_cancellation_during_setup_disconnects(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    """Cancellation during GATT startup releases the registered client."""
    client = make_client()
    entered = asyncio.Event()

    class BlockingClient(FakeClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            await super().start_notify(characteristic, callback)
            if phase == "notify":
                entered.set()
                await asyncio.Event().wait()

        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            if phase == "write":
                entered.set()
                await asyncio.Event().wait()
            await super().write_gatt_char(characteristic, data, response=response)

    fake = BlockingClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    task = asyncio.create_task(client._connect_once())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    await client._disconnect_client()
    assert client._client is None
    assert client._active_session_generation is None
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["exception", "timeout"])
async def test_connect_cancellation_cleanup_failure_preserves_cancellation(
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    """A failing disconnect must not replace the original cancellation."""
    client = make_client()
    established = asyncio.Event()

    class FailingDisconnectClient(FakeClient):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            if failure == "exception":
                raise RuntimeError("cleanup failure")
            await asyncio.Event().wait()

    fake = FailingDisconnectClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        established.set()
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    if failure == "timeout":
        monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.001)

    async with client._operation_lock:
        task = asyncio.create_task(client._connect_once())
        await established.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert fake.disconnect_calls == 1
    assert client._client is fake
    assert fake.is_connected


@pytest.mark.asyncio
async def test_second_cancellation_does_not_abandon_unregistered_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The local connection remains owned while disconnect is in progress."""
    client = make_client()
    established = asyncio.Event()
    disconnect_entered = asyncio.Event()
    allow_disconnect = asyncio.Event()

    class PausedDisconnectClient(FakeClient):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            disconnect_entered.set()
            await allow_disconnect.wait()
            self.is_connected = False

    fake = PausedDisconnectClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        established.set()
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    async with client._operation_lock:
        setup = asyncio.create_task(client._connect_once())
        await established.wait()
        setup.cancel()
        await disconnect_entered.wait()
        assert client._client is None
        setup.cancel()
        try:
            assert not setup.done()
        finally:
            allow_disconnect.set()
        with pytest.raises(asyncio.CancelledError):
            await setup

    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    assert client._active_session_generation is None
    await client._disconnect_client()
    assert fake.disconnect_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("request_queued_first", [True, False])
async def test_cancelled_registered_setup_serializes_status_writes_and_disconnect(
    monkeypatch: pytest.MonkeyPatch,
    request_queued_first: bool,
) -> None:
    """No status request may write while a registered client is tearing down."""
    client = make_client()
    initial_write_entered = asyncio.Event()
    disconnect_entered = asyncio.Event()
    allow_disconnect = asyncio.Event()
    request_entered = asyncio.Event()

    class PausedClient(FakeClient):
        def __init__(self) -> None:
            super().__init__()
            self.write_calls = 0

        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            self.write_calls += 1
            if self.write_calls == 1:
                initial_write_entered.set()
                await asyncio.Event().wait()
            await super().write_gatt_char(characteristic, data, response=response)

        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            disconnect_entered.set()
            await allow_disconnect.wait()
            self.is_connected = False

    fake = PausedClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    async def request_status() -> None:
        request_entered.set()
        await client.async_request_status()

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    setup = asyncio.create_task(client._connect_once())
    await initial_write_entered.wait()
    if request_queued_first:
        request = asyncio.create_task(request_status())
        await request_entered.wait()

    setup.cancel()
    await disconnect_entered.wait()
    if not request_queued_first:
        request = asyncio.create_task(request_status())
        await request_entered.wait()

    # This second cancellation must not interrupt the serialized teardown.
    setup.cancel()
    try:
        assert fake.write_calls == 1
        if not request_queued_first:
            # A request queued before cancellation may already have failed,
            # whereas one queued during teardown must wait for its lock.
            assert not request.done()
        assert client._active_session_generation is None
    finally:
        allow_disconnect.set()

    with pytest.raises(asyncio.CancelledError):
        await setup
    with pytest.raises(NotConnectedError):
        await request
    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    assert client._client is None
    assert not client.snapshot().connected


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["exception", "timeout"])
async def test_registered_cleanup_failure_preserves_startup_error(
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    """Cleanup errors must not mask the triggering registered-client failure."""
    client = make_client()

    class FailingClient(FakeClient):
        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            del characteristic, data, response
            raise ValueError("initial status failed")

        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            if failure == "exception":
                raise RuntimeError("disconnect failed")
            await asyncio.Event().wait()

    fake = FailingClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    if failure == "timeout":
        monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)

    with pytest.raises(ValueError, match="initial status failed"):
        await client._connect_once()

    assert fake.disconnect_calls == 1
    assert client._client is fake
    assert fake.is_connected
    assert client._active_session_generation is None
    assert not client.snapshot().connected


@pytest.mark.asyncio
async def test_connect_validation_skips_disconnected_unregistered_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed connection should not disconnect a slot already released."""
    client = make_client()
    fake = FakeClient()
    fake.is_connected = False
    fake.services = Services(service=False)

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    with pytest.raises(UnsupportedDeviceError):
        await client._connect_once()
    assert fake.disconnect_calls == 0
    assert client._active_session_generation is None


@pytest.mark.asyncio
async def test_stop_during_unregistered_connect_then_start_and_stop_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real connection-loop stop and restart do not retain BLE connections."""
    client = make_client()
    first_established = asyncio.Event()
    first_disconnected = asyncio.Event()
    restarted_write = asyncio.Event()
    attempts = 0

    class FirstClient(FakeClient):
        async def disconnect(self) -> None:
            await super().disconnect()
            first_disconnected.set()

    class RestartedClient(FakeClient):
        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            await super().write_gatt_char(characteristic, data, response=response)
            restarted_write.set()

    first = FirstClient()
    second = RestartedClient()
    for fake in (first, second):
        fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        nonlocal attempts
        del args, kwargs
        attempts += 1
        if attempts == 1:
            first_established.set()
            return first
        return second

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    async with client._operation_lock:
        await client.async_start()
        await first_established.wait()
        stopping = asyncio.create_task(client.async_stop())
        await first_disconnected.wait()
        assert client._client is None

    await stopping
    assert first.disconnect_calls == 1
    assert not first.is_connected
    assert client._active_session_generation is None
    assert client._connection_task is None

    await client.async_start()
    await restarted_write.wait()
    assert client.snapshot().connected
    await client.async_stop()

    assert attempts == 2
    assert second.disconnect_calls == 1
    assert not second.is_connected
    assert client._client is None
    assert client._active_session_generation is None
    assert client._connection_task is None


@pytest.mark.asyncio
async def test_concurrent_stops_wait_for_registered_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second stop cannot orphan a client during normal connected teardown."""
    client = make_client()
    connection_ready = asyncio.Event()
    disconnect_entered = asyncio.Event()
    allow_disconnect = asyncio.Event()
    second_stop_entered = asyncio.Event()

    class PausedClient(FakeClient):
        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            await super().write_gatt_char(characteristic, data, response=response)
            connection_ready.set()

        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            disconnect_entered.set()
            await allow_disconnect.wait()
            self.is_connected = False

    fake = PausedClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    async def stop_again() -> None:
        second_stop_entered.set()
        await client.async_stop()

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())

    await client.async_start()
    await connection_ready.wait()
    first_stop = asyncio.create_task(client.async_stop())
    await disconnect_entered.wait()
    second_stop = asyncio.create_task(stop_again())
    await second_stop_entered.wait()
    try:
        assert client._connection_task is not None
        assert client._connection_task.cancelling() >= 2
        assert fake.disconnect_calls == 1
    finally:
        allow_disconnect.set()

    await asyncio.gather(first_stop, second_stop)
    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    assert client._client is None
    assert client._active_session_generation is None
    assert not client.snapshot().connected
    assert client._connection_task is None


@pytest.mark.asyncio
@pytest.mark.parametrize("teardown", ["reconnect", "disconnect"])
async def test_cancelled_registered_setup_joins_competing_disconnect(
    monkeypatch: pytest.MonkeyPatch,
    teardown: str,
) -> None:
    """A published client must never be disconnected twice across ownership races."""
    client = make_client()
    first_write_entered = asyncio.Event()
    teardown_queued = asyncio.Event()
    disconnect_entered = asyncio.Event()
    cleanup_entered = asyncio.Event()
    finish_disconnect = asyncio.Event()

    class PausedClient(FakeClient):
        def __init__(self) -> None:
            super().__init__()
            self.disconnects_in_flight = 0
            self.max_disconnects_in_flight = 0

        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            del characteristic, data, response
            first_write_entered.set()
            await asyncio.Event().wait()

        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            self.disconnects_in_flight += 1
            self.max_disconnects_in_flight = max(
                self.max_disconnects_in_flight, self.disconnects_in_flight
            )
            disconnect_entered.set()
            try:
                await finish_disconnect.wait()
                self.is_connected = False
            finally:
                self.disconnects_in_flight -= 1

    fake = PausedClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    async def competing_teardown() -> None:
        teardown_queued.set()
        if teardown == "reconnect":
            await client.async_reconnect("competing reconnect")
        else:
            await client._disconnect_client()

    original_cleanup = client._cleanup_failed_connection

    async def observed_cleanup(*args: Any, **kwargs: Any) -> None:
        cleanup_entered.set()
        await original_cleanup(*args, **kwargs)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_cleanup_failed_connection", observed_cleanup)

    setup = asyncio.create_task(client._connect_once())
    await first_write_entered.wait()
    assert client._client is fake

    # Queue a different teardown while the setup task holds the operation lock.
    # Once setup is cancelled, that teardown acquires the lock first.
    other = asyncio.create_task(competing_teardown())
    await teardown_queued.wait()
    setup.cancel()

    try:
        await disconnect_entered.wait()
        assert client._client is fake
        assert fake.is_connected

        # This event signals that failed-setup cleanup has also been scheduled.
        # Its continuation attempts the contested ownership branch before we
        # inspect disconnect_calls, with the first disconnect held by an event.
        await cleanup_entered.wait()
        assert fake.disconnect_calls == 1
        assert fake.disconnects_in_flight == 1
        assert not setup.done()
        assert not other.done()
    finally:
        finish_disconnect.set()
        await asyncio.gather(setup, other, return_exceptions=True)

    with pytest.raises(asyncio.CancelledError):
        await setup
    await other
    assert fake.disconnect_calls == 1
    assert fake.max_disconnects_in_flight == 1
    assert fake.disconnects_in_flight == 0
    assert not fake.is_connected
    assert client._client is None
    assert client._active_session_generation is None
    assert not client.snapshot().connected
