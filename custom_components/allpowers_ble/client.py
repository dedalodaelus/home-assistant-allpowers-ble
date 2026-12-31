"""Home Assistant Bluetooth adapter for the independent device-client core."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from random import Random
from typing import Any

import bleak_retry_connector as brc
from bleak import BleakClient
from bleak.backends.device import BLEDevice
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS, establish_connection
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from .const import (
    COMMAND_REFRESH_DELAY,
    CONNECTION_ATTEMPTS,
    DOMAIN,
    NOTIFY_UUID,
    SERVICE_UUID,
    WRITE_TIMEOUT,
    WRITE_UUID,
)
from .device_client.core import AllpowersDeviceClient
from .device_client import connection as _connection
from .device_client.decisions.transactions import (
    PendingOutputTransaction,
    PendingSettingsTransaction,
    TransactionPhase,
)
from .device_client.gatt import _required_characteristics, _write_with_response
from .device_client.model_support import (
    ModelFeature,
    ModelSupport,
    PhysicalPresence,
    model_feature_capability,
)
from .device_client.models import (
    AllpowersClientError,
    CandidatePolicy,
    ConnectedRoute,
    DeviceNotFoundError,
    NotConnectedError,
    ProbeTransportBusyError,
    ProbeConnectionTimeoutError,
    ProbeGattValidationError,
    ProbeNotificationSetupError,
    ProbeResult,
    ProbeStatusTimeoutError,
    ProbeTransportOwnershipError,
    RuntimeTaskFailureError,
    UnsupportedDeviceError,
)
from .device_client.observer import ClientObserver
from .device_client.options import ConnectionOptions
from .device_client.probe_cleanup import recover_probe_transport
from .device_client.transport_release import TransportReleaseState
from .device_client.probe import probe_device
from .device_client.setup import RuntimeSetupDeadline
from .device_client.utils import _utcnow
from .protocol import (
    DeviceNameData,
    NotificationStreamDecoder,
    SettingsData,
    StateUnavailableError,
    StatusData,
    WorkMode,
    encode_output_control,
    encode_settings_control,
    encode_status_request,
    settings_write_validation_errors,
    status_write_validation_errors,
    updated_settings,
)
from .route_attribution import connected_route

__all__ = (
    "AllpowersBLEClient",
    "AllpowersClientError",
    "BLEAK_RETRY_EXCEPTIONS",
    "COMMAND_REFRESH_DELAY",
    "CONNECTION_ATTEMPTS",
    "ConnectedRoute",
    "DeviceNameData",
    "DeviceNotFoundError",
    "ModelFeature",
    "ModelSupport",
    "NOTIFY_UUID",
    "NotConnectedError",
    "NotificationStreamDecoder",
    "PendingOutputTransaction",
    "PendingSettingsTransaction",
    "PhysicalPresence",
    "ProbeConnectionTimeoutError",
    "ProbeGattValidationError",
    "ProbeNotificationSetupError",
    "ProbeResult",
    "ProbeStatusTimeoutError",
    "ProbeTransportOwnershipError",
    "Random",
    "RuntimeSetupDeadline",
    "RuntimeTaskFailureError",
    "SERVICE_UUID",
    "SettingsData",
    "StateUnavailableError",
    "StatusData",
    "TransactionPhase",
    "UnsupportedDeviceError",
    "WRITE_TIMEOUT",
    "WRITE_UUID",
    "WorkMode",
    "_required_characteristics",
    "_utcnow",
    "_write_with_response",
    "async_probe_device",
    "asyncio",
    "bluetooth",
    "brc",
    "connected_route",
    "encode_output_control",
    "encode_settings_control",
    "encode_status_request",
    "establish_connection",
    "model_feature_capability",
    "settings_write_validation_errors",
    "status_write_validation_errors",
    "updated_settings",
)

_PROBE_TRANSPORT_LEASES_KEY = f"{DOMAIN}_probe_transport_leases"


@dataclass(slots=True)
class _ProbeTransportLease:
    client: BleakClient | None = None
    pending_tasks: tuple[asyncio.Task[Any], ...] = ()
    owner_kind: str = "probe"
    acquisition_pending: bool = False
    unresolved: bool = False
    release_confirmed: bool = False
    release_state: TransportReleaseState | None = None


def _probe_transport_leases(
    hass: HomeAssistant, *, create: bool = False
) -> dict[str, _ProbeTransportLease]:
    """Return Home Assistant's retained temporary-probe transport owners."""
    leases = hass.data.get(_PROBE_TRANSPORT_LEASES_KEY)
    if leases is None:
        if not create:
            return {}
        leases = {}
        hass.data[_PROBE_TRANSPORT_LEASES_KEY] = leases
    if not isinstance(leases, dict):
        raise RuntimeError("Invalid temporary probe transport lease registry")
    return leases


def _ensure_probe_transport_available(hass: HomeAssistant, address: str) -> None:
    """Reject conflicting acquisition but distinguish a retained cleanup failure."""
    normalized_address = address.upper()
    leases = _probe_transport_leases(hass)
    lease = leases.get(normalized_address)
    if lease is None:
        return
    pending_tasks = tuple(task for task in lease.pending_tasks if not task.done())
    if (
        lease.unresolved
        and lease.release_confirmed
        and lease.client is not None
        and not lease.client.is_connected
        and not pending_tasks
    ):
        del leases[normalized_address]
        if not leases:
            hass.data.pop(_PROBE_TRANSPORT_LEASES_KEY, None)
        return
    if lease.unresolved:
        raise ProbeTransportOwnershipError(
            "A previous Bluetooth probe could not confirm that its connection was "
            "released. Check that the Bluetooth adapter or proxy is available and "
            "try again. If the error persists, restart Home Assistant."
        )
    raise ProbeTransportBusyError(
        f"A {lease.owner_kind} operation currently owns this Bluetooth address."
    )


def _retain_probe_transport(
    hass: HomeAssistant,
    address: str,
    reservation: _ProbeTransportLease,
    client: BleakClient,
    pending_tasks: tuple[asyncio.Task[Any], ...],
) -> None:
    """Update the active reservation without replacing another transport owner."""
    lease = _probe_transport_leases(hass).get(address.upper())
    if lease is not reservation or reservation.client not in (None, client):
        raise ProbeTransportOwnershipError(
            "The temporary Bluetooth transport reservation was replaced."
        )
    reservation.client = client
    reservation.pending_tasks = pending_tasks
    reservation.unresolved = True


def _track_probe_cleanup_task(
    reservation: _ProbeTransportLease,
    client: BleakClient,
    task: asyncio.Task[Any],
) -> None:
    """Publish teardown work synchronously before its first suspension."""
    if reservation.client not in (None, client):
        raise ProbeTransportOwnershipError(
            "The temporary Bluetooth transport reservation changed owners."
        )
    reservation.client = client
    reservation.pending_tasks = (*reservation.pending_tasks, task)


def _reserve_probe_transport(
    hass: HomeAssistant, address: str, *, owner_kind: str = "probe"
) -> _ProbeTransportLease:
    """Synchronously reserve a device address before the first transport await."""
    normalized_address = address.upper()
    _ensure_probe_transport_available(hass, normalized_address)
    reservation = _ProbeTransportLease(owner_kind=owner_kind)
    _probe_transport_leases(hass, create=True)[normalized_address] = reservation
    return reservation


async def _recover_probe_transport_if_possible(
    hass: HomeAssistant, address: str
) -> None:
    """Make one bounded release attempt for an idle unresolved probe lease."""
    lease = _probe_transport_leases(hass).get(address.upper())
    if lease is not None:
        await recover_probe_transport(lease, timeout=WRITE_TIMEOUT)


def _release_probe_transport_reservation(
    hass: HomeAssistant, address: str, reservation: _ProbeTransportLease
) -> bool:
    """Release only this reservation after its transport and cleanup tasks end."""
    normalized_address = address.upper()
    leases = _probe_transport_leases(hass)
    if leases.get(normalized_address) is not reservation:
        return False
    pending_tasks = tuple(task for task in reservation.pending_tasks if not task.done())
    if reservation.acquisition_pending:
        return False
    if reservation.owner_kind == "runtime" and not reservation.release_confirmed:
        return False
    if reservation.unresolved and not reservation.release_confirmed:
        return False
    if reservation.client is not None and reservation.client.is_connected:
        return False
    if pending_tasks:
        return False
    del leases[normalized_address]
    if not leases:
        hass.data.pop(_PROBE_TRANSPORT_LEASES_KEY, None)
    return True


class AllpowersBLEClient(AllpowersDeviceClient):
    """Adapt Home Assistant discovery and routing to the device-client core."""

    def __init__(
        self,
        *,
        hass: HomeAssistant,
        address: str,
        advertised_name: str,
        device_identity: str | None = None,
        identity_conflicted: bool = False,
        passive_hint: bool = False,
        passive_hint_callback: Callable[[bool], None] | None = None,
        model_identity_callback: Callable[[str], None] | None = None,
        identity_conflict_callback: Callable[[bool], None] | None = None,
        options: ConnectionOptions,
        config_entry_id: str | None = None,
    ) -> None:
        self._hass = hass
        self._config_entry_id = config_entry_id
        self._address = address.upper()

        def device_provider(candidate_address: str) -> BLEDevice | None:
            return bluetooth.async_ble_device_from_address(
                hass, candidate_address, connectable=True
            )

        def route_provider(client: object) -> ConnectedRoute:
            return connected_route(client)

        def revoke_hil_grants() -> None:
            if self._config_entry_id is None:
                return
            from .hil.write import KEY, GrantStore

            grants = self._hass.data.get(KEY)
            if isinstance(grants, GrantStore):
                grants.revoke_entry(self._config_entry_id)

        def hil_candidate_policy_provider() -> Mapping[
            tuple[str, str, str | None, ModelFeature], CandidatePolicy
        ]:
            from .hil.write import CANDIDATE_POLICIES

            return CANDIDATE_POLICIES

        self._runtime_transport_reservation: _ProbeTransportLease | None = None

        async def runtime_connector(*args: Any, **kwargs: Any) -> BleakClient:
            await _recover_probe_transport_if_possible(hass, self._address)
            reservation = _reserve_probe_transport(
                hass, self._address, owner_kind="runtime"
            )
            reservation.acquisition_pending = True
            self._runtime_transport_reservation = reservation
            try:
                client = await establish_connection(*args, **kwargs)
                reservation.client = client
                reservation.release_confirmed = False
                return client
            except BaseException:
                reservation.release_confirmed = True
                raise

        def setup_deadline_factory(*args: Any, **kwargs: Any) -> RuntimeSetupDeadline:
            return RuntimeSetupDeadline(*args, **kwargs)

        super().__init__(
            address=address,
            advertised_name=advertised_name,
            device_identity=device_identity,
            identity_conflicted=identity_conflicted,
            passive_hint=passive_hint,
            passive_hint_callback=passive_hint_callback,
            model_identity_callback=model_identity_callback,
            identity_conflict_callback=identity_conflict_callback,
            options=options,
            device_provider=device_provider,
            route_provider=route_provider,
            hil_candidate_policy_provider=hil_candidate_policy_provider,
            hil_grant_revoker=revoke_hil_grants,
            establish_connection_callback=runtime_connector,
            bleak_client_factory=lambda: brc.BleakClientWithServiceCache,
            connection_attempts=CONNECTION_ATTEMPTS,
            runtime_setup_deadline_factory=setup_deadline_factory,
            write_timeout=lambda: WRITE_TIMEOUT,
            command_refresh_delay=lambda: COMMAND_REFRESH_DELAY,
            random_factory=lambda seed: Random(seed),
            output_encoder=lambda **kwargs: encode_output_control(**kwargs),
            settings_encoder=lambda settings: encode_settings_control(settings),
            feature_capability=lambda support, feature: model_feature_capability(
                support, feature
            ),
            settings_validator=lambda profile, settings: (
                settings_write_validation_errors(profile, settings)
            ),
            status_validator=lambda profile, status: status_write_validation_errors(
                profile, status
            ),
        )

    def _release_runtime_transport_reservation(self) -> None:
        reservation = self._runtime_transport_reservation
        if (
            reservation is not None
            and reservation.release_confirmed
            and _release_probe_transport_reservation(
                self._hass, self._address, reservation
            )
        ):
            self._runtime_transport_reservation = None

    def _track_runtime_cleanup_task(
        self, reservation: _ProbeTransportLease, task: asyncio.Task[Any]
    ) -> None:
        if task in reservation.pending_tasks:
            return
        reservation.pending_tasks = (*reservation.pending_tasks, task)

        def finish_cleanup(completed: asyncio.Task[Any]) -> None:
            reservation.pending_tasks = tuple(
                pending
                for pending in reservation.pending_tasks
                if pending is not completed and not pending.done()
            )
            try:
                completed.result()
            except BaseException:
                reservation.unresolved = True
                reservation.release_confirmed = False
            else:
                if reservation.client is None or not reservation.client.is_connected:
                    reservation.unresolved = False
                    reservation.release_confirmed = True
                else:
                    reservation.unresolved = True
                    reservation.release_confirmed = False
            self._release_runtime_transport_reservation()

        task.add_done_callback(finish_cleanup)

    async def _connect_once(self) -> None:
        try:
            await super()._connect_once()
        finally:
            reservation = self._runtime_transport_reservation
            if reservation is not None:
                reservation.acquisition_pending = False
                self._release_runtime_transport_reservation()

    async def _cleanup_failed_connection(
        self,
        client: BleakClient,
        *,
        published: bool,
        session_generation: int | None = None,
    ) -> None:
        reservation = self._runtime_transport_reservation
        task = asyncio.current_task()
        if reservation is not None and task is not None:
            self._track_runtime_cleanup_task(reservation, task)
        await super()._cleanup_failed_connection(
            client, published=published, session_generation=session_generation
        )
        if (
            not published
            and reservation is not None
            and reservation.client is client
            and not client.is_connected
        ):
            reservation.client = None

    async def _disconnect_client(self, **kwargs: Any) -> None:
        reservation = self._runtime_transport_reservation
        if reservation is None:
            await super()._disconnect_client(**kwargs)
            return
        expected_generation = kwargs.get("expected_session_generation")
        if expected_generation is not None and (
            not self._connected
            or self._active_session_generation != expected_generation
        ):
            await super()._disconnect_client(**kwargs)
            return

        current_task = asyncio.current_task()
        pending_cleanup_tasks = tuple(
            task
            for task in reservation.pending_tasks
            if not task.done() and task is not current_task
        )
        client_before_disconnect = self._client
        base_disconnect = super()._disconnect_client

        async def disconnect_runtime_owner() -> None:
            await base_disconnect(**kwargs)
            if pending_cleanup_tasks:
                cleanup_results = await asyncio.gather(
                    *pending_cleanup_tasks, return_exceptions=True
                )
                unreleased = reservation.client
                if (
                    unreleased is not None
                    and id(unreleased) in self._transport_release_states
                ):
                    for result in cleanup_results:
                        if isinstance(result, BaseException):
                            raise result
            if pending_cleanup_tasks:
                return
            if (
                reservation.acquisition_pending
                and self._client is not reservation.client
            ):
                return
            if self._runtime_transport_reservation is not reservation:
                return
            runtime_client = reservation.client
            if runtime_client is not None and (
                client_before_disconnect is not runtime_client
                or self._client is runtime_client
            ):
                cancelled, disconnect_error = await _connection._disconnect_transport(
                    self, runtime_client, self._write_timeout()
                )
                if disconnect_error is not None:
                    if self._client is None:
                        self._client = runtime_client
                    raise disconnect_error
                self._transport_release_states.pop(id(runtime_client), None)
                if reservation.client is runtime_client:
                    reservation.client = None
                if cancelled:
                    raise asyncio.CancelledError

        cleanup_task = asyncio.create_task(disconnect_runtime_owner())
        self._track_runtime_cleanup_task(reservation, cleanup_task)
        await asyncio.shield(cleanup_task)


async def async_probe_device(
    hass: HomeAssistant,
    *,
    address: str,
    advertised_name: str,
    known_passive: bool = False,
    timeout: float,
    observer: ClientObserver | None = None,
) -> ProbeResult:
    """Probe a station through HA routing without persisting config-flow state."""

    normalized_address = address.upper()
    await _recover_probe_transport_if_possible(hass, normalized_address)
    reservation = _reserve_probe_transport(hass, normalized_address)

    async def probe_connector(*args: Any, **kwargs: Any) -> BleakClient:
        client = await establish_connection(*args, **kwargs)
        reservation.client = client
        return client

    try:
        return await probe_device(
            address=normalized_address,
            advertised_name=advertised_name,
            known_passive=known_passive,
            timeout=timeout,
            observer=observer,
            device_provider=lambda candidate_address: (
                bluetooth.async_ble_device_from_address(
                    hass, candidate_address, connectable=True
                )
            ),
            route_provider=lambda client: connected_route(client),
            establish=probe_connector,
            connection_attempts=CONNECTION_ATTEMPTS,
            write_timeout=WRITE_TIMEOUT,
            get_characteristics=lambda client: _required_characteristics(client),
            select_write_mode=lambda characteristic: _write_with_response(
                characteristic
            ),
            status_request_encoder=lambda: encode_status_request(),
            retain_unresolved_transport=lambda client, pending: _retain_probe_transport(
                hass, normalized_address, reservation, client, pending
            ),
            register_cleanup_task=lambda client, task: _track_probe_cleanup_task(
                reservation, client, task
            ),
            release_state_provider=lambda client: _probe_release_state(
                reservation, client
            ),
        )
    finally:
        _release_probe_transport_reservation(hass, normalized_address, reservation)


def _probe_release_state(
    reservation: _ProbeTransportLease, client: BleakClient
) -> TransportReleaseState:
    """Keep the client's first-release evidence in its owning lease."""
    state = reservation.release_state
    if state is None or state.client is not client:
        state = TransportReleaseState(client)
        reservation.release_state = state
    return state
