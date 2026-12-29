"""Bounded temporary-probe cleanup and transport-release verification."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic

from .constants import _LOGGER
from .models import ProbeTransportOwnershipError
from .observer import ObserverSlot
from .transport_release import TransportReleaseState, release_is_confirmed


class _RecoverableProbeLease(Protocol):
    client: BleakClient | None
    pending_tasks: tuple[asyncio.Task[Any], ...]
    owner_kind: str
    acquisition_pending: bool
    unresolved: bool
    release_confirmed: bool
    release_state: TransportReleaseState | None


@dataclass(frozen=True, slots=True)
class ProbeCleanupOutcome:
    error: BaseException | None
    pending_tasks: tuple[asyncio.Task[Any], ...] = ()


async def _await_cleanup_outcome(
    cleanup_task: asyncio.Task[ProbeCleanupOutcome],
    *,
    primary_error: BaseException | None,
    tracked_tasks: list[asyncio.Task[Any]],
) -> tuple[ProbeCleanupOutcome, BaseException | None]:
    """Join shielded cleanup without spinning if its inner task is cancelled."""

    def pending_tasks() -> tuple[asyncio.Task[Any], ...]:
        return tuple(task for task in tracked_tasks if not task.done())

    outcome: ProbeCleanupOutcome | None = None
    while outcome is None:
        try:
            outcome = await asyncio.shield(cleanup_task)
        except asyncio.CancelledError as ex:
            if primary_error is None:
                primary_error = ex
            if cleanup_task.done():
                if cleanup_task.cancelled():
                    outcome = ProbeCleanupOutcome(
                        error=ProbeTransportOwnershipError(
                            "Probe cleanup was cancelled before transport release "
                            "could be confirmed."
                        ),
                        pending_tasks=pending_tasks(),
                    )
                else:
                    try:
                        outcome = cleanup_task.result()
                    except BaseException as cleanup_error:
                        outcome = ProbeCleanupOutcome(
                            error=cleanup_error,
                            pending_tasks=pending_tasks(),
                        )
        except BaseException:
            outcome = ProbeCleanupOutcome(
                error=ProbeTransportOwnershipError(
                    "Probe cleanup failed before transport release could be confirmed."
                ),
                pending_tasks=pending_tasks(),
            )
    return outcome, primary_error


def _emit(
    slot: ObserverSlot | None, method: str, *event: object, **details: object
) -> None:
    if slot is not None:
        slot.emit(method, *event, **details)


def _consume_cleanup_task(task: asyncio.Task[Any]) -> None:
    """Retrieve late cleanup exceptions after the caller's budget expires."""
    try:
        task.exception()
    except asyncio.CancelledError, Exception:
        pass


async def _bounded_cleanup_call(
    operation: Awaitable[None],
    *,
    timeout: float,
    track_task: Callable[[asyncio.Task[Any]], None],
) -> tuple[BaseException | None, asyncio.Task[Any] | None]:
    """Wait one cleanup stage for at most its independent cleanup budget."""

    async def run_operation() -> None:
        await operation

    task: asyncio.Task[None] = asyncio.create_task(run_operation())
    track_task(task)
    try:
        done, _pending = await asyncio.wait({task}, timeout=timeout)
    except asyncio.CancelledError:
        task.cancel()
        task.add_done_callback(_consume_cleanup_task)
        raise
    if not done:
        task.cancel()
        await asyncio.sleep(0)
        if task.done():
            _consume_cleanup_task(task)
            return TimeoutError("Probe cleanup stage exceeded its budget"), None
        task.add_done_callback(_consume_cleanup_task)
        return TimeoutError("Probe cleanup stage exceeded its budget"), task
    try:
        task.result()
    except BaseException as ex:
        return ex, None
    return None, None


async def disconnect_probe_client(
    client: BleakClient,
    release_state: TransportReleaseState,
    *,
    timeout: float,
    track_task: Callable[[asyncio.Task[Any]], None],
) -> tuple[BaseException | None, asyncio.Task[Any] | None, bool]:
    """Try one bounded release using evidence frozen before the first call."""
    if release_state.client is not client:
        raise ProbeTransportOwnershipError(
            "Probe release evidence belongs to a different transport."
        )
    if release_state.connected_before_first_attempt is None:
        release_state.connected_before_first_attempt = client.is_connected
    disconnect_error, pending = await _bounded_cleanup_call(
        client.disconnect(), timeout=timeout, track_task=track_task
    )
    confirmed = (
        pending is None
        and release_state.connected_before_first_attempt is not None
        and release_is_confirmed(
            disconnect_error,
            connected_before_first_attempt=(
                release_state.connected_before_first_attempt
            ),
            connected_after_attempt=client.is_connected,
        )
    )
    return disconnect_error, pending, confirmed


async def recover_probe_transport(
    lease: _RecoverableProbeLease, *, timeout: float
) -> None:
    """Try one bounded release for an idle unresolved probe lease."""
    if (
        lease.owner_kind != "probe"
        or not lease.unresolved
        or lease.release_confirmed
        or lease.client is None
        or lease.release_state is None
        or lease.release_state.client is not lease.client
        or lease.acquisition_pending
        or any(not task.done() for task in lease.pending_tasks)
    ):
        return

    client = lease.client
    release_state = lease.release_state

    def track_task(task: asyncio.Task[Any]) -> None:
        lease.pending_tasks = (*lease.pending_tasks, task)

    async def recover() -> None:
        try:
            _error, _pending, confirmed = await disconnect_probe_client(
                client,
                release_state,
                timeout=timeout,
                track_task=track_task,
            )
            if confirmed:
                lease.release_confirmed = True
        finally:
            lease.pending_tasks = tuple(
                task
                for task in lease.pending_tasks
                if task is not asyncio.current_task() and not task.done()
            )

    task = asyncio.create_task(recover())
    lease.pending_tasks = (*lease.pending_tasks, task)

    def finish_recovery(completed: asyncio.Task[Any]) -> None:
        lease.pending_tasks = tuple(
            pending
            for pending in lease.pending_tasks
            if pending is not completed and not pending.done()
        )
        try:
            completed.exception()
        except asyncio.CancelledError:
            pass

    task.add_done_callback(finish_recovery)
    await asyncio.shield(task)


async def cleanup_probe_client(
    client: BleakClient,
    *,
    slot: ObserverSlot | None,
    generation: int,
    notify_characteristic: BleakGATTCharacteristic | None,
    notify_started: bool,
    release_state: TransportReleaseState,
    timeout: float,
    track_task: Callable[[asyncio.Task[Any]], None],
) -> ProbeCleanupOutcome:
    """Stop notifications and confirm transport release within bounded stages.

    Each cleanup operation receives its own timeout. A timed-out operation is
    cancelled and retained while it is still running so another connection
    cannot race it. Its eventual exception is always retrieved.
    """
    pending_tasks: list[asyncio.Task[Any]] = []
    if client.is_connected and notify_started and notify_characteristic is not None:
        stop_notify = getattr(client, "stop_notify", None)
        if callable(stop_notify):
            stop_error, pending = await _bounded_cleanup_call(
                stop_notify(notify_characteristic),
                timeout=timeout,
                track_task=track_task,
            )
            if pending is not None:
                pending_tasks.append(pending)
            if stop_error is None:
                _emit(slot, "probe_record", "probe_notify_stopped", generation)
            else:
                _emit(
                    slot,
                    "probe_record",
                    "probe_notify_stop_failed",
                    generation,
                    reason_category=type(stop_error).__name__,
                )
                _LOGGER.debug(
                    "Probe notification cleanup failed (%s)",
                    type(stop_error).__name__,
                )

    disconnect_error: BaseException | None = None
    release_confirmed = False
    if not pending_tasks:
        _emit(
            slot,
            "probe_record",
            "probe_disconnect_attempted",
            generation,
            reason_category="probe_cleanup",
        )
        disconnect_error, pending, release_confirmed = await disconnect_probe_client(
            client,
            release_state,
            timeout=timeout,
            track_task=track_task,
        )
        if pending is not None:
            pending_tasks.append(pending)
        if disconnect_error is not None:
            _LOGGER.debug(
                "Probe disconnect did not complete (%s)",
                type(disconnect_error).__name__,
            )

    pending_tasks = [task for task in pending_tasks if not task.done()]
    released = release_confirmed and not pending_tasks
    if released:
        _emit(
            slot,
            "connection",
            "disconnected",
            generation,
            stage="probe_cleanup",
        )
    if released and not pending_tasks:
        return ProbeCleanupOutcome(error=None)

    if pending_tasks:
        reason = "cleanup_task_pending"
    elif client.is_connected:
        reason = "still_connected"
    else:
        reason = "release_unconfirmed"
    _emit(
        slot,
        "probe_record",
        "probe_disconnect_unconfirmed",
        generation,
        reason_category=reason,
    )
    _emit(
        slot,
        "probe_record",
        "probe_disconnect_failed",
        generation,
        reason_category=reason,
    )
    error = ProbeTransportOwnershipError(
        "A previous Bluetooth probe could not confirm that its connection was "
        "released. Check that the Bluetooth adapter or proxy is available and "
        "try again. If the error persists, restart Home Assistant."
    )
    return ProbeCleanupOutcome(error=error, pending_tasks=tuple(pending_tasks))
