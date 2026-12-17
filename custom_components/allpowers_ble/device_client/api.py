"""HA-independent device client api for the device state owner."""

from __future__ import annotations
from collections.abc import Callable
from typing import Any
from .models import AllpowersSnapshot
from .options import ConnectionOptions
from ..protocol import encode_status_request
from .models import NotConnectedError
from .reconnect import observe_retry_route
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
    route = owner._connected_route
    if (
        not owner.is_connected
        or route is None
        or route[0] != owner._active_session_generation
    ):
        return "unverified"
    return route[1].observed_route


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


async def async_request_status(
    owner: AllpowersDeviceClient,
    *,
    expected_session_generation: int | None = None,
    _maintenance_poll_id: int | None = None,
) -> None:
    """Request a fresh status notification."""
    async with owner._operation_lock:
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
    expected_session_generation: int | None = None,
) -> None:
    """Disconnect now so the connection loop can establish a fresh route."""
    if expected_session_generation is None:
        owner._last_error = reason
        if owner._disconnect_reason_category is None:
            owner._disconnect_reason_category = {
                "Telemetry watchdog expired": "telemetry_watchdog",
                "Transport watchdog expired": "transport_watchdog",
                "Settings confirmation unavailable; renewing BLE session": (
                    "settings_recovery"
                ),
            }.get(reason, "manual")
        owner._request_disconnect(owner._retry_route_generation)
        owner._wake_maintenance_loop()
        await owner._disconnect_client()
    else:
        await owner._disconnect_client(
            expected_session_generation=expected_session_generation,
            reconnect_reason=reason,
        )


class DeviceClientPublicAPI:
    """Expose the device client operations and snapshots to its consumer."""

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
        expected_session_generation: int | None = None,
    ) -> None:
        return await async_reconnect(
            self, reason, expected_session_generation=expected_session_generation
        )
