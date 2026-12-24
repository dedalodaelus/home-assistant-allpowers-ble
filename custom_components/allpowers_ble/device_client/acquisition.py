"""Status acquisition modes and functional health evidence."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .constants import _LOGGER
from .model_support import identify_model
from .decisions.session import telemetry_is_fresh
from ..protocol import status_satisfies_output_contract

if TYPE_CHECKING:
    from .core import AllpowersDeviceClient


def uses_passive_status(owner: AllpowersDeviceClient) -> bool:
    """Return whether the strongest available model identity uses pushed status."""
    identity = (
        owner._pending_model_identity
        if owner._identity_conflicted and owner._pending_model_identity
        else owner._device_identity
        or owner._pending_model_identity
        or owner._advertised_name
    )
    return identify_model(identity).passive_telemetry


def has_passive_identity_evidence(owner: AllpowersDeviceClient) -> bool:
    """Require a passive identity and compatible fresh status in this session."""
    identity = owner._pending_model_identity or owner._device_identity
    if not identity:
        return False
    support = identify_model(identity)
    return (
        support.passive_telemetry
        and telemetry_is_fresh(
            owner._status_monotonic,
            now=owner._loop_time(),
            stale_timeout=owner._options.stale_timeout,
        )
        and status_satisfies_output_contract(support.profile, owner._status)
    )


def arm_runtime_status_poll(
    owner: AllpowersDeviceClient, poll_id: int, generation: int | None
) -> None:
    """Bind functional-health evidence to a poll at the locked write boundary."""
    owner._runtime_status_poll_id = poll_id
    owner._runtime_status_poll_generation = generation
    owner._runtime_status_poll_write_completed_id = None
    owner._runtime_status_poll_response_id = None
    owner._runtime_status_poll_cycle_completed_id = None


def clear_runtime_status_poll(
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


def record_functional_health(
    owner: AllpowersDeviceClient, generation: int | None
) -> None:
    """Record current-session functional recovery from valid status evidence."""
    if (
        generation is None
        or generation != owner._active_session_generation
        or owner._runtime_failure_reason is not None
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
    owner._functional_health_event.set()
    _LOGGER.info("ALLPOWERS BLE runtime passed functional maintenance check")
    owner._emit_update()


def mark_functionally_healthy(
    owner: AllpowersDeviceClient,
    generation: int | None,
    poll_id: int | None,
) -> None:
    """Record a complete maintenance poll/response on a healthy live runtime."""
    if (
        generation is None
        or poll_id is None
        or poll_id != owner._runtime_status_poll_id
        or generation != owner._runtime_status_poll_generation
        or poll_id != owner._runtime_status_poll_write_completed_id
        or poll_id != owner._runtime_status_poll_response_id
        or poll_id != owner._runtime_status_poll_cycle_completed_id
    ):
        return
    record_functional_health(owner, generation)
    clear_runtime_status_poll(owner, poll_id)


def record_passive_maintenance_cycle(owner: AllpowersDeviceClient) -> None:
    """Require a later spontaneous notification before recording health."""
    generation = owner._active_session_generation
    if (
        generation is None
        or not uses_passive_status(owner)
        or owner._status is None
        or not telemetry_is_fresh(
            owner._status_monotonic,
            now=owner._loop_time(),
            stale_timeout=owner._options.stale_timeout,
        )
    ):
        owner._passive_health_marker = None
        return

    count = owner._session_status_notification_count
    marker = owner._passive_health_marker
    if marker is None or marker[0] != generation:
        owner._passive_health_marker = (generation, count)
        return
    if count > marker[1]:
        record_functional_health(owner, generation)
        owner._passive_health_marker = (generation, count)
