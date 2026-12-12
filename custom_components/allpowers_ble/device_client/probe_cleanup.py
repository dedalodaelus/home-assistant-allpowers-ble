"""Bounded temporary-probe cleanup and transport-release verification."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic

from .constants import _LOGGER
from .models import ProbeTransportOwnershipError
from .observer import ObserverSlot


@dataclass(frozen=True, slots=True)
class ProbeCleanupOutcome:
    error: BaseException | None
    pending_tasks: tuple[asyncio.Task[Any], ...] = ()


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


async def cleanup_probe_client(
    client: BleakClient,
    *,
    slot: ObserverSlot | None,
    generation: int,
    notify_characteristic: BleakGATTCharacteristic | None,
    notify_started: bool,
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
    if not pending_tasks:
        _emit(
            slot,
            "probe_record",
            "probe_disconnect_attempted",
            generation,
            reason_category="probe_cleanup",
        )
        disconnect_error, pending = await _bounded_cleanup_call(
            client.disconnect(), timeout=timeout, track_task=track_task
        )
        if pending is not None:
            pending_tasks.append(pending)
        if disconnect_error is not None:
            _LOGGER.debug(
                "Probe disconnect did not complete (%s)",
                type(disconnect_error).__name__,
            )

    released = disconnect_error is None and not client.is_connected
    pending_tasks = [task for task in pending_tasks if not task.done()]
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

    reason = "cleanup_task_pending" if pending_tasks else "still_connected"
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
        "The temporary Bluetooth transport could not be confirmed as released; "
        "restart Home Assistant before retrying setup."
    )
    return ProbeCleanupOutcome(error=error, pending_tasks=tuple(pending_tasks))
