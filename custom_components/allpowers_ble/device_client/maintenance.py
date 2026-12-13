"""HA-independent device client maintenance for the device state owner."""

from __future__ import annotations
import asyncio
from dataclasses import replace
from time import monotonic
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from .observer import ObserverSlot
from .decisions.maintenance import (
    KeepaliveRecoveryAction,
    WatchdogKind,
    expired_watchdog_kind,
    next_maintenance_deadline,
    settings_keepalive_authorization_pending,
    settings_keepalive_deadline,
    settings_keepalive_recovery_action,
)
from .decisions.session import freshness_state
from .model_support import ModelSupport, canonical_model_identity
from ..protocol import StateUnavailableError
from .constants import (
    _LOGGER,
    _RECONNECT_JITTER_RATIO,
    _RSSI_UPDATE_MIN_DELTA,
    _RSSI_UPDATE_MAX_INTERVAL,
    _SETTINGS_KEEPALIVE_RETRY_MAX_DELAY,
    _STATUS_POLL_RETRY_MAX_DELAY,
)
from .models import NotConnectedError
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import AllpowersDeviceClient


async def _handle_due_settings_keepalive(
    owner: AllpowersDeviceClient, now: float
) -> tuple[bool, int | None]:
    keepalive_deadline = owner._settings_keepalive_deadline(now)
    if keepalive_deadline is None or keepalive_deadline > now:
        return False, None
    session_generation = owner._active_session_generation
    owner._last_settings_keepalive_attempt_monotonic = now
    maintenance_poll_id: int | None = None
    if session_generation is not None:
        try:
            await owner.async_send_settings_keepalive(
                expected_session_generation=session_generation,
                automatic=True,
            )
        except StateUnavailableError as ex:
            _LOGGER.debug(
                "Automatic settings keepalive for %s needs a fresh "
                "settings snapshot: %s",
                owner.address,
                ex,
            )
            support = owner._runtime_model_support()
            session_current = owner._connected and (
                owner._active_session_generation == session_generation
            )
            keepalive_capable = support.capabilities.write_settings_keepalive
            recovery_action = settings_keepalive_recovery_action(
                session_current=session_current,
                keepalive_capable=keepalive_capable,
                authorization_pending=(
                    session_current
                    and not keepalive_capable
                    and owner._settings_keepalive_authorization_pending(support)
                ),
                now=now,
                last_keepalive_monotonic=owner._last_settings_keepalive_monotonic,
                settings_monotonic=owner._settings_monotonic,
                connected_monotonic=owner._connected_monotonic,
                keepalive_interval=owner._options.settings_keepalive_interval,
                has_settings=owner._settings is not None,
                settings_stale_timeout=owner._options.settings_stale_timeout,
                has_pending_settings_transaction=(
                    owner._pending_settings_transaction is not None
                ),
                settings_confirmation_blocked=(
                    owner._settings_blocked_until_version is not None
                ),
            )
            if recovery_action is KeepaliveRecoveryAction.RECONNECT:
                await owner.async_reconnect(
                    "Settings confirmation unavailable; renewing BLE session",
                    expected_session_generation=session_generation,
                )
            elif recovery_action is KeepaliveRecoveryAction.REQUEST_STATUS:
                previous_status_request_at = owner._last_status_request_monotonic
                try:
                    maintenance_poll_id = await owner._request_maintenance_status(
                        expected_session_generation=session_generation
                    )
                except (
                    NotConnectedError,
                    TimeoutError,
                    *BLEAK_RETRY_EXCEPTIONS,
                ) as refresh_ex:
                    _LOGGER.debug(
                        "Settings keepalive recovery status request failed for %s: %s",
                        owner.address,
                        refresh_ex,
                    )
                finally:
                    if (
                        owner._connected
                        and owner._active_session_generation == session_generation
                    ):
                        status_request_at = owner._last_status_request_monotonic
                        cooldown_anchor = owner._loop_time()
                        if status_request_at is not None and (
                            status_request_at != previous_status_request_at
                            or status_request_at == cooldown_anchor
                        ):
                            cooldown_anchor = status_request_at
                        retry_delay = min(
                            owner._options.status_interval,
                            _SETTINGS_KEEPALIVE_RETRY_MAX_DELAY,
                        )
                        owner._settings_keepalive_retry_not_before_monotonic = (
                            cooldown_anchor + retry_delay
                        )
        except (NotConnectedError, TimeoutError, *BLEAK_RETRY_EXCEPTIONS) as ex:
            if (
                owner._connected
                and owner._active_session_generation == session_generation
            ):
                retry_delay = min(
                    owner._options.status_interval,
                    _SETTINGS_KEEPALIVE_RETRY_MAX_DELAY,
                )
                owner._settings_keepalive_retry_not_before_monotonic = (
                    owner._loop_time() + retry_delay
                )
            _LOGGER.debug(
                "Automatic settings keepalive failed for %s: %s",
                owner.address,
                ex,
            )
    return True, maintenance_poll_id


async def _maintenance_loop(owner: AllpowersDeviceClient) -> None:
    while not owner._stop_event.is_set() and owner._runtime_failure_reason is None:
        if owner._runtime_recovery_in_progress:
            await owner._runtime_recovery_done.wait()
            continue
        if not owner._connected:
            await owner._wait_for_maintenance_wakeup(timeout=None)
            continue

        now = owner._loop_time()
        action_taken = False
        maintenance_poll_id: int | None = None
        owner._emit_freshness_change(now)

        watchdog_kind = expired_watchdog_kind(
            now=now,
            watchdog_timeout=owner._options.watchdog_timeout,
            last_packet_monotonic=owner._last_packet_monotonic,
            status_monotonic=owner._status_monotonic,
            connected_monotonic=owner._connected_monotonic,
        )
        if watchdog_kind is WatchdogKind.TRANSPORT:
            owner._statistics = replace(
                owner._statistics,
                watchdog_resets=owner._statistics.watchdog_resets + 1,
                transport_watchdog_resets=(
                    owner._statistics.transport_watchdog_resets + 1
                ),
            )
            await owner.async_reconnect("Transport watchdog expired")
            action_taken = True
        elif watchdog_kind is WatchdogKind.TELEMETRY:
            owner._statistics = replace(
                owner._statistics,
                watchdog_resets=owner._statistics.watchdog_resets + 1,
                telemetry_watchdog_resets=(
                    owner._statistics.telemetry_watchdog_resets + 1
                ),
            )
            await owner.async_reconnect("Telemetry watchdog expired")
            action_taken = True

        if not action_taken:
            action_taken, maintenance_poll_id = await _handle_due_settings_keepalive(
                owner, now
            )

        poll_deadline = (
            now
            if owner._last_status_request_monotonic is None
            else owner._last_status_request_monotonic + owner._options.status_interval
        )
        if owner._status_poll_retry_not_before_monotonic is not None:
            poll_deadline = max(
                poll_deadline, owner._status_poll_retry_not_before_monotonic
            )
        if not action_taken and now >= poll_deadline:
            generation = owner._active_session_generation
            try:
                maintenance_poll_id = await owner._request_maintenance_status()
            except (NotConnectedError, TimeoutError, *BLEAK_RETRY_EXCEPTIONS) as ex:
                if (
                    generation is not None
                    and owner._connected
                    and owner._active_session_generation == generation
                ):
                    transport = owner._client
                    if (
                        isinstance(ex, NotConnectedError)
                        and transport is not None
                        and not transport.is_connected
                    ):
                        await owner.async_reconnect(
                            "Status poll found disconnected BLE transport",
                            expected_session_generation=generation,
                        )
                    else:
                        retry_delay = min(
                            owner._options.status_interval,
                            _STATUS_POLL_RETRY_MAX_DELAY,
                        )
                        owner._status_poll_retry_not_before_monotonic = (
                            owner._loop_time() + retry_delay
                        )
                _LOGGER.debug(
                    "Maintenance status request failed (%s)", type(ex).__name__
                )
            else:
                owner._status_poll_retry_not_before_monotonic = None
            action_taken = True

        generation = owner._active_session_generation
        if (
            generation is not None
            and maintenance_poll_id is not None
            and owner._runtime_status_poll_id == maintenance_poll_id
            and owner._runtime_status_poll_generation == generation
            and owner._runtime_status_poll_write_completed_id == maintenance_poll_id
        ):
            owner._runtime_status_poll_cycle_completed_id = maintenance_poll_id
            owner._mark_functionally_healthy(
                generation,
                maintenance_poll_id,
            )

        wait_reference = owner._loop_time()
        next_deadline = (
            owner._next_maintenance_deadline(wait_reference)
            if owner._connected
            else None
        )
        timeout: float | None = None
        if next_deadline is not None:
            timeout = max(0.001, next_deadline - wait_reference)
        await owner._wait_for_maintenance_wakeup(timeout)


async def _request_maintenance_status(
    owner: AllpowersDeviceClient,
    *,
    expected_session_generation: int | None = None,
) -> int:
    """Track a maintenance poll for functional-recovery evidence."""
    generation = (
        expected_session_generation
        if expected_session_generation is not None
        else owner._active_session_generation
    )
    if generation is None:
        raise NotConnectedError("No active BLE session for maintenance poll")
    owner._runtime_status_poll_counter += 1
    poll_id = owner._runtime_status_poll_counter
    try:
        await owner.async_request_status(
            expected_session_generation=generation,
            _maintenance_poll_id=poll_id,
        )
    except BaseException:
        owner._clear_runtime_status_poll(poll_id)
        raise
    return poll_id


def _arm_runtime_status_poll(
    owner: AllpowersDeviceClient, poll_id: int, generation: int | None
) -> None:
    """Bind functional-health evidence to a poll at the locked write boundary."""
    owner._runtime_status_poll_id = poll_id
    owner._runtime_status_poll_generation = generation
    owner._runtime_status_poll_write_completed_id = None
    owner._runtime_status_poll_response_id = None
    owner._runtime_status_poll_cycle_completed_id = None


def _clear_runtime_status_poll(
    owner: AllpowersDeviceClient, poll_id: int | None = None
) -> None:
    """Discard poll evidence, optionally only when it belongs to one attempt."""
    if poll_id is not None and owner._runtime_status_poll_id != poll_id:
        return
    owner._runtime_status_poll_id = None
    owner._runtime_status_poll_generation = None
    owner._runtime_status_poll_write_completed_id = None
    owner._runtime_status_poll_response_id = None
    owner._runtime_status_poll_cycle_completed_id = None


def _mark_functionally_healthy(
    owner: AllpowersDeviceClient,
    generation: int | None,
    poll_id: int | None,
) -> None:
    """Record a full maintenance poll/response on a healthy live runtime."""
    if (
        generation is None
        or poll_id is None
        or generation != owner._active_session_generation
        or owner._runtime_failure_reason is not None
        or poll_id != owner._runtime_status_poll_id
        or generation != owner._runtime_status_poll_generation
        or poll_id != owner._runtime_status_poll_write_completed_id
        or poll_id != owner._runtime_status_poll_response_id
        or poll_id != owner._runtime_status_poll_cycle_completed_id
        or owner._functional_health_generation == generation
        or not owner.is_connected
        or not owner._ready_event.is_set()
        or owner._status is None
        or owner._status_monotonic is None
        or owner._connection_task is None
        or owner._connection_task.done()
        or owner._maintenance_task is None
        or owner._maintenance_task.done()
    ):
        return

    owner._functional_health_generation = generation
    owner._functional_recovery_count += 1
    owner._runtime_failure_count = 0
    owner._clear_runtime_status_poll(poll_id)
    owner._functional_health_event.set()
    _LOGGER.info("ALLPOWERS BLE runtime passed functional maintenance check")
    owner._emit_update()


def _wake_maintenance_loop(owner: AllpowersDeviceClient) -> None:
    loop = owner._loop
    if loop is None or loop.is_closed():
        owner._maintenance_wakeup.set()
        return
    loop.call_soon_threadsafe(owner._maintenance_wakeup.set)


async def _wait_for_maintenance_wakeup(
    owner: AllpowersDeviceClient, timeout: float | None
) -> None:
    stop_wait = asyncio.create_task(owner._stop_event.wait())
    wake_wait = asyncio.create_task(owner._maintenance_wakeup.wait())
    try:
        done, pending = await asyncio.wait(
            {stop_wait, wake_wait},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in done:
            exception = task.exception()
            if exception is not None and not isinstance(exception, TimeoutError):
                raise exception
        if wake_wait in done and wake_wait.exception() is None:
            owner._maintenance_wakeup.clear()
    finally:
        for task in (stop_wait, wake_wait):
            if not task.done():
                task.cancel()
        await asyncio.gather(stop_wait, wake_wait, return_exceptions=True)


def _next_maintenance_deadline(
    owner: AllpowersDeviceClient, now: float
) -> float | None:
    return next_maintenance_deadline(
        now=now,
        watchdog_timeout=owner._options.watchdog_timeout,
        status_monotonic=owner._status_monotonic,
        last_packet_monotonic=owner._last_packet_monotonic,
        connected_monotonic=owner._connected_monotonic,
        last_status_request_monotonic=owner._last_status_request_monotonic,
        status_interval=owner._options.status_interval,
        status_retry_not_before_monotonic=(
            owner._status_poll_retry_not_before_monotonic
        ),
        keepalive_deadline=owner._settings_keepalive_deadline(now),
        stale_timeout=owner._options.stale_timeout,
        settings_monotonic=owner._settings_monotonic,
        settings_stale_timeout=owner._options.settings_stale_timeout,
    )


def _settings_keepalive_deadline(
    owner: AllpowersDeviceClient, now: float
) -> float | None:
    if not owner._options.settings_keepalive:
        return None
    support = owner._runtime_model_support()
    authorization_pending = owner._settings_keepalive_authorization_pending(support)
    return settings_keepalive_deadline(
        enabled=owner._options.settings_keepalive,
        keepalive_capable=support.capabilities.write_settings_keepalive,
        authorization_pending=authorization_pending,
        initial_keepalive_pending=owner._initial_settings_keepalive_pending,
        has_settings=owner._settings is not None,
        settings_monotonic=owner._settings_monotonic,
        now=now,
        settings_stale_timeout=owner._options.settings_stale_timeout,
        last_keepalive_monotonic=owner._last_settings_keepalive_monotonic,
        connected_monotonic=owner._connected_monotonic,
        keepalive_interval=owner._options.settings_keepalive_interval,
        retry_not_before_monotonic=(
            owner._settings_keepalive_retry_not_before_monotonic
        ),
    )


def _settings_keepalive_authorization_pending(
    owner: AllpowersDeviceClient,
    support: ModelSupport | None = None,
) -> bool:
    """Return whether a supported candidate still lacks live identity evidence."""
    current_support = support or owner._runtime_model_support()
    return settings_keepalive_authorization_pending(
        supported=current_support.supported,
        identity=canonical_model_identity(owner._device_identity),
        identity_conflicted=owner._identity_conflicted,
        session_hardware_revision_present=owner._session_hardware_revision is not None,
    )


async def _sleep_until_retry(owner: AllpowersDeviceClient, delay: float) -> None:
    await owner._wait_for_retry_trigger(
        after_generation=owner._retry_route_generation,
        timeout=delay,
    )


async def _wait_for_retry_trigger(
    owner: AllpowersDeviceClient,
    *,
    after_generation: int,
    timeout: float,
) -> bool:
    """Wait for route eligibility or both the fallback and retry floor."""
    deadline = owner._loop_time() + max(0.0, timeout)
    observed_route_change = False
    while not owner._stop_event.is_set():
        retry_not_before = owner._retry_not_before_monotonic
        if observed_route_change and (
            retry_not_before is None or owner._loop_time() >= retry_not_before
        ):
            return True
        if owner._retry_route_generation > after_generation:
            observed_route_change = True
            after_generation = owner._retry_route_generation
            if retry_not_before is None or owner._loop_time() >= retry_not_before:
                return True

        owner._advertisement_event.clear()
        if owner._retry_route_generation > after_generation:
            observed_route_change = True
            after_generation = owner._retry_route_generation
            retry_not_before = owner._retry_not_before_monotonic
            if retry_not_before is None or owner._loop_time() >= retry_not_before:
                return True

        now = owner._loop_time()
        retry_not_before = owner._retry_not_before_monotonic
        if now >= deadline and (retry_not_before is None or now >= retry_not_before):
            return False
        if (
            observed_route_change
            and retry_not_before is not None
            and now < retry_not_before
        ):
            wake_deadline = retry_not_before
        else:
            wake_deadline = max(
                deadline,
                retry_not_before if retry_not_before is not None else deadline,
            )
        remaining = wake_deadline - now
        try:
            async with asyncio.timeout(remaining):
                await owner._advertisement_event.wait()
        except TimeoutError:
            continue

    return False


def _loop_time(owner: AllpowersDeviceClient) -> float:
    return monotonic()


def _retry_delay_with_jitter(owner: AllpowersDeviceClient, delay: float) -> float:
    """Return a bounded reconnect delay with symmetric jitter."""
    bounded_delay = min(max(0.0, delay), owner._options.reconnect_max_delay)
    jitter_span = bounded_delay * _RECONNECT_JITTER_RATIO
    jitter = owner._reconnect_jitter(-jitter_span, jitter_span)
    return min(
        max(0.0, bounded_delay + jitter),
        owner._options.reconnect_max_delay,
    )


def _should_publish_rssi(owner: AllpowersDeviceClient, rssi: int | None) -> bool:
    """Throttle RSSI-only updates while preserving meaningful changes."""
    if rssi is None:
        should_publish = owner._last_published_rssi is not None
        if should_publish:
            owner._last_published_rssi = None
            owner._last_rssi_publish_monotonic = owner._loop_time()
        return should_publish

    now = owner._loop_time()
    if owner._last_published_rssi is None:
        owner._last_published_rssi = rssi
        owner._last_rssi_publish_monotonic = now
        return True

    if abs(rssi - owner._last_published_rssi) >= _RSSI_UPDATE_MIN_DELTA:
        owner._last_published_rssi = rssi
        owner._last_rssi_publish_monotonic = now
        return True

    last_publish = owner._last_rssi_publish_monotonic
    if last_publish is not None and now - last_publish >= _RSSI_UPDATE_MAX_INTERVAL:
        owner._last_published_rssi = rssi
        owner._last_rssi_publish_monotonic = now
        return True
    return False


def _freshness(owner: AllpowersDeviceClient, now: float) -> tuple[bool, bool]:
    return freshness_state(
        connected=owner._connected,
        status_monotonic=owner._status_monotonic,
        settings_monotonic=owner._settings_monotonic,
        now=now,
        stale_timeout=owner._options.stale_timeout,
        settings_stale_timeout=owner._options.settings_stale_timeout,
    )


def _emit_freshness_change(owner: AllpowersDeviceClient, now: float) -> None:
    freshness = owner._freshness(now)
    if freshness == owner._reported_freshness:
        return
    owner._reported_freshness = freshness
    owner._emit_update()


def _record_settings_write_activity(owner: AllpowersDeviceClient, now: float) -> None:
    owner._last_settings_keepalive_monotonic = now
    owner._last_settings_keepalive_attempt_monotonic = None
    owner._settings_keepalive_retry_not_before_monotonic = None
    owner._initial_settings_keepalive_pending = False


def _emit_update(owner: AllpowersDeviceClient) -> None:
    callback = owner._update_callback
    if callback is None:
        return
    try:
        callback()
    except Exception:
        _LOGGER.exception(
            "ALLPOWERS BLE update callback failed; preserving runtime safety actions"
        )


def _record_connection_failure(
    owner: AllpowersDeviceClient,
    stage: str,
    generation: int | None,
    error: BaseException,
) -> None:
    if stage == "initial_status_request" and not owner._disconnect_reason_category:
        owner._disconnect_reason_category = "write_failure"
    owner._readiness_changed_event.set()
    owner._last_error = f"{type(error).__name__}: {stage}"
    ObserverSlot.report_failure(owner._observer, _LOGGER, generation, stage, error)
