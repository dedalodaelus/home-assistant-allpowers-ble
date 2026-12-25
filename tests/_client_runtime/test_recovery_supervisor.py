"""Connection-loop, maintenance, probing, and lifecycle tests."""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Any

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import (
    AllpowersBLEClient,
    RuntimeTaskFailureError,
    UnsupportedDeviceError,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions

from tests.ha_stubs import (
    FakeClient,
    FakeDevice,
)
from tests.helpers import settings, status


from tests._client_runtime.support import (
    AutoStatusClient,
    Services,
    _fake_transport_is_connected,
    _keepalive_is_pending,
    _runtime_failure_reason,
    _runtime_is_connected,
    _runtime_owns_transport,
    connect_fake,
    make_client,
    _set_client_transport,
)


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

    reason = _runtime_failure_reason(client)
    assert reason is not None
    assert "BLE cleanup failed" in reason
    assert _runtime_owns_transport(client, fake)
    assert _fake_transport_is_connected(fake)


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
    assert _fake_transport_is_connected(fake)
    assert _runtime_owns_transport(client, fake)
    reason = _runtime_failure_reason(client)
    assert reason is not None
    assert "GATT cleanup failed" in reason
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
        reason = _runtime_failure_reason(client)
        assert reason is not None
        assert "cleanup failed" in reason
        assert _runtime_owns_transport(client, fake)
        assert _fake_transport_is_connected(fake)
        assert not _runtime_is_connected(client)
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
    connect_fake(client)
    client._status_monotonic = monotonic()
    client._ready_event.set()
    await client.async_wait_ready(0.1)
    failed = make_client()
    failed._set_terminal_runtime_failure("injected terminal failure")
    with pytest.raises(RuntimeTaskFailureError, match="current session readiness"):
        await failed.async_wait_ready(0.1)
    stopped = make_client()
    stopped._stop_event.set()
    with pytest.raises(RuntimeTaskFailureError, match="Runtime stopped"):
        await stopped.async_wait_ready(0.1)
    timed_out = make_client()
    with pytest.raises(TimeoutError):
        await timed_out.async_wait_ready(0.001)
    stale_event = make_client()
    stale_event._ready_event.set()
    with pytest.raises(TimeoutError):
        await stale_event.async_wait_ready(0.001)

    cancelled = make_client()
    existing_tasks = asyncio.all_tasks()
    cancelled_wait = asyncio.create_task(cancelled.async_wait_ready(0.1))
    await asyncio.sleep(0)
    cancelled_wait.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled_wait
    await asyncio.sleep(0)
    assert asyncio.all_tasks() <= existing_tasks

    enabled = ConnectionOptions(settings_keepalive=True)
    await client.async_apply_options(enabled)
    assert _keepalive_is_pending(client)
    disabled = ConnectionOptions(settings_keepalive=False)
    await client.async_apply_options(disabled)
    assert not _keepalive_is_pending(client)

    unchanged = make_client(ConnectionOptions(settings_keepalive=True))
    unchanged._initial_settings_keepalive_pending = False
    await unchanged.async_apply_options(ConnectionOptions(settings_keepalive=True))
    assert not _keepalive_is_pending(unchanged)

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
@pytest.mark.parametrize("new_session_ready", [False, True])
async def test_wait_ready_revalidates_after_waiter_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    new_session_ready: bool,
) -> None:
    """A ready event cleared during cleanup cannot satisfy the wait."""
    import custom_components.allpowers_ble.device_client.supervision as supervision

    client = make_client()
    connect_fake(client)
    generation = client._active_session_generation

    cleanup_started = asyncio.Event()
    first_wait_started = asyncio.Event()
    release_cleanup = asyncio.Event()
    second_wait_started = asyncio.Event()
    original_gather = asyncio.gather
    original_wait = asyncio.wait
    cleanup_batches: list[tuple[asyncio.Future[Any], ...]] = []
    wait_calls = 0

    async def gated_gather(
        *tasks: asyncio.Future[Any], return_exceptions: bool = False
    ) -> list[Any]:
        if not cleanup_batches:
            cleanup_started.set()
            await release_cleanup.wait()
        cleanup_batches.append(tuple(tasks))
        return await original_gather(*tasks, return_exceptions=return_exceptions)

    async def observed_wait(*args: Any, **kwargs: Any) -> Any:
        nonlocal wait_calls
        wait_calls += 1
        if wait_calls == 1:
            first_wait_started.set()
        if wait_calls == 2:
            second_wait_started.set()
        return await original_wait(*args, **kwargs)

    monkeypatch.setattr(supervision.asyncio, "gather", gated_gather)
    monkeypatch.setattr(supervision.asyncio, "wait", observed_wait)
    wait_task = asyncio.create_task(client.async_wait_ready(0.2))
    try:
        await asyncio.wait_for(first_wait_started.wait(), timeout=0.2)
        client._status = status()
        client._status_monotonic = monotonic()
        client._ready_event.set()
        client._readiness_changed_event.set()
        await asyncio.wait_for(cleanup_started.wait(), timeout=0.2)
        client._invalidate_runtime_session()
        release_cleanup.set()
        await asyncio.wait_for(second_wait_started.wait(), timeout=0.2)
        assert not wait_task.done()
        assert client._active_session_generation is None
        assert not client._ready_event.is_set()

        if new_session_ready:
            generation = client._activate_session_generation()
            client._disconnect_event.clear()
            _set_client_transport(client, FakeClient())
            client._connected = True
            client._status = status()
            client._status_monotonic = monotonic()
            client._ready_event.set()
            client._readiness_changed_event.set()
            await asyncio.wait_for(wait_task, timeout=0.2)
            assert client._active_session_generation == generation
        else:
            with pytest.raises(TimeoutError):
                await wait_task
        assert all(task.done() for batch in cleanup_batches for task in batch)
    finally:
        release_cleanup.set()
        if not wait_task.done():
            wait_task.cancel()
            await original_gather(wait_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_wait_ready_accepts_transition_during_readiness_recheck(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session becoming ready while the signal resets is observed inline."""
    import custom_components.allpowers_ble.device_client.supervision as supervision

    client = make_client()
    connect_fake(client)
    original_check = supervision.has_current_session_readiness
    checks = 0

    def become_ready_during_recheck(owner: AllpowersBLEClient) -> bool:
        nonlocal checks
        checks += 1
        if checks == 2:
            owner._status_monotonic = monotonic()
            owner._ready_event.set()
        return original_check(owner)

    monkeypatch.setattr(
        supervision, "has_current_session_readiness", become_ready_during_recheck
    )
    await client.async_wait_ready(0.1)

    assert checks == 2


@pytest.mark.asyncio
async def test_wait_ready_rechecks_stop_after_resetting_readiness_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stop arriving at the reset boundary exits without creating waiters."""
    import custom_components.allpowers_ble.device_client.supervision as supervision

    client = make_client()
    original_check = supervision.has_current_session_readiness
    checks = 0

    def stop_during_recheck(owner: AllpowersBLEClient) -> bool:
        nonlocal checks
        checks += 1
        if checks == 2:
            owner._stop_event.set()
        return original_check(owner)

    async def unexpected_wait(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise AssertionError("stop at the reset boundary must not create waiters")

    monkeypatch.setattr(
        supervision, "has_current_session_readiness", stop_during_recheck
    )
    monkeypatch.setattr(supervision.asyncio, "wait", unexpected_wait)
    with pytest.raises(RuntimeTaskFailureError, match="Runtime stopped"):
        await client.async_wait_ready(0.1)

    assert checks == 2
