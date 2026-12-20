"""Connection-loop, maintenance, probing, and lifecycle tests."""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Any
from unittest.mock import Mock

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import (
    NotConnectedError,
)
from custom_components.allpowers_ble.device_client.observer import ClientObserver
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import StateUnavailableError
from custom_components.allpowers_ble.route_attribution import ConnectedRoute

from tests.ha_stubs import (
    FakeBleakError,
    FakeCharacteristic,
    FakeDevice,
)


from tests._client_runtime.support import (
    AutoStatusClient,
    _disconnect_fake_transport,
    _fake_transport_is_connected,
    _grant_is_present,
    _pending_output_transaction_is_clear,
    _runtime_owned_tasks_are_clear,
    _status_poll_retry_deadline_is_clear,
    connect_fake,
    make_client,
)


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
    assert _runtime_owned_tasks_are_clear(client)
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
async def test_delayed_transport_disconnect_recovers_to_new_functional_session(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    options = ConnectionOptions(
        status_interval=20,
        stale_timeout=60,
        watchdog_timeout=300,
    )
    client = make_client(options)
    first = AutoStatusClient(status_frame)
    recovered = AutoStatusClient(status_frame)
    clients = iter((first, recovered))
    connect_calls = 0

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        nonlocal connect_calls
        del args, kwargs
        connect_calls += 1
        return next(clients)

    async def immediate_retry_wait(*, after_generation: int, timeout: float) -> bool:
        del after_generation, timeout
        return False

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_wait_for_retry_trigger", immediate_retry_wait)

    try:
        await client.async_start()
        await asyncio.wait_for(first.notify_started.wait(), timeout=1)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)
        old_generation = client.active_session_generation
        assert old_generation is not None
        assert first.status_requests == 1
        assert len(first.write_attempts) == 1

        # The transport drops while the logical session and callback remain live.
        # Deliberately do not deliver first's disconnected callback.
        first.is_connected = False
        client._last_status_request_monotonic = (
            monotonic() - options.status_interval - 1
        )
        client._wake_maintenance_loop()

        await asyncio.wait_for(recovered.notify_started.wait(), timeout=2)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)
        new_generation = client.active_session_generation
        assert new_generation is not None
        assert new_generation != old_generation
        assert first.disconnect_calls == 1
        assert not first.is_connected
        assert first.write_attempts == [client_module.encode_status_request()]
        assert recovered.status_requests == 1
        assert not client._functional_health_event.is_set()

        # The second session needs a real maintenance request and matching status
        # response before it becomes functional-health evidence.
        client._last_status_request_monotonic = (
            monotonic() - options.status_interval - 1
        )
        client._wake_maintenance_loop()
        await asyncio.wait_for(recovered.maintenance_status_received.wait(), timeout=2)
        await asyncio.wait_for(client._functional_health_event.wait(), timeout=1)

        assert connect_calls == 2
        assert recovered.status_requests == 2
        assert recovered.write_attempts == [
            client_module.encode_status_request(),
            client_module.encode_status_request(),
        ]
        assert client._functional_health_generation == new_generation
        assert client.functional_recovery_count == 1
        snapshot = client.snapshot()
        assert snapshot.connected
        assert snapshot.status is not None
        assert snapshot.status.battery_percent == 73
    finally:
        await client.async_stop()
    assert _runtime_owned_tasks_are_clear(client)
    assert client._client is None


@pytest.mark.asyncio
async def test_stop_during_pending_status_retry_releases_runtime_without_poll(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    options = ConnectionOptions(
        status_interval=20,
        stale_timeout=60,
        watchdog_timeout=300,
    )
    client = make_client(options)
    fake = AutoStatusClient(status_frame)
    calls = 0

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        del args, kwargs
        return fake

    async def immediate_retry_wait(*, after_generation: int, timeout: float) -> bool:
        del after_generation, timeout
        return False

    async def fail_request() -> None:
        nonlocal calls
        calls += 1
        raise TimeoutError("injected pending retry")

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_wait_for_retry_trigger", immediate_retry_wait)
    try:
        await client.async_start()
        await asyncio.wait_for(fake.notify_started.wait(), timeout=1)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)
        writes_before = list(fake.write_attempts)
        monkeypatch.setattr(client, "_request_maintenance_status", fail_request)
        client._last_status_request_monotonic = monotonic() - 21
        client._wake_maintenance_loop()
        for _ in range(200):
            if client._status_poll_retry_not_before_monotonic is not None:
                break
            await asyncio.sleep(0)
        assert client._status_poll_retry_not_before_monotonic is not None
        await client.async_stop()
    finally:
        if client._connection_task is not None or client._maintenance_task is not None:
            await client.async_stop()

    assert calls == 1
    assert fake.write_attempts == writes_before
    assert fake.disconnect_calls == 1
    assert _status_poll_retry_deadline_is_clear(client)
    assert _runtime_owned_tasks_are_clear(client)
    assert client._client is None
    assert client.functional_recovery_count == 0


@pytest.mark.asyncio
async def test_rejected_status_write_is_recovered_by_supervisor(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    options = ConnectionOptions(
        status_interval=20,
        stale_timeout=60,
        watchdog_timeout=300,
    )
    client = make_client(options)
    first = AutoStatusClient(
        status_frame,
        fail_maintenance_requests=1,
        maintenance_failure=FakeBleakError,
    )
    recovered = AutoStatusClient(status_frame)
    clients = iter((first, recovered))
    connect_calls = 0

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        nonlocal connect_calls
        del args, kwargs
        connect_calls += 1
        return next(clients)

    async def immediate_retry_wait(*, after_generation: int, timeout: float) -> bool:
        del after_generation, timeout
        return False

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_wait_for_retry_trigger", immediate_retry_wait)
    try:
        await client.async_start()
        await asyncio.wait_for(first.notify_started.wait(), timeout=1)
        await asyncio.wait_for(client._ready_event.wait(), timeout=1)
        old_generation = client.active_session_generation
        assert old_generation is not None
        client._last_status_request_monotonic = monotonic() - 21
        client._wake_maintenance_loop()
        await asyncio.wait_for(first.maintenance_failed.wait(), timeout=3)
        await asyncio.wait_for(recovered.notify_started.wait(), timeout=3)
        await asyncio.wait_for(client._ready_event.wait(), timeout=3)
        new_generation = client.active_session_generation
        assert new_generation is not None
        # Functional health later resets this counter, so check it before then:
        # a handled BLE error must not use the unexpected-task recovery path.
        assert client._runtime_failure_count == 0
        client._last_status_request_monotonic = monotonic() - 21
        client._wake_maintenance_loop()
        await asyncio.wait_for(recovered.maintenance_status_received.wait(), timeout=3)
        await asyncio.wait_for(client._functional_health_event.wait(), timeout=3)

        assert connect_calls == 2
        assert new_generation != old_generation
        assert first.disconnect_calls == 1
        assert not first.is_connected
        assert first.write_attempts == [
            client_module.encode_status_request(),
            client_module.encode_status_request(),
        ]
        assert _status_poll_retry_deadline_is_clear(client)
        assert client._functional_health_generation == new_generation
    finally:
        await client.async_stop()

    assert _runtime_owned_tasks_are_clear(client)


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
    notification_builder: Any,
    status_frame: bytes,
) -> None:
    from custom_components.allpowers_ble.hil.write import KEY, GrantStore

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
        assert _pending_output_transaction_is_clear(client)
        assert not _grant_is_present(grant_store, grant.token)
        assert _fake_transport_is_connected(first)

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
            _disconnect_fake_transport(client)
        await client.async_stop()
