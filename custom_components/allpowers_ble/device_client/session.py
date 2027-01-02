"""HA-independent device client session for the device state owner."""

from __future__ import annotations
from dataclasses import replace
from bleak.backends.device import BLEDevice
from .utils import _utcnow
from .models import DisconnectReason
from .decisions.transactions import TransactionEnd
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import AllpowersDeviceClient


def _invalidate_runtime_session(owner: AllpowersDeviceClient) -> None:
    """Revoke session-derived authority before waiting for cleanup locks."""
    owner._revoke_hil_grants()
    owner._report_pending_observations(disconnected=True)
    if owner._connected:
        owner._record_disconnected_session(
            owner._active_session_generation,
            owner._disconnect_reason_category or "unsolicited_disconnect",
        )
    owner._active_session_generation = None
    owner._connected_route = None
    owner._ready_event.clear()
    owner._readiness_changed_event.set()
    owner._hil_status_event.set()
    owner._connected = False
    owner._connected_monotonic = None
    owner._session_hardware_revision = None
    owner._status_monotonic = None
    owner._settings_monotonic = None
    owner._last_packet_monotonic = None
    owner._last_status_request_monotonic = None
    owner._status_poll_retry_not_before_monotonic = None
    owner._last_settings_keepalive_attempt_monotonic = None
    owner._settings_keepalive_retry_not_before_monotonic = None
    owner._write_characteristic = None
    _drop_session_transactions(owner)
    owner._output_blocked_until_version = None
    owner._settings_blocked_until_version = None
    owner._reported_freshness = (False, False)
    owner._clear_runtime_status_poll()
    owner._request_disconnect(owner._retry_route_generation)
    owner._wake_maintenance_loop()


def _drop_session_transactions(owner: AllpowersDeviceClient) -> None:
    """Finish pending callers before discarding session-scoped transactions."""
    for transaction in (
        owner._pending_output_transaction,
        owner._pending_settings_transaction,
    ):
        if transaction is not None and transaction.listener is not None:
            transaction.listener.finished(TransactionEnd.SESSION_ENDED)
    owner._pending_output_transaction = None
    owner._pending_settings_transaction = None


def _record_disconnected_session(
    owner: AllpowersDeviceClient,
    generation: int | None,
    cause: DisconnectReason,
) -> None:
    """Record logical session termination, separately from transport release."""
    if owner._observer is not None:
        owner._observer.emit(
            "connection",
            "disconnected",
            generation,
            stage=cause,
        )
    owner._last_disconnected_at = _utcnow()
    owner._statistics = replace(
        owner._statistics,
        disconnects=owner._statistics.disconnects + 1,
    )


def _fresh_ble_device(owner: AllpowersDeviceClient) -> BLEDevice | None:
    """Return a device selected by the injected transport adapter."""
    return owner._device_provider(owner.address)
