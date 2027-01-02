"""HA-independent device client api for the device state owner."""

from __future__ import annotations
from collections.abc import Callable
from typing import Any
from .decisions.session import freshness_state
from .models import (
    AllpowersSnapshot,
    DisconnectReason,
    ConnectedRoute,
    DiagnosticReading,
    DiagnosticRecovery,
    DiagnosticRoute,
    DiagnosticSession,
    DiagnosticSummary,
    DiagnosticTelemetry,
    CommandReadiness,
    NotConnectedError,
)
from .readiness import command_readiness as _command_readiness
from .readiness import command_readiness_values
from .options import ConnectionOptions
from ..protocol import StateUnavailableError, encode_status_request
from .reconnect import observe_retry_route
from . import acquisition
from . import transport_release
from .confirmation import ConfirmedOutcome, async_execute_confirmed
from .model_support import ModelFeature
from ..protocol import WorkMode
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import AllpowersDeviceClient


def options(owner: AllpowersDeviceClient) -> ConnectionOptions:
    """Return current runtime options."""
    return owner._options


def active_session_generation(owner: AllpowersDeviceClient) -> int | None:
    """Return the current connection generation for scoped HIL evidence."""
    return owner._active_session_generation


def observed_route(owner: AllpowersDeviceClient) -> str:
    """Return the route verified for the currently active GATT session."""
    route = _current_connected_route(owner, transport_connected=owner.is_connected)
    return route.observed_route if route is not None else "unverified"


def _current_connected_route(
    owner: AllpowersDeviceClient, *, transport_connected: bool
) -> ConnectedRoute | None:
    route = owner._connected_route
    if (
        not transport_connected
        or owner._active_session_generation is None
        or route is None
        or route[0] != owner._active_session_generation
    ):
        return None
    return route[1]


def session_status_notification_count(owner: AllpowersDeviceClient) -> int | None:
    """Return accepted status notifications in the active GATT session."""
    if owner._active_session_generation is None:
        return None
    return owner._session_status_notification_count


def is_connected(owner: AllpowersDeviceClient) -> bool:
    """Return whether a live GATT session is available."""
    return bool(
        owner._connected
        and not owner._disconnect_event.is_set()
        and owner._client is not None
        and owner._client.is_connected
    )


def has_current_session_readiness(owner: AllpowersDeviceClient) -> bool:
    """Return whether the live session has authoritative status telemetry."""
    return bool(
        is_connected(owner)
        and owner._active_session_generation is not None
        and owner._ready_event.is_set()
        and owner._status_monotonic is not None
    )


def has_pending_transaction(owner: AllpowersDeviceClient) -> bool:
    """Return whether any control transaction still awaits a safe outcome."""
    return (
        owner._pending_output_transaction is not None
        or owner._pending_settings_transaction is not None
        or owner._output_blocked_until_version is not None
        or owner._settings_blocked_until_version is not None
    )


def runtime_failure_reason(owner: AllpowersDeviceClient) -> str | None:
    """Return the actionable terminal failure, if runtime recovery stopped."""
    return owner._runtime_failure_reason


def functional_recovery_count(owner: AllpowersDeviceClient) -> int:
    """Return full functional maintenance checks completed by this client."""
    return owner._functional_recovery_count


def _revoke_hil_grants(owner: AllpowersDeviceClient) -> None:
    """Invalidate adapter-owned ephemeral grants on identity changes."""
    owner._hil_grant_revoker()


def advertised_name(owner: AllpowersDeviceClient) -> str:
    """Return the most recent advertisement name."""
    return owner._advertised_name


def set_update_callback(
    owner: AllpowersDeviceClient, callback: Callable[[], None] | None
) -> None:
    """Register the coordinator callback invoked for every state change."""
    owner._update_callback = callback


def update_advertisement(owner: AllpowersDeviceClient, service_info: Any) -> None:
    """Consume a Home Assistant Bluetooth advertisement callback."""
    owner._advertisement_generation += 1
    observe_retry_route(
        owner,
        owner._fresh_ble_device(),
        allow_early_retry=True,
    )

    changed = False
    observed_name = str(service_info.name or "").strip()
    name = str(service_info.name or owner._advertised_name)
    rssi = int(service_info.rssi) if service_info.rssi is not None else None
    if name != owner._advertised_name:
        owner._advertised_name = name
        changed = True
    if observed_name and owner._observe_model_identity(observed_name):
        changed = True
    if rssi != owner._rssi:
        owner._rssi = rssi
        if owner._should_publish_rssi(rssi):
            changed = True
    if changed:
        owner._emit_update()


async def async_apply_options(
    owner: AllpowersDeviceClient, options: ConnectionOptions
) -> None:
    """Apply validated options without tearing down the connection."""
    keepalive_was_enabled = owner._options.settings_keepalive
    owner._options = options
    if options.settings_keepalive and not keepalive_was_enabled:
        owner._initial_settings_keepalive_pending = True
        owner._last_settings_keepalive_attempt_monotonic = None
        owner._settings_keepalive_retry_not_before_monotonic = None
    elif not options.settings_keepalive:
        owner._initial_settings_keepalive_pending = False
        owner._last_settings_keepalive_attempt_monotonic = None
        owner._settings_keepalive_retry_not_before_monotonic = None
    owner._reported_freshness = owner._freshness(owner._loop_time())
    owner._wake_maintenance_loop()
    owner._emit_update()


def snapshot(owner: AllpowersDeviceClient) -> AllpowersSnapshot:
    """Return one immutable snapshot for coordinator consumers."""
    return AllpowersSnapshot(
        connected=owner._connected,
        status=owner._status,
        settings=owner._settings,
        status_monotonic=owner._status_monotonic,
        settings_monotonic=owner._settings_monotonic,
        last_packet_monotonic=owner._last_packet_monotonic,
        rssi=owner._rssi,
        advertised_name=owner._advertised_name,
        model_identity=owner._device_identity,
        last_connected_at=owner._last_connected_at,
        last_disconnected_at=owner._last_disconnected_at,
        last_packet_at=owner._last_packet_at,
        last_error=owner._last_error,
        statistics=owner._statistics,
        session_hardware_version=(
            owner._session_hardware_revision[0]
            if owner._session_hardware_revision
            else None
        ),
        session_raw_hardware_version=(
            owner._session_hardware_revision[1]
            if owner._session_hardware_revision
            else None
        ),
        identity_conflicted=owner._identity_conflicted,
        connection_failure=owner._connection_failure,
    )


def diagnostic_summary(owner: AllpowersDeviceClient) -> DiagnosticSummary:
    """Sample diagnostics synchronously without expiring or advancing runtime state."""
    now = owner._loop_time()
    generation = owner.active_session_generation
    transport_connected = owner.is_connected
    active = transport_connected and generation is not None
    route = _current_connected_route(owner, transport_connected=transport_connected)
    status_fresh, settings_fresh = freshness_state(
        connected=active,
        status_monotonic=owner._status_monotonic,
        settings_monotonic=owner._settings_monotonic,
        now=now,
        stale_timeout=owner.options.stale_timeout,
        settings_stale_timeout=owner.options.settings_stale_timeout,
    )
    return DiagnosticSummary(
        sampled_monotonic=now,
        session=DiagnosticSession(
            generation,
            owner._connected,
            transport_connected,
            owner.session_status_notification_count,
        ),
        route=_diagnostic_route(route, transport_connected=transport_connected),
        telemetry=DiagnosticTelemetry(
            status=_diagnostic_reading(
                owner._status is not None,
                owner._status_monotonic,
                active,
                status_fresh,
                now,
            ),
            settings=_diagnostic_reading(
                owner._settings is not None,
                owner._settings_monotonic,
                active,
                settings_fresh,
                now,
            ),
        ),
        pending_operation=owner.has_pending_transaction,
        recovery=DiagnosticRecovery(
            runtime_recovery_in_progress=owner._runtime_recovery_in_progress,
            terminal_failure=owner.runtime_failure_reason is not None,
            functional_recovery_count=owner.functional_recovery_count,
            transport_release_pending=any(
                state.retrying for state in owner._transport_release_states.values()
            ),
            transport_retained=owner._active_session_generation is None
            and (bool(owner._transport_release_states) or owner._client is not None),
            functionally_healthy_this_session=(
                active and owner._functional_health_generation == generation
            ),
        ),
        command_readiness=command_readiness_values(owner, now=now),
    )


def _diagnostic_route(
    route: ConnectedRoute | None, *, transport_connected: bool
) -> DiagnosticRoute:
    if route is None:
        return DiagnosticRoute(state="unverified" if transport_connected else "none")
    return DiagnosticRoute(
        state="unverified" if route.observed_route == "unverified" else "verified",
        observed_route=route.observed_route,
        backend_kind=route.backend_kind,
        evidence=route.evidence,
    )


def _diagnostic_reading(
    present: bool, timestamp: float | None, active: bool, fresh: bool, now: float
) -> DiagnosticReading:
    if not present:
        return DiagnosticReading()
    age_s = None if timestamp is None else round(max(0.0, now - timestamp), 1)
    if not active or timestamp is None:
        return DiagnosticReading("historical", age_s)
    return DiagnosticReading(
        "current_session_fresh" if fresh else "current_session_stale", age_s
    )


async def async_request_status(
    owner: AllpowersDeviceClient,
    *,
    expected_session_generation: int | None = None,
    _maintenance_poll_id: int | None = None,
) -> None:
    """Request a fresh status notification."""
    async with owner._operation_lock:
        if acquisition.uses_passive_status(owner):
            raise StateUnavailableError(
                "Unsupported status request for passive telemetry profile",
                reason="unsupported_capability",
            )
        if expected_session_generation is not None and (
            not owner._connected
            or owner._active_session_generation != expected_session_generation
        ):
            raise NotConnectedError("BLE session changed before status request")
        if _maintenance_poll_id is not None:
            owner._arm_runtime_status_poll(
                _maintenance_poll_id,
                owner._active_session_generation,
            )
        observation_id = (
            owner._observer.transaction_id() if owner._observer is not None else None
        )
        await owner._write_frame_unlocked(
            encode_status_request(), observation_id=observation_id
        )
        owner._last_status_request_monotonic = owner._loop_time()
        if _maintenance_poll_id is not None:
            if owner._runtime_status_poll_id == _maintenance_poll_id:
                owner._runtime_status_poll_write_completed_id = _maintenance_poll_id
                owner._mark_functionally_healthy(
                    owner._active_session_generation,
                    _maintenance_poll_id,
                )


async def async_reconnect(
    owner: AllpowersDeviceClient,
    reason: str = "Manual reconnect",
    *,
    category: DisconnectReason = "manual",
    expected_session_generation: int | None = None,
) -> None:
    """Disconnect now so the connection loop can establish a fresh route."""
    if expected_session_generation is None:
        owner._last_error = reason
        if owner._disconnect_reason_category is None:
            owner._disconnect_reason_category = category
        owner._request_disconnect(owner._retry_route_generation)
        owner._wake_maintenance_loop()
        try:
            await owner._disconnect_client()
        except Exception:
            connection_task = owner._connection_task
            if not (
                connection_task is not None
                and not connection_task.done()
                and transport_release.uncertain_release_is_retryable(owner)
            ):
                raise
    else:
        try:
            await owner._disconnect_client(
                expected_session_generation=expected_session_generation,
                reconnect_reason=reason,
                reconnect_category=category,
            )
        except Exception:
            connection_task = owner._connection_task
            if not (
                connection_task is not None
                and not connection_task.done()
                and transport_release.uncertain_release_is_retryable(owner)
            ):
                raise


class DeviceClientPublicAPI:
    """Expose the device client operations and snapshots to its consumer."""

    _write_authority_revoked = False

    async def async_execute_confirmed(
        self: Any, feature: ModelFeature, value: bool | WorkMode | int
    ) -> ConfirmedOutcome:
        """Execute a supported control and await validated telemetry."""
        return await async_execute_confirmed(self, feature, value)

    @property
    def write_authority_revoked(self: Any) -> bool:
        """Return whether this runtime has permanently lost write authority."""
        return self._write_authority_revoked

    def revoke_write_authority(self: Any) -> None:
        """Permanently revoke writes for this runtime and publish availability."""
        if self._write_authority_revoked:
            return
        self._write_authority_revoked = True
        self._emit_update()

    @property
    def options(self: Any) -> ConnectionOptions:
        return options(self)

    @property
    def active_session_generation(self: Any) -> int | None:
        return active_session_generation(self)

    @property
    def observed_route(self: Any) -> str:
        return observed_route(self)

    @property
    def session_status_notification_count(self: Any) -> int | None:
        return session_status_notification_count(self)

    @property
    def is_connected(self: Any) -> bool:
        return is_connected(self)

    @property
    def has_pending_transaction(self: Any) -> bool:
        return has_pending_transaction(self)

    @property
    def runtime_failure_reason(self: Any) -> str | None:
        return runtime_failure_reason(self)

    @property
    def functional_recovery_count(self: Any) -> int:
        return functional_recovery_count(self)

    def _revoke_hil_grants(self: Any) -> None:
        return _revoke_hil_grants(self)

    @property
    def advertised_name(self: Any) -> str:
        return advertised_name(self)

    def set_update_callback(self: Any, callback: Callable[[], None] | None) -> None:
        return set_update_callback(self, callback)

    def update_advertisement(self: Any, service_info: Any) -> None:
        return update_advertisement(self, service_info)

    async def async_apply_options(self: Any, options: ConnectionOptions) -> None:
        return await async_apply_options(self, options)

    def snapshot(self: Any) -> AllpowersSnapshot:
        return snapshot(self)

    def diagnostic_summary(self: Any) -> DiagnosticSummary:
        return diagnostic_summary(self)

    def command_readiness(self: Any, control: str) -> CommandReadiness:
        """Return a side-effect-free readiness sample for one public control."""
        return _command_readiness(self, control)

    async def async_request_status(
        self: Any,
        *,
        expected_session_generation: int | None = None,
        _maintenance_poll_id: int | None = None,
    ) -> None:
        return await async_request_status(
            self,
            expected_session_generation=expected_session_generation,
            _maintenance_poll_id=_maintenance_poll_id,
        )

    async def async_reconnect(
        self: Any,
        reason: str = "Manual reconnect",
        *,
        category: DisconnectReason = "manual",
        expected_session_generation: int | None = None,
    ) -> None:
        return await async_reconnect(
            self,
            reason,
            category=category,
            expected_session_generation=expected_session_generation,
        )
