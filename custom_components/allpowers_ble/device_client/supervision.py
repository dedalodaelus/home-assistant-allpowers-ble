"""HA-independent device client supervision for the device state owner."""

from __future__ import annotations
import asyncio
from dataclasses import replace
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from .constants import (
    _LOGGER,
    _UNEXPECTED_TASK_RECOVERY_LIMIT,
    _UNEXPECTED_TASK_RECOVERY_MAX_DELAY,
)
from .models import (
    DeviceNotFoundError,
    NotConnectedError,
    ProbeTransportOwnershipError,
    RuntimeTaskFailureError,
    UnsupportedDeviceError,
)
from .api import has_current_session_readiness
from . import acquisition
from . import transport_release
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import AllpowersDeviceClient


async def async_start(owner: AllpowersDeviceClient) -> None:
    """Start connection and maintenance tasks."""
    if owner._runtime_failure_reason is not None:
        raise RuntimeError(
            "The ALLPOWERS runtime stopped after repeated unexpected task failures"
        )
    if owner._connection_task is not None or owner._maintenance_task is not None:
        if (
            owner._connection_task is not None
            and not owner._connection_task.done()
            and owner._maintenance_task is not None
            and not owner._maintenance_task.done()
        ):
            return
        raise RuntimeError(
            "An ALLPOWERS runtime task has stopped; unload and reload the entry"
        )
    owner._loop = asyncio.get_running_loop()
    owner._stop_event.clear()
    owner._disconnect_event.clear()
    owner._advertisement_event.clear()
    owner._maintenance_wakeup.clear()
    owner._connection_task = asyncio.create_task(
        owner._run_connection_task(), name=f"allpowers-ble-{owner.address}"
    )
    owner._maintenance_task = asyncio.create_task(
        owner._run_maintenance_task(),
        name=f"allpowers-maintenance-{owner.address}",
    )


async def async_stop(owner: AllpowersDeviceClient) -> None:
    """Stop all tasks and release the Bluetooth connection slot."""
    if owner._disconnect_reason_category is None:
        owner._disconnect_reason_category = "manual"
    owner._stop_event.set()
    owner._disconnect_event.set()
    owner._advertisement_event.set()
    owner._maintenance_wakeup.set()
    tasks = [
        task
        for task in (
            owner._refresh_task,
            owner._maintenance_task,
            owner._connection_task,
        )
        if task is not None
    ]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    owner._refresh_task = None
    owner._maintenance_task = None
    owner._connection_task = None
    await owner._disconnect_client()
    if owner._observer is not None:
        owner._observer.emit("stop_runtime", owner._active_session_generation)
        owner._observer = None
    owner._loop = None
    owner._update_callback = None


async def async_wait_ready(owner: AllpowersDeviceClient, timeout: float) -> None:
    """Wait until the active connected session has valid status telemetry."""
    try:
        async with asyncio.timeout(timeout):
            while True:
                if owner._runtime_terminal_event.is_set():
                    raise RuntimeTaskFailureError(
                        "Runtime recovery stopped before current session readiness "
                        "was established: "
                        f"{owner._runtime_failure_reason or 'terminal runtime failure'}"
                    )
                if owner._stop_event.is_set():
                    raise RuntimeTaskFailureError(
                        "Runtime stopped before current session readiness was "
                        "established"
                    )
                if has_current_session_readiness(owner):
                    return

                # Clear before the second predicate check so transitions between
                # the check and waiter creation cannot be lost.
                owner._readiness_changed_event.clear()
                if has_current_session_readiness(owner):
                    return
                if owner._runtime_terminal_event.is_set() or owner._stop_event.is_set():
                    continue

                waiters = {
                    asyncio.create_task(
                        owner._readiness_changed_event.wait(),
                        name="allpowers-readiness-change",
                    ),
                    asyncio.create_task(
                        owner._runtime_terminal_event.wait(),
                        name="allpowers-readiness-terminal",
                    ),
                    asyncio.create_task(
                        owner._stop_event.wait(),
                        name="allpowers-readiness-stop",
                    ),
                }
                try:
                    await asyncio.wait(
                        waiters,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    for waiter in waiters:
                        if not waiter.done():
                            waiter.cancel()
                    await asyncio.gather(*waiters, return_exceptions=True)
    except TimeoutError:
        if (
            owner._connected
            and (
                owner._last_status_request_monotonic is not None
                or acquisition.uses_passive_status(owner)
            )
            and owner._session_status_notification_count == 0
        ):
            owner._record_connection_failure(
                "first_telemetry",
                owner._active_session_generation,
                TimeoutError(),
            )
        raise


async def _connection_loop(owner: AllpowersDeviceClient) -> None:
    delay = 1.0
    ever_connected = False
    while not owner._stop_event.is_set() and owner._runtime_failure_reason is None:
        if owner._runtime_recovery_in_progress:
            await owner._runtime_recovery_done.wait()
            continue
        owner._disconnect_event.clear()
        established = False
        retry_after_generation = owner._retry_route_generation
        owner._retry_not_before_monotonic = owner._loop_time() + 1.0
        try:
            await owner._connect_once()
            established = True
            if ever_connected:
                owner._statistics = replace(
                    owner._statistics,
                    reconnects=owner._statistics.reconnects + 1,
                )
            ever_connected = True
            delay = 1.0
            owner._retry_not_before_monotonic = None
            await owner._disconnect_event.wait()
            retry_after_generation = max(
                retry_after_generation,
                owner._retry_after_route_generation,
            )
        except asyncio.CancelledError:
            raise
        except (
            DeviceNotFoundError,
            UnsupportedDeviceError,
            NotConnectedError,
            ProbeTransportOwnershipError,
            TimeoutError,
            *BLEAK_RETRY_EXCEPTIONS,
        ) as ex:
            owner._last_error = owner._last_error or f"{type(ex).__name__}: connection"
        except Exception as ex:  # pragma: no cover - defensive transport boundary
            owner._last_error = (
                owner._last_error
                or f"Unexpected connection attempt failure ({type(ex).__name__})"
            )
            raise
        finally:
            await transport_release.release_with_retries(owner)
            owner._emit_update()

        if owner._stop_event.is_set():
            break

        retry_timeout = (
            min(1.0, owner._options.reconnect_max_delay)
            if established
            else owner._retry_delay_with_jitter(delay)
        )
        await owner._wait_for_retry_trigger(
            after_generation=retry_after_generation,
            timeout=retry_timeout,
        )
        if established:
            delay = 1.0
        else:
            delay = min(delay * 2, owner._options.reconnect_max_delay)


async def _run_connection_task(owner: AllpowersDeviceClient) -> None:
    """Supervise the connection loop without hiding unexpected exits."""
    while not owner._stop_event.is_set() and owner._runtime_failure_reason is None:
        try:
            await owner._connection_loop()
        except asyncio.CancelledError as ex:
            if owner._stop_event.is_set():
                raise
            await owner._recover_unexpected_task_failure("connection", ex)
        except Exception as ex:
            await owner._recover_unexpected_task_failure("connection", ex)
        else:
            if owner._stop_event.is_set() or owner._runtime_failure_reason is not None:
                return
            await owner._recover_unexpected_task_failure(
                "connection", RuntimeError("connection loop exited unexpectedly")
            )


async def _run_maintenance_task(owner: AllpowersDeviceClient) -> None:
    """Supervise the maintenance loop without hiding unexpected exits."""
    while not owner._stop_event.is_set() and owner._runtime_failure_reason is None:
        try:
            await owner._maintenance_loop()
        except asyncio.CancelledError as ex:
            if owner._stop_event.is_set():
                raise
            await owner._recover_unexpected_task_failure("maintenance", ex)
        except Exception as ex:
            await owner._recover_unexpected_task_failure("maintenance", ex)
        else:
            if owner._stop_event.is_set() or owner._runtime_failure_reason is not None:
                return
            await owner._recover_unexpected_task_failure(
                "maintenance", RuntimeError("maintenance loop exited unexpectedly")
            )


async def _recover_unexpected_task_failure(
    owner: AllpowersDeviceClient,
    task_name: str,
    error: BaseException,
) -> None:
    """Invalidate the session and perform one bounded, coalesced recovery."""
    if owner._stop_event.is_set() or owner._runtime_failure_reason is not None:
        return
    if owner._runtime_recovery_in_progress:
        try:
            await owner._runtime_recovery_done.wait()
        except asyncio.CancelledError:
            if not owner._stop_event.is_set():
                owner._set_terminal_runtime_failure(
                    f"{task_name} supervisor was cancelled while waiting for "
                    "another recovery attempt"
                )
            raise
        return

    owner._runtime_recovery_in_progress = True
    owner._runtime_recovery_done.clear()
    owner._runtime_failure_count += 1
    recovery_stage = "session invalidation"
    try:
        owner._invalidate_runtime_session()
        owner._last_error = (
            f"Unexpected {task_name} task failure ({type(error).__name__})"
        )
        _LOGGER.error(
            "Unexpected ALLPOWERS BLE %s task failure (%s); "
            "starting bounded recovery attempt %s of %s",
            task_name,
            type(error).__name__,
            owner._runtime_failure_count,
            _UNEXPECTED_TASK_RECOVERY_LIMIT,
        )
        owner._emit_update()

        recovery_stage = "BLE cleanup"
        await transport_release.release_with_retries(owner)
        if owner._client is not None and owner._client.is_connected:
            raise RuntimeError("BLE client remains connected after cleanup")
        if owner._stop_event.is_set():
            return
        if owner._runtime_failure_count >= _UNEXPECTED_TASK_RECOVERY_LIMIT:
            owner._set_terminal_runtime_failure(
                "Three consecutive unexpected task failures occurred "
                "without functional recovery"
            )
            return

        recovery_stage = "backoff"
        await asyncio.sleep(
            owner._unexpected_task_recovery_delay(owner._runtime_failure_count)
        )
    except asyncio.CancelledError:
        if not owner._stop_event.is_set():
            owner._set_terminal_runtime_failure(
                f"{task_name} recovery was cancelled during {recovery_stage}"
            )
        raise
    except Exception as recovery_error:
        owner._set_terminal_runtime_failure(
            f"{recovery_stage} failed after an unexpected {task_name} task "
            f"failure ({type(recovery_error).__name__})"
        )
    finally:
        owner._runtime_recovery_in_progress = False
        owner._runtime_recovery_done.set()
    if not owner._stop_event.is_set() and owner._runtime_failure_reason is None:
        owner._wake_maintenance_loop()


def _unexpected_task_recovery_delay(failure_count: int) -> float:
    """Bound backoff between unexpected-task recovery attempts."""
    return min(
        float(2 ** max(0, failure_count - 1)),
        _UNEXPECTED_TASK_RECOVERY_MAX_DELAY,
    )


def _set_terminal_runtime_failure(owner: AllpowersDeviceClient, reason: str) -> None:
    """Stop automatic retries and publish a persistent actionable failure."""
    owner._runtime_failure_reason = reason
    owner._clear_runtime_status_poll()
    owner._runtime_terminal_event.set()
    owner._runtime_recovery_in_progress = False
    owner._runtime_recovery_done.set()
    owner._last_error = reason
    owner._stop_event.set()
    owner._advertisement_event.set()
    owner._request_disconnect(owner._retry_route_generation)
    owner._wake_maintenance_loop()
    _LOGGER.error("ALLPOWERS BLE runtime recovery stopped: %s", reason)
    owner._emit_update()
