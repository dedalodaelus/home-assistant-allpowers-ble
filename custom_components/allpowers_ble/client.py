"""Active BLE transport for ALLPOWERS devices through Home Assistant Bluetooth."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum, auto
import logging
from random import Random
from time import monotonic
from typing import Any

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
import bleak_retry_connector as brc
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS, establish_connection

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from .const import (
    COMMAND_REFRESH_DELAY,
    CONNECTION_ATTEMPTS,
    NOTIFY_UUID,
    SERVICE_UUID,
    WRITE_TIMEOUT,
    WRITE_UUID,
)
from .client_observer import ClientObserver, ObserverSlot, TransactionObservation
from .route_attribution import ConnectedRoute, connected_route
from .runtime_setup import RuntimeSetupDeadline, check_setup_deadline
from .runtime_setup import make_notify_handler, session_matches
from .model_support import (
    ModelFeature,
    ModelSupport,
    canonical_model_identity,
    has_specific_model_identity,
    identify_model,
    model_feature_capability,
    PhysicalPresence,
    resolve_runtime_model_support,
)
from .models import AllpowersSnapshot, ConnectionStatistics
from .options import ConnectionOptions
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

_LOGGER = logging.getLogger(__name__)

_RECONNECT_JITTER_RATIO = 0.15
_RSSI_UPDATE_MIN_DELTA = 3
_RSSI_UPDATE_MAX_INTERVAL = 30.0
_SETTINGS_KEEPALIVE_RETRY_MAX_DELAY = 30.0
_UNEXPECTED_TASK_RECOVERY_LIMIT = 3
_UNEXPECTED_TASK_RECOVERY_MAX_DELAY = 8.0


class AllpowersClientError(RuntimeError):
    """Base transport exception."""


class DeviceNotFoundError(AllpowersClientError):
    """Raised when Home Assistant has no connectable route to the address."""


class UnsupportedDeviceError(AllpowersClientError):
    """Raised when the advertised device does not expose the expected GATT API."""


class ProbeConnectionTimeoutError(AllpowersClientError, TimeoutError):
    """Raised when probe connection setup exceeds the configured deadline."""


class ProbeStatusTimeoutError(AllpowersClientError, TimeoutError):
    """Raised when probe status telemetry is not received before the deadline."""


class ProbeGattValidationError(AllpowersClientError):
    """Raised when probe GATT validation fails for a connectable device."""


class ProbeNotificationSetupError(AllpowersClientError):
    """Raised when probe notification subscription cannot be established."""


class NotConnectedError(AllpowersClientError):
    """Raised when a command is attempted without an active GATT connection."""


class RuntimeTaskFailureError(AllpowersClientError):
    """Raised when bounded runtime recovery stops before initial readiness."""


class TransactionPhase(Enum):
    """Separate transport submission from observed device-state convergence."""

    SENDING = auto()
    AWAITING_CONFIRMATION = auto()
    CONFIRMED = auto()


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Result of a non-persistent config-flow probe."""

    status: StatusData
    settings: SettingsData | None
    model_support: ModelSupport


@dataclass(frozen=True, slots=True)
class PendingOutputTransaction:
    """Requested outputs, never a confirmed snapshot or a dependent write base."""

    session_generation: int
    source_version: int
    target_dc: bool
    target_ac: bool
    target_light: bool
    sent_monotonic: float
    confirm_deadline_monotonic: float
    phase: TransactionPhase = TransactionPhase.AWAITING_CONFIRMATION
    observation_id: str | None = None


@dataclass(frozen=True, slots=True)
class PendingSettingsTransaction:
    """Requested settings, never a confirmed snapshot or a keepalive payload."""

    session_generation: int
    source_version: int
    target: SettingsData
    sent_monotonic: float
    confirm_deadline_monotonic: float
    phase: TransactionPhase = TransactionPhase.AWAITING_CONFIRMATION
    observation_id: str | None = None


class AllpowersBLEClient:
    """Maintain one active connection and serialize safe protocol commands."""

    def __init__(
        self,
        *,
        hass: HomeAssistant,
        address: str,
        advertised_name: str,
        device_identity: str | None = None,
        identity_conflicted: bool = False,
        model_identity_callback: Callable[[str], None] | None = None,
        identity_conflict_callback: Callable[[bool], None] | None = None,
        options: ConnectionOptions,
        config_entry_id: str | None = None,
    ) -> None:
        self._hass = hass
        self._config_entry_id = config_entry_id
        self.address = address.upper()
        self._advertised_name = advertised_name
        canonical_identity = canonical_model_identity(device_identity)
        if (
            identity_conflicted
            and canonical_identity is not None
            and not identify_model(canonical_identity).supported
        ):
            canonical_identity = None
        self._device_identity = canonical_identity or ""
        self._identity_conflicted = identity_conflicted
        self._pending_model_identity: str | None = None
        self._pending_model_identity_generation: int | None = None
        self._model_identity_callback = model_identity_callback
        self._identity_conflict_callback = identity_conflict_callback
        self._options = options

        self._observer: ObserverSlot | None = None
        self._connected_route: tuple[int, ConnectedRoute] | None = None
        self._disconnect_reason_category: str | None = None
        self._client: BleakClient | None = None
        self._write_characteristic: BleakGATTCharacteristic | None = None
        self._decoder = NotificationStreamDecoder()
        self._update_callback: Callable[[], None] | None = None

        self._connection_task: asyncio.Task[None] | None = None
        self._maintenance_task: asyncio.Task[None] | None = None
        self._refresh_task: asyncio.Task[None] | None = None
        self._runtime_failure_reason: str | None = None
        self._runtime_failure_count = 0
        self._runtime_terminal_event = asyncio.Event()
        self._runtime_recovery_in_progress = False
        self._runtime_recovery_done = asyncio.Event()
        self._runtime_recovery_done.set()
        self._runtime_status_poll_counter = 0
        self._runtime_status_poll_id: int | None = None
        self._runtime_status_poll_generation: int | None = None
        self._runtime_status_poll_write_completed_id: int | None = None
        self._runtime_status_poll_response_id: int | None = None
        self._runtime_status_poll_cycle_completed_id: int | None = None
        self._functional_health_generation: int | None = None
        self._functional_recovery_count = 0
        self._functional_health_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._disconnect_event = asyncio.Event()
        self._advertisement_event = asyncio.Event()
        self._ready_event = asyncio.Event()
        self._hil_status_event = asyncio.Event()
        self._maintenance_wakeup = asyncio.Event()
        # One lock owns every operation that mutates or uses the active client.
        self._operation_lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._session_generation_counter = 0
        self._active_session_generation: int | None = None
        self._advertisement_generation = 0
        self._retry_after_advertisement_generation = 0

        self._connected = False
        self._connected_monotonic: float | None = None
        self._status: StatusData | None = None
        self._settings: SettingsData | None = None
        self._session_hardware_revision: tuple[str | None, int | None] | None = None
        self._status_monotonic: float | None = None
        self._settings_monotonic: float | None = None
        self._status_version = 0
        self._session_status_notification_count = 0
        self._settings_version = 0
        self._last_packet_monotonic: float | None = None
        self._last_status_request_monotonic: float | None = None
        self._last_settings_keepalive_monotonic: float | None = None
        self._last_settings_keepalive_attempt_monotonic: float | None = None
        self._settings_keepalive_retry_not_before_monotonic: float | None = None
        self._rssi: int | None = None
        self._last_connected_at: datetime | None = None
        self._last_disconnected_at: datetime | None = None
        self._last_packet_at: datetime | None = None
        self._last_error: str | None = None
        self._statistics = ConnectionStatistics()

        self._pending_output_transaction: PendingOutputTransaction | None = None
        self._pending_settings_transaction: PendingSettingsTransaction | None = None
        self._output_blocked_until_version: int | None = None
        self._settings_blocked_until_version: int | None = None
        self._initial_settings_keepalive_pending = options.settings_keepalive
        self._reported_freshness = (False, False)
        self._reconnect_jitter = Random(self.address).uniform
        self._last_published_rssi: int | None = None
        self._last_rssi_publish_monotonic: float | None = None

    @property
    def options(self) -> ConnectionOptions:
        """Return current runtime options."""
        return self._options

    @property
    def active_session_generation(self) -> int | None:
        """Return the current connection generation for scoped HIL evidence."""
        return self._active_session_generation

    @property
    def observed_route(self) -> str:
        """Return the route verified for the currently active GATT session."""
        route = self._connected_route
        if (
            not self.is_connected
            or route is None
            or route[0] != self._active_session_generation
        ):
            return "unverified"
        return route[1].observed_route

    @property
    def session_status_notification_count(self) -> int | None:
        """Return accepted status notifications in the active GATT session."""
        if self._active_session_generation is None:
            return None
        return self._session_status_notification_count

    @property
    def is_connected(self) -> bool:
        """Return whether a live GATT session is available."""
        return bool(
            self._connected
            and not self._disconnect_event.is_set()
            and self._client is not None
            and self._client.is_connected
        )

    @property
    def has_pending_transaction(self) -> bool:
        """Return whether any control transaction still awaits a safe outcome."""
        return (
            self._pending_output_transaction is not None
            or self._pending_settings_transaction is not None
        )

    @property
    def runtime_failure_reason(self) -> str | None:
        """Return the actionable terminal failure, if runtime recovery stopped."""
        return self._runtime_failure_reason

    @property
    def functional_recovery_count(self) -> int:
        """Return full functional maintenance checks completed by this client."""
        return self._functional_recovery_count

    def _revoke_hil_grants(self) -> None:
        """Invalidate this entry's ephemeral grants on identity/session changes."""
        if self._config_entry_id is None:
            return
        from .hil_write import KEY, GrantStore

        grants = self._hass.data.get(KEY)
        if isinstance(grants, GrantStore):
            grants.revoke_entry(self._config_entry_id)

    @property
    def advertised_name(self) -> str:
        """Return the most recent advertisement name."""
        return self._advertised_name

    def set_update_callback(self, callback: Callable[[], None] | None) -> None:
        """Register the coordinator callback invoked for every state change."""
        self._update_callback = callback

    def update_advertisement(self, service_info: Any) -> None:
        """Consume a Home Assistant Bluetooth advertisement callback."""
        self._advertisement_generation += 1
        self._advertisement_event.set()

        changed = False
        observed_name = str(service_info.name or "").strip()
        name = str(service_info.name or self._advertised_name)
        rssi = int(service_info.rssi) if service_info.rssi is not None else None
        if name != self._advertised_name:
            self._advertised_name = name
            changed = True
        if observed_name and self._observe_model_identity(observed_name):
            changed = True
        if rssi != self._rssi:
            self._rssi = rssi
            if self._should_publish_rssi(rssi):
                changed = True
        if changed:
            self._emit_update()

    async def async_start(self) -> None:
        """Start connection and maintenance tasks."""
        if self._runtime_failure_reason is not None:
            raise RuntimeError(
                "The ALLPOWERS runtime stopped after repeated unexpected task failures"
            )
        if self._connection_task is not None or self._maintenance_task is not None:
            if (
                self._connection_task is not None
                and not self._connection_task.done()
                and self._maintenance_task is not None
                and not self._maintenance_task.done()
            ):
                return
            raise RuntimeError(
                "An ALLPOWERS runtime task has stopped; unload and reload the entry"
            )
        self._loop = asyncio.get_running_loop()
        self._stop_event.clear()
        self._disconnect_event.clear()
        self._advertisement_event.clear()
        self._maintenance_wakeup.clear()
        self._connection_task = asyncio.create_task(
            self._run_connection_task(), name=f"allpowers-ble-{self.address}"
        )
        self._maintenance_task = asyncio.create_task(
            self._run_maintenance_task(),
            name=f"allpowers-maintenance-{self.address}",
        )

    async def async_stop(self) -> None:
        """Stop all tasks and release the Bluetooth connection slot."""
        if self._disconnect_reason_category is None:
            self._disconnect_reason_category = "manual"
        self._stop_event.set()
        self._disconnect_event.set()
        self._advertisement_event.set()
        self._maintenance_wakeup.set()
        tasks = [
            task
            for task in (
                self._refresh_task,
                self._maintenance_task,
                self._connection_task,
            )
            if task is not None
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._refresh_task = None
        self._maintenance_task = None
        self._connection_task = None
        await self._disconnect_client()
        if self._observer is not None:
            self._observer.emit("stop_runtime", self._active_session_generation)
            self._observer = None
        self._loop = None
        self._update_callback = None

    async def async_wait_ready(self, timeout: float) -> None:
        """Wait until the first valid status notification is received."""
        ready_waiter = asyncio.create_task(self._ready_event.wait())
        terminal_waiter = asyncio.create_task(self._runtime_terminal_event.wait())
        try:
            async with asyncio.timeout(timeout):
                await asyncio.wait(
                    {ready_waiter, terminal_waiter},
                    return_when=asyncio.FIRST_COMPLETED,
                )
            if self._runtime_terminal_event.is_set():
                raise RuntimeTaskFailureError(
                    "Runtime recovery stopped before initial status was received: "
                    f"{self._runtime_failure_reason or 'terminal runtime failure'}"
                )
        except TimeoutError:
            if self._connected and self._last_status_request_monotonic is not None:
                self._record_connection_failure(
                    "first_telemetry",
                    self._active_session_generation,
                    TimeoutError(),
                )
            raise
        finally:
            for waiter in (ready_waiter, terminal_waiter):
                if not waiter.done():
                    waiter.cancel()
            await asyncio.gather(
                ready_waiter,
                terminal_waiter,
                return_exceptions=True,
            )

    async def async_apply_options(self, options: ConnectionOptions) -> None:
        """Apply validated options without tearing down the connection."""
        keepalive_was_enabled = self._options.settings_keepalive
        self._options = options
        if options.settings_keepalive and not keepalive_was_enabled:
            self._initial_settings_keepalive_pending = True
            self._last_settings_keepalive_attempt_monotonic = None
            self._settings_keepalive_retry_not_before_monotonic = None
        elif not options.settings_keepalive:
            self._initial_settings_keepalive_pending = False
            self._last_settings_keepalive_attempt_monotonic = None
            self._settings_keepalive_retry_not_before_monotonic = None
        self._reported_freshness = self._freshness(self._loop_time())
        self._wake_maintenance_loop()
        self._emit_update()

    def snapshot(self) -> AllpowersSnapshot:
        """Return one immutable snapshot for coordinator consumers."""
        return AllpowersSnapshot(
            connected=self._connected,
            status=self._status,
            settings=self._settings,
            status_monotonic=self._status_monotonic,
            settings_monotonic=self._settings_monotonic,
            last_packet_monotonic=self._last_packet_monotonic,
            rssi=self._rssi,
            advertised_name=self._advertised_name,
            model_identity=self._device_identity,
            last_connected_at=self._last_connected_at,
            last_disconnected_at=self._last_disconnected_at,
            last_packet_at=self._last_packet_at,
            last_error=self._last_error,
            statistics=self._statistics,
            session_hardware_version=(
                self._session_hardware_revision[0]
                if self._session_hardware_revision
                else None
            ),
            session_raw_hardware_version=(
                self._session_hardware_revision[1]
                if self._session_hardware_revision
                else None
            ),
            identity_conflicted=self._identity_conflicted,
        )

    async def async_request_status(
        self,
        *,
        expected_session_generation: int | None = None,
        _maintenance_poll_id: int | None = None,
    ) -> None:
        """Request a fresh status notification."""
        async with self._operation_lock:
            if expected_session_generation is not None and (
                not self._connected
                or self._active_session_generation != expected_session_generation
            ):
                raise NotConnectedError("BLE session changed before status request")
            if _maintenance_poll_id is not None:
                self._arm_runtime_status_poll(
                    _maintenance_poll_id,
                    self._active_session_generation,
                )
            observation_id = (
                self._observer.transaction_id() if self._observer is not None else None
            )
            await self._write_frame_unlocked(
                encode_status_request(), observation_id=observation_id
            )
            self._last_status_request_monotonic = self._loop_time()
            if _maintenance_poll_id is not None:
                if self._runtime_status_poll_id == _maintenance_poll_id:
                    self._runtime_status_poll_write_completed_id = _maintenance_poll_id
                    self._mark_functionally_healthy(
                        self._active_session_generation,
                        _maintenance_poll_id,
                    )

    async def async_reconnect(
        self,
        reason: str = "Manual reconnect",
        *,
        expected_session_generation: int | None = None,
    ) -> None:
        """Disconnect now so the connection loop can establish a fresh route."""
        if expected_session_generation is None:
            self._last_error = reason
            if self._disconnect_reason_category is None:
                self._disconnect_reason_category = {
                    "Telemetry watchdog expired": "telemetry_watchdog",
                    "Transport watchdog expired": "transport_watchdog",
                    "Settings confirmation unavailable; renewing BLE session": (
                        "settings_recovery"
                    ),
                }.get(reason, "manual")
            self._request_disconnect(self._advertisement_generation)
            self._wake_maintenance_loop()
            await self._disconnect_client()
        else:
            await self._disconnect_client(
                expected_session_generation=expected_session_generation,
                reconnect_reason=reason,
            )

    async def async_set_ac(self, enabled: bool) -> None:
        """Set AC output while preserving DC and light state."""
        await self._async_set_output(ModelFeature.AC_OUTPUT, ac=enabled)

    async def async_set_dc(self, enabled: bool) -> None:
        """Set DC output while preserving AC and light state."""
        await self._async_set_output(ModelFeature.DC_OUTPUT, dc=enabled)

    async def async_set_light(self, enabled: bool) -> None:
        """Set light output while preserving AC and DC state."""
        await self._async_set_output(ModelFeature.LIGHT_OUTPUT, light=enabled)

    async def _async_set_output(
        self,
        feature: ModelFeature,
        *,
        dc: bool | None = None,
        ac: bool | None = None,
        light: bool | None = None,
    ) -> None:
        async with self._operation_lock:
            self._require_feature_write_capability_unlocked(feature)
            current_dc, current_ac, current_light = self._safe_output_snapshot()
            target_dc = current_dc if dc is None else dc
            target_ac = current_ac if ac is None else ac
            target_light = current_light if light is None else light
            active_generation = self._active_session_generation
            if active_generation is None:
                self._observe_rejection("output", "disconnected")
                raise NotConnectedError("The ALLPOWERS device is not connected")
            if (target_dc, target_ac, target_light) == (
                current_dc,
                current_ac,
                current_light,
            ):
                return
            frame = encode_output_control(
                dc=target_dc, ac=target_ac, light=target_light
            )
            now = self._loop_time()
            transaction = PendingOutputTransaction(
                session_generation=active_generation,
                source_version=self._status_version,
                target_dc=target_dc,
                target_ac=target_ac,
                target_light=target_light,
                sent_monotonic=now,
                confirm_deadline_monotonic=now + self._options.stale_timeout,
                phase=TransactionPhase.SENDING,
            )
            await self._write_transaction_unlocked(frame, transaction)
        self._schedule_status_refresh()

    async def async_hil_set_output(
        self,
        feature: ModelFeature,
        target: bool,
        *,
        expected_generation: int,
        semantic_validator: Callable[[str, StatusData], bool],
        expected_model: str,
        expected_hardware: str,
        expected_firmware: str | None,
        execution_guard: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Execute one exact reviewed HIL output candidate and await readback.

        This path has no production authorization effect. It is usable only
        while the exact candidate remains in the deliberately empty-by-default
        HIL policy registry.
        """
        if type(target) is not bool or feature not in {
            ModelFeature.AC_OUTPUT,
            ModelFeature.DC_OUTPUT,
            ModelFeature.LIGHT_OUTPUT,
        }:
            raise StateUnavailableError("Unsupported experimental output target")

        async with self._operation_lock:
            from .hil_write import CANDIDATE_POLICIES, CandidatePolicy

            support = self._runtime_model_support()
            hardware = (
                self._session_hardware_revision[0]
                if self._session_hardware_revision is not None
                else None
            )
            firmware = (
                self._settings.firmware_version
                if self._settings_are_fresh() and self._settings
                else None
            )
            policy = (
                CANDIDATE_POLICIES.get((support.model, hardware, firmware, feature))
                if isinstance(hardware, str)
                else None
            )
            capability = model_feature_capability(support, feature)
            route = self._connected_route
            if (
                not isinstance(policy, CandidatePolicy)
                or capability.hil_candidate_eligible is not True
                or capability.physical_presence is not PhysicalPresence.PRESENT
                or policy.semantic_validator is not semantic_validator
                or policy.profile != support.profile
                or policy.gatt_contract != (SERVICE_UUID, WRITE_UUID, NOTIFY_UUID)
                or (support.model, hardware, firmware)
                != (expected_model, expected_hardware, expected_firmware)
                or self._identity_conflicted
                or self._active_session_generation != expected_generation
                or not self.is_connected
                or route is None
                or route[0] != expected_generation
                or route[1].observed_route == "unverified"
                or self.has_pending_transaction
            ):
                raise StateUnavailableError("Experimental candidate preflight failed")

            current_dc, current_ac, current_light = self._safe_output_snapshot()
            current = {
                ModelFeature.DC_OUTPUT: current_dc,
                ModelFeature.AC_OUTPUT: current_ac,
                ModelFeature.LIGHT_OUTPUT: current_light,
            }
            if (
                self._status is None
                or semantic_validator(support.profile, self._status) is not True
            ):
                raise StateUnavailableError("Candidate semantic validation failed")
            if current[feature] == target:
                return {
                    "outcome": "unchanged",
                    "feature": feature.value,
                    "source": current[feature],
                    "target": target,
                    "confirmed": False,
                }

            next_dc = target if feature is ModelFeature.DC_OUTPUT else current_dc
            next_ac = target if feature is ModelFeature.AC_OUTPUT else current_ac
            next_light = (
                target if feature is ModelFeature.LIGHT_OUTPUT else current_light
            )
            generation = self._active_session_generation
            if generation != expected_generation:
                raise StateUnavailableError("BLE session changed before transmission")
            status = self._status
            status_version = self._status_version
            if (
                status is None
                or semantic_validator(support.profile, status) is not True
            ):
                raise StateUnavailableError("Candidate semantic validation failed")
            frame = encode_output_control(dc=next_dc, ac=next_ac, light=next_light)
            now = self._loop_time()
            transaction = PendingOutputTransaction(
                session_generation=generation,
                source_version=status_version,
                target_dc=next_dc,
                target_ac=next_ac,
                target_light=next_light,
                sent_monotonic=now,
                confirm_deadline_monotonic=now + self._options.stale_timeout,
                phase=TransactionPhase.SENDING,
            )
            self._hil_status_event.clear()
            # Last synchronous pre-send check under the operation lock.
            if (
                not self.is_connected
                or self._active_session_generation != generation
                or self._status_version != status_version
                or self.has_pending_transaction
                or self._connected_route is None
                or self._connected_route[0] != generation
                or self._connected_route[1].observed_route == "unverified"
                or (execution_guard is not None and execution_guard() is not True)
            ):
                raise StateUnavailableError("Experimental write preconditions changed")
            await self._write_transaction_unlocked(frame, transaction)
        # Poll only after releasing the operation lock: async_request_status also
        # owns it, and the pending transaction prevents overlapping writes.
        self._schedule_status_refresh()
        while True:
            if not self.is_connected or self._active_session_generation != generation:
                raise NotConnectedError("BLE disconnected during HIL execution")
            final_support = self._runtime_model_support()
            final_hardware = (
                self._session_hardware_revision[0]
                if self._session_hardware_revision is not None
                else None
            )
            final_firmware = (
                self._settings.firmware_version
                if self._settings_are_fresh() and self._settings
                else None
            )
            final_route = self._connected_route
            from .hil_write import CANDIDATE_POLICIES

            final_capability = model_feature_capability(final_support, feature)
            if (
                self._identity_conflicted
                or (final_support.model, final_support.profile)
                != (expected_model, support.profile)
                or final_hardware != expected_hardware
                or final_firmware != expected_firmware
                or CANDIDATE_POLICIES.get(
                    (final_support.model, final_hardware, final_firmware, feature)
                )
                is not policy
                or final_capability.hil_candidate_eligible is not True
                or final_capability.physical_presence is not PhysicalPresence.PRESENT
                or final_route is None
                or final_route[0] != generation
                or final_route[1].observed_route == "unverified"
            ):
                raise StateUnavailableError(
                    "HIL device identity changed during execution"
                )
            observed = self._status
            if (
                self._status_version > status_version
                and observed is not None
                and semantic_validator(support.profile, observed) is True
            ):
                actual = (
                    observed.dc_enabled,
                    observed.ac_enabled,
                    observed.light_enabled,
                )
                wanted = (next_dc, next_ac, next_light)
                if actual != wanted:
                    raise StateUnavailableError(
                        "Contradictory telemetry; outcome inconclusive"
                    )
                if self._loop_time() > transaction.confirm_deadline_monotonic:
                    raise TimeoutError("HIL output confirmation arrived after deadline")
                return {
                    "outcome": "confirmed",
                    "feature": feature.value,
                    "source": current[feature],
                    "target": target,
                    "confirmed": True,
                }
            remaining = transaction.confirm_deadline_monotonic - self._loop_time()
            if remaining <= 0:
                raise TimeoutError("HIL output confirmation timed out")
            try:
                await asyncio.wait_for(self._hil_status_event.wait(), remaining)
            except TimeoutError:
                raise TimeoutError("HIL output confirmation timed out") from None
            self._hil_status_event.clear()

    async def async_set_eco(self, enabled: bool) -> None:
        """Set ECO mode while preserving every unrelated settings bit."""
        await self._async_update_settings(ModelFeature.ECO_MODE, eco_enabled=enabled)

    async def async_set_work_mode(self, mode: WorkMode) -> None:
        """Set charging work mode while preserving every unrelated setting."""
        await self._async_update_settings(ModelFeature.WORK_MODE, work_mode=mode)

    async def async_set_eco_timeout(self, hours: int) -> None:
        """Set ECO shutdown timeout."""
        await self._async_update_settings(
            ModelFeature.ECO_TIMEOUT, eco_timeout_hours=hours
        )

    async def async_set_car_charger(self, enabled: bool) -> None:
        """Set the optional car-charger bit when explicitly enabled by the user."""
        if not self._options.enable_car_charger:
            self._observe_rejection("settings", "unsupported_capability")
            raise StateUnavailableError(
                "Car charger control is disabled in integration options"
            )
        await self._async_update_settings(
            ModelFeature.CAR_CHARGER, car_charger_enabled=enabled
        )

    async def _async_update_settings(
        self,
        feature: ModelFeature,
        *,
        eco_enabled: bool | None = None,
        work_mode: WorkMode | None = None,
        car_charger_enabled: bool | None = None,
        eco_timeout_hours: int | None = None,
    ) -> None:
        async with self._operation_lock:
            self._require_feature_write_capability_unlocked(feature)
            current = self._safe_settings_snapshot()
            try:
                target = updated_settings(
                    current,
                    eco_enabled=eco_enabled,
                    work_mode=work_mode,
                    car_charger_enabled=car_charger_enabled,
                    eco_timeout_hours=eco_timeout_hours,
                )
            except ValueError, TypeError:
                self._observe_rejection("settings", "semantic_validation")
                raise
            active_generation = self._active_session_generation
            if active_generation is None:
                self._observe_rejection("settings", "disconnected")
                raise NotConnectedError("The ALLPOWERS device is not connected")
            if target == current:
                return
            frame = encode_settings_control(target)
            now = self._loop_time()
            transaction = PendingSettingsTransaction(
                session_generation=active_generation,
                source_version=self._settings_version,
                target=target,
                sent_monotonic=now,
                confirm_deadline_monotonic=now + self._options.settings_stale_timeout,
                phase=TransactionPhase.SENDING,
            )
            await self._write_transaction_unlocked(frame, transaction)
            self._record_settings_write_activity(now)
        self._schedule_status_refresh()

    async def async_send_settings_keepalive(
        self,
        *,
        expected_session_generation: int | None = None,
    ) -> None:
        """Re-send the current settings snapshot to keep vendor state alive."""
        async with self._operation_lock:
            if expected_session_generation is not None and (
                not self._connected
                or self._active_session_generation != expected_session_generation
            ):
                raise NotConnectedError("BLE session changed before keepalive")
            self._require_settings_keepalive_capability_unlocked()
            current = self._safe_settings_snapshot(control_kind="keepalive")
            frame = encode_settings_control(current)
            now = self._loop_time()
            active_generation = self._active_session_generation
            if active_generation is None:
                self._observe_rejection("keepalive", "disconnected")
                raise NotConnectedError("The ALLPOWERS device is not connected")
            transaction = PendingSettingsTransaction(
                session_generation=active_generation,
                source_version=self._settings_version,
                target=current,
                sent_monotonic=now,
                confirm_deadline_monotonic=now + self._options.settings_stale_timeout,
                phase=TransactionPhase.SENDING,
            )
            await self._write_transaction_unlocked(frame, transaction)
            self._record_settings_write_activity(now)
        self._schedule_status_refresh()

    @staticmethod
    def _transaction_observation(
        transaction: PendingOutputTransaction | PendingSettingsTransaction,
    ) -> TransactionObservation:
        """Expose only frozen decision metadata, never mutable command targets."""
        return TransactionObservation(
            generation=transaction.session_generation,
            transaction_id=transaction.observation_id,
            kind=(
                "output"
                if isinstance(transaction, PendingOutputTransaction)
                else "settings"
            ),
            phase=transaction.phase.name.lower(),
            deadline=transaction.confirm_deadline_monotonic,
        )

    def _pending_observations(
        self,
    ) -> tuple[TransactionObservation | None, TransactionObservation | None]:
        """Build snapshots only while an observer is actually attached."""
        output = self._pending_output_transaction
        settings = self._pending_settings_transaction
        return (
            self._transaction_observation(output) if output is not None else None,
            self._transaction_observation(settings) if settings is not None else None,
        )

    def attach_observer(self, observer: ClientObserver) -> None:
        """Install an optional, non-owning observer without any BLE replay."""
        slot = ObserverSlot(observer)
        self._observer = slot
        slot.emit("attach_runtime", *self._pending_observations())
        route = self._connected_route
        if (
            route is not None
            and self._connected
            and self._active_session_generation == route[0]
        ):
            slot.emit("route_connected", *route)

    def detach_observer(self, expected_observer: ClientObserver | None) -> None:
        """Late cleanup cannot remove a more recently attached observer."""
        if self._observer is not None and self._observer.target is expected_observer:
            self._observer = None

    def finalize_observer(self, expected_observer: ClientObserver | None) -> None:
        """Finalize only the matching observer without modifying transaction state."""
        slot = self._observer
        if slot is not None and slot.target is expected_observer:
            slot.emit(
                "finalize_runtime",
                *self._pending_observations(),
                now=self._loop_time(),
                disconnected=False,
            )

    def _observe_rejection(self, kind: str, reason: str) -> None:
        """Report a control guard outcome without altering the decision."""
        if self._observer is not None:
            self._observer.emit(
                "control_rejection", self._active_session_generation, kind, reason
            )

    def _observe_transaction(
        self,
        event: str,
        transaction: PendingOutputTransaction | PendingSettingsTransaction,
        *,
        reason: str | None = None,
    ) -> None:
        """Report an already-decided transport transaction transition."""
        if self._observer is not None:
            self._observer.emit(
                "transaction_runtime",
                event,
                self._transaction_observation(transaction),
                reason=reason,
            )

    def _report_pending_observations(self, *, disconnected: bool) -> None:
        """Report pending outcomes before runtime teardown changes them."""
        if self._observer is not None:
            self._observer.emit(
                "finalize_runtime",
                *self._pending_observations(),
                now=self._loop_time(),
                disconnected=disconnected,
            )

    async def _write_transaction_unlocked(
        self,
        frame: bytes,
        transaction: PendingOutputTransaction | PendingSettingsTransaction,
    ) -> None:
        """Publish before yielding; failed submissions require a new snapshot."""
        if self._observer is not None:
            transaction = replace(
                transaction,
                observation_id=self._observer.transaction_id(),
            )
        if isinstance(transaction, PendingOutputTransaction):
            self._pending_output_transaction = transaction
        else:
            self._pending_settings_transaction = transaction
        self._observe_transaction("transaction_accepted", transaction)
        try:
            await self._write_frame_unlocked(
                frame, observation_id=transaction.observation_id
            )
            if self._disconnect_event.is_set() or (
                self._client is None or not self._client.is_connected
            ):
                raise NotConnectedError(
                    "The ALLPOWERS device disconnected during write"
                )
        except Exception, asyncio.CancelledError:
            self._observe_transaction(
                "transaction_failed", transaction, reason="gatt_write_failed"
            )
            same_session = (
                transaction.session_generation == self._active_session_generation
            )
            if isinstance(transaction, PendingOutputTransaction):
                failed_output = self._pending_output_transaction
                if (
                    failed_output is not None
                    and failed_output.session_generation
                    == transaction.session_generation
                ):
                    self._pending_output_transaction = None
                if same_session:
                    self._output_blocked_until_version = self._status_version + 1
            else:
                failed_settings = self._pending_settings_transaction
                if (
                    failed_settings is not None
                    and failed_settings.session_generation
                    == transaction.session_generation
                ):
                    self._pending_settings_transaction = None
                if same_session:
                    self._settings_blocked_until_version = self._settings_version + 1
            raise

        self._observe_transaction("transaction_submitted", transaction)
        if isinstance(transaction, PendingOutputTransaction):
            pending_output = self._pending_output_transaction
            if pending_output is not None:
                if pending_output.phase is TransactionPhase.CONFIRMED:
                    self._observe_transaction(
                        "transaction_confirmed",
                        pending_output,
                        reason="matching_validated_telemetry",
                    )
                self._pending_output_transaction = (
                    None
                    if pending_output.phase is TransactionPhase.CONFIRMED
                    else replace(
                        pending_output, phase=TransactionPhase.AWAITING_CONFIRMATION
                    )
                )
        else:
            pending_settings = self._pending_settings_transaction
            if pending_settings is not None:
                if pending_settings.phase is TransactionPhase.CONFIRMED:
                    self._observe_transaction(
                        "transaction_confirmed",
                        pending_settings,
                        reason="matching_validated_telemetry",
                    )
                self._pending_settings_transaction = (
                    None
                    if pending_settings.phase is TransactionPhase.CONFIRMED
                    else replace(
                        pending_settings, phase=TransactionPhase.AWAITING_CONFIRMATION
                    )
                )

    def _safe_output_snapshot(self) -> tuple[bool, bool, bool]:
        if not self._connected or self._disconnect_event.is_set():
            self._observe_rejection("output", "disconnected")
            raise StateUnavailableError(
                "A fresh status snapshot is required before changing outputs"
            )
        now = self._loop_time()
        pending = self._pending_output_transaction
        if pending is not None:
            if now <= pending.confirm_deadline_monotonic:
                self._observe_transaction(
                    "transaction_rejected", pending, reason="confirmation_pending"
                )
                self._observe_rejection("output", "confirmation_pending")
                raise StateUnavailableError(
                    "Output command confirmation is pending; wait for a status update"
                )
            self._observe_transaction(
                "transaction_timed_out", pending, reason="no_confirming_telemetry"
            )
            self._pending_output_transaction = None
            self._output_blocked_until_version = self._status_version + 1
            self._observe_rejection("output", "confirmation_timed_out")
            raise StateUnavailableError(
                "Output command confirmation timed out; wait for a fresh status update"
            )

        blocked_until = self._output_blocked_until_version
        if blocked_until is not None and self._status_version < blocked_until:
            self._observe_rejection("output", "ambiguous_state")
            raise StateUnavailableError(
                "Output command state is ambiguous; wait for a fresh status update"
            )

        if (
            self._status is None
            or self._status_monotonic is None
            or now - self._status_monotonic > self._options.stale_timeout
        ):
            self._observe_rejection("output", "stale_telemetry")
            raise StateUnavailableError(
                "A fresh status snapshot is required before changing outputs"
            )

        support = self._runtime_model_support()
        errors = status_write_validation_errors(support.profile, self._status)
        if errors:
            self._observe_rejection("output", "semantic_validation")
            raise StateUnavailableError(
                "Output writes are blocked by semantic validation: " + "; ".join(errors)
            )
        return (
            self._status.dc_enabled,
            self._status.ac_enabled,
            self._status.light_enabled,
        )

    def _safe_settings_snapshot(
        self, *, control_kind: str = "settings"
    ) -> SettingsData:
        if not self._connected or self._disconnect_event.is_set():
            self._observe_rejection(control_kind, "disconnected")
            raise StateUnavailableError(
                "A fresh settings snapshot is required before changing settings"
            )
        now = self._loop_time()
        pending = self._pending_settings_transaction
        if pending is not None:
            if now <= pending.confirm_deadline_monotonic:
                self._observe_transaction(
                    "transaction_rejected", pending, reason="confirmation_pending"
                )
                self._observe_rejection(control_kind, "confirmation_pending")
                raise StateUnavailableError(
                    "Settings command confirmation is pending; wait for a settings update"
                )
            self._observe_transaction(
                "transaction_timed_out", pending, reason="no_confirming_telemetry"
            )
            self._pending_settings_transaction = None
            self._settings_blocked_until_version = self._settings_version + 1
            self._observe_rejection(control_kind, "confirmation_timed_out")
            raise StateUnavailableError(
                "Settings command confirmation timed out; wait for a fresh settings update"
            )

        blocked_until = self._settings_blocked_until_version
        if blocked_until is not None and self._settings_version < blocked_until:
            self._observe_rejection(control_kind, "ambiguous_state")
            raise StateUnavailableError(
                "Settings command state is ambiguous; wait for a fresh settings update"
            )

        if (
            self._settings is None
            or self._settings_monotonic is None
            or now - self._settings_monotonic > self._options.settings_stale_timeout
        ):
            self._observe_rejection(control_kind, "stale_telemetry")
            raise StateUnavailableError(
                "A fresh settings snapshot is required before changing settings"
            )

        support = self._runtime_model_support()
        errors = settings_write_validation_errors(support.profile, self._settings)
        if errors:
            self._observe_rejection(control_kind, "semantic_validation")
            raise StateUnavailableError(
                "Settings writes are blocked by semantic validation: "
                + "; ".join(errors)
            )
        return self._settings

    def _runtime_model_support(self) -> ModelSupport:
        """Resolve support from revision evidence received in this GATT session."""
        revision = self._session_hardware_revision
        if (
            revision is None
            and self._settings_are_fresh()
            and self._settings is not None
        ):
            revision = (
                self._settings.hardware_version,
                self._settings.raw_hardware_version,
            )
        return resolve_runtime_model_support(
            self._device_identity,
            hardware_version=revision[0] if revision else None,
            raw_hardware_version=revision[1] if revision else None,
            identity_conflicted=self._identity_conflicted,
        )

    def _settings_are_fresh(self) -> bool:
        return (
            self._connected
            and not self._disconnect_event.is_set()
            and self._settings is not None
            and self._settings_monotonic is not None
            and self._loop_time() - self._settings_monotonic
            <= self._options.settings_stale_timeout
        )

    def _observe_model_identity(self, name: str) -> bool:
        """Track the latest specific model observation without replacing conflicts."""
        observed_identity = canonical_model_identity(name)
        if observed_identity is None:
            return False
        if not self._device_identity:
            observed_support = identify_model(observed_identity)
            if not observed_support.supported:
                self._pending_model_identity = None
                self._pending_model_identity_generation = None
                if not self._identity_conflicted:
                    self._identity_conflicted = True
                    if self._identity_conflict_callback is not None:
                        self._identity_conflict_callback(True)
                    return True
                return False
            if self._identity_conflicted:
                self._pending_model_identity = observed_identity
                self._pending_model_identity_generation = (
                    self._active_session_generation
                )
                self._persist_model_identity_if_validated()
                return self._identity_conflicted is False
            self._device_identity = observed_identity
            self._persist_model_identity_if_validated()
            return True
        if observed_identity == self._device_identity and not self._identity_conflicted:
            return False

        previous_identity = self._device_identity
        previous_conflict = self._identity_conflicted
        self._revoke_hil_grants()
        self._pending_model_identity = observed_identity
        self._pending_model_identity_generation = self._active_session_generation
        if not self._identity_conflicted:
            self._identity_conflicted = True
        self._persist_model_identity_if_validated()
        if (
            not previous_conflict
            and self._identity_conflicted
            and self._identity_conflict_callback is not None
        ):
            self._identity_conflict_callback(True)
        return (
            self._device_identity != previous_identity
            or self._identity_conflicted != previous_conflict
        )

    def _persist_model_identity_if_validated(self) -> None:
        """Persist the latest candidate only with matching current-session settings."""
        if not self._settings_are_fresh() or self._settings is None:
            return
        pending_identity = self._pending_model_identity
        if pending_identity is not None:
            if (
                self._pending_model_identity_generation is not None
                and self._pending_model_identity_generation
                != self._active_session_generation
            ):
                return
            pending_support = identify_model(
                pending_identity,
                hardware_version=self._settings.hardware_version,
                raw_hardware_version=self._settings.raw_hardware_version,
            )
            if (
                pending_identity == self._device_identity or not self._device_identity
            ) and (
                pending_support.verified
                or (
                    pending_identity == self._device_identity
                    and pending_support.supported
                )
                or (not self._device_identity and pending_support.supported)
            ):
                self._device_identity = pending_identity
                self._pending_model_identity = None
                self._pending_model_identity_generation = None
                self._identity_conflicted = False
                if self._identity_conflict_callback is not None:
                    self._identity_conflict_callback(False)
                if self._model_identity_callback is not None:
                    self._model_identity_callback(self._device_identity)
            return
        if (
            has_specific_model_identity(self._device_identity)
            and self._model_identity_callback
        ):
            self._model_identity_callback(self._device_identity)

    def _require_feature_write_capability_unlocked(self, feature: ModelFeature) -> None:
        """Reject a write unless its exact feature is authorized by the profile."""
        support = self._runtime_model_support()
        capability = model_feature_capability(support, feature)
        if (
            capability.production_authorized
            and capability.physical_presence is not PhysicalPresence.ABSENT
        ):
            return
        group = (
            "output"
            if feature
            in {
                ModelFeature.AC_OUTPUT,
                ModelFeature.DC_OUTPUT,
                ModelFeature.LIGHT_OUTPUT,
            }
            else "settings"
        )
        self._observe_rejection(group, "unsupported_capability")
        if group == "output":
            raise StateUnavailableError(
                f"Unsupported output command for active model profile: "
                f"{support.profile} ({feature.value})"
            )
        raise StateUnavailableError(
            f"Unsupported settings command for active model profile: "
            f"{support.profile} ({feature.value})"
        )

    def _require_settings_keepalive_capability_unlocked(self) -> None:
        """Reject keepalive writes when the active model profile disallows them."""
        support = self._runtime_model_support()
        if support.capabilities.write_settings_keepalive:
            return
        self._observe_rejection("keepalive", "unsupported_capability")
        raise StateUnavailableError(
            "Unsupported settings keepalive command for active model profile: "
            f"{support.profile}"
        )

    async def _connection_loop(self) -> None:
        delay = 1.0
        ever_connected = False
        while not self._stop_event.is_set() and self._runtime_failure_reason is None:
            if self._runtime_recovery_in_progress:
                await self._runtime_recovery_done.wait()
                continue
            self._disconnect_event.clear()
            established = False
            retry_after_generation = self._advertisement_generation
            try:
                await self._connect_once()
                established = True
                if ever_connected:
                    self._statistics = replace(
                        self._statistics,
                        reconnects=self._statistics.reconnects + 1,
                    )
                ever_connected = True
                delay = 1.0
                await self._disconnect_event.wait()
                retry_after_generation = max(
                    retry_after_generation,
                    self._retry_after_advertisement_generation,
                )
            except asyncio.CancelledError:
                raise
            except (
                DeviceNotFoundError,
                UnsupportedDeviceError,
                NotConnectedError,
                TimeoutError,
                *BLEAK_RETRY_EXCEPTIONS,
            ) as ex:
                self._last_error = (
                    self._last_error or f"{type(ex).__name__}: connection"
                )
            except Exception as ex:  # pragma: no cover - defensive transport boundary
                self._last_error = (
                    self._last_error
                    or f"Unexpected connection attempt failure ({type(ex).__name__})"
                )
                raise
            finally:
                await self._disconnect_client()
                self._emit_update()

            if self._stop_event.is_set():
                break

            retry_timeout = (
                min(1.0, self._options.reconnect_max_delay)
                if established
                else self._retry_delay_with_jitter(delay)
            )
            advertisement_triggered = await self._wait_for_retry_trigger(
                after_generation=retry_after_generation,
                timeout=retry_timeout,
            )
            if established or advertisement_triggered:
                delay = 1.0
            else:
                delay = min(delay * 2, self._options.reconnect_max_delay)

    async def _run_connection_task(self) -> None:
        """Supervise the connection loop without hiding unexpected exits."""
        while not self._stop_event.is_set() and self._runtime_failure_reason is None:
            try:
                await self._connection_loop()
            except asyncio.CancelledError as ex:
                if self._stop_event.is_set():
                    raise
                await self._recover_unexpected_task_failure("connection", ex)
            except Exception as ex:
                await self._recover_unexpected_task_failure("connection", ex)
            else:
                if (
                    self._stop_event.is_set()
                    or self._runtime_failure_reason is not None
                ):
                    return
                await self._recover_unexpected_task_failure(
                    "connection", RuntimeError("connection loop exited unexpectedly")
                )

    async def _run_maintenance_task(self) -> None:
        """Supervise the maintenance loop without hiding unexpected exits."""
        while not self._stop_event.is_set() and self._runtime_failure_reason is None:
            try:
                await self._maintenance_loop()
            except asyncio.CancelledError as ex:
                if self._stop_event.is_set():
                    raise
                await self._recover_unexpected_task_failure("maintenance", ex)
            except Exception as ex:
                await self._recover_unexpected_task_failure("maintenance", ex)
            else:
                if (
                    self._stop_event.is_set()
                    or self._runtime_failure_reason is not None
                ):
                    return
                await self._recover_unexpected_task_failure(
                    "maintenance", RuntimeError("maintenance loop exited unexpectedly")
                )

    async def _recover_unexpected_task_failure(
        self,
        task_name: str,
        error: BaseException,
    ) -> None:
        """Invalidate the session and perform one bounded, coalesced recovery."""
        if self._stop_event.is_set() or self._runtime_failure_reason is not None:
            return
        if self._runtime_recovery_in_progress:
            try:
                await self._runtime_recovery_done.wait()
            except asyncio.CancelledError:
                if not self._stop_event.is_set():
                    self._set_terminal_runtime_failure(
                        f"{task_name} supervisor was cancelled while waiting for "
                        "another recovery attempt"
                    )
                raise
            return

        self._runtime_recovery_in_progress = True
        self._runtime_recovery_done.clear()
        self._runtime_failure_count += 1
        recovery_stage = "session invalidation"
        try:
            self._invalidate_runtime_session()
            self._last_error = (
                f"Unexpected {task_name} task failure ({type(error).__name__})"
            )
            _LOGGER.error(
                "Unexpected ALLPOWERS BLE %s task failure (%s); "
                "starting bounded recovery attempt %s of %s",
                task_name,
                type(error).__name__,
                self._runtime_failure_count,
                _UNEXPECTED_TASK_RECOVERY_LIMIT,
            )
            self._emit_update()

            recovery_stage = "BLE cleanup"
            await self._disconnect_client()
            if self._client is not None and self._client.is_connected:
                raise RuntimeError("BLE client remains connected after cleanup")
            if self._stop_event.is_set():
                return
            if self._runtime_failure_count >= _UNEXPECTED_TASK_RECOVERY_LIMIT:
                self._set_terminal_runtime_failure(
                    "Three consecutive unexpected task failures occurred "
                    "without functional recovery"
                )
                return

            recovery_stage = "backoff"
            await asyncio.sleep(
                self._unexpected_task_recovery_delay(self._runtime_failure_count)
            )
        except asyncio.CancelledError:
            if not self._stop_event.is_set():
                self._set_terminal_runtime_failure(
                    f"{task_name} recovery was cancelled during {recovery_stage}"
                )
            raise
        except Exception as recovery_error:
            self._set_terminal_runtime_failure(
                f"{recovery_stage} failed after an unexpected {task_name} task "
                f"failure ({type(recovery_error).__name__})"
            )
        finally:
            self._runtime_recovery_in_progress = False
            self._runtime_recovery_done.set()
        if not self._stop_event.is_set() and self._runtime_failure_reason is None:
            self._wake_maintenance_loop()

    @staticmethod
    def _unexpected_task_recovery_delay(failure_count: int) -> float:
        """Bound backoff between unexpected-task recovery attempts."""
        return min(
            float(2 ** max(0, failure_count - 1)),
            _UNEXPECTED_TASK_RECOVERY_MAX_DELAY,
        )

    def _invalidate_runtime_session(self) -> None:
        """Revoke session-derived authority before waiting for cleanup locks."""
        self._revoke_hil_grants()
        self._report_pending_observations(disconnected=True)
        if self._connected:
            self._record_disconnected_session(
                self._active_session_generation,
                self._disconnect_reason_category or "unsolicited_disconnect",
            )
        self._active_session_generation = None
        self._connected_route = None
        self._ready_event.clear()
        self._hil_status_event.set()
        self._connected = False
        self._connected_monotonic = None
        self._status_monotonic = None
        self._settings_monotonic = None
        self._last_packet_monotonic = None
        self._last_status_request_monotonic = None
        self._last_settings_keepalive_attempt_monotonic = None
        self._settings_keepalive_retry_not_before_monotonic = None
        self._write_characteristic = None
        self._pending_output_transaction = None
        self._pending_settings_transaction = None
        self._output_blocked_until_version = None
        self._settings_blocked_until_version = None
        self._reported_freshness = (False, False)
        self._clear_runtime_status_poll()
        self._request_disconnect(self._advertisement_generation)
        self._wake_maintenance_loop()

    def _record_disconnected_session(
        self,
        generation: int | None,
        cause: str,
    ) -> None:
        """Record logical session termination, separately from transport release."""
        if self._observer is not None:
            self._observer.emit(
                "connection",
                "disconnected",
                generation,
                stage=cause,
            )
        self._last_disconnected_at = _utcnow()
        self._statistics = replace(
            self._statistics,
            disconnects=self._statistics.disconnects + 1,
        )

    def _set_terminal_runtime_failure(self, reason: str) -> None:
        """Stop automatic retries and publish a persistent actionable failure."""
        self._runtime_failure_reason = reason
        self._clear_runtime_status_poll()
        self._runtime_terminal_event.set()
        self._runtime_recovery_in_progress = False
        self._runtime_recovery_done.set()
        self._last_error = reason
        self._stop_event.set()
        self._advertisement_event.set()
        self._request_disconnect(self._advertisement_generation)
        self._wake_maintenance_loop()
        _LOGGER.error("ALLPOWERS BLE runtime recovery stopped: %s", reason)
        self._emit_update()

    async def _connect_once(self) -> None:
        session_generation = self._activate_session_generation()
        if self._observer is not None:
            self._observer.emit("connection", "connect_attempt", session_generation)
        self._statistics = replace(
            self._statistics,
            connection_attempts=self._statistics.connection_attempts + 1,
        )
        self._emit_update()

        stage = "device_selection"
        try:
            device = self._fresh_ble_device()
            if device is None:
                raise DeviceNotFoundError(
                    "No connectable Bluetooth adapter or proxy can currently reach "
                    f"{self.address}"
                )

            def fresh_device_for_retry() -> BLEDevice:
                return self._fresh_ble_device() or device

            stage = "model_support"
            support = identify_model(self._device_identity)
            if self._observer is not None:
                self._observer.emit(
                    "connection",
                    "model_profile_selected",
                    session_generation,
                    profile=support.profile,
                    classification=support.classification,
                )
            if not support.supported and not self._identity_conflicted:
                raise UnsupportedDeviceError(support.reason or "Unsupported model")

            stage = "gatt_connection"
            client = await establish_connection(
                brc.BleakClientWithServiceCache,
                device,
                self._advertised_name,
                disconnected_callback=self._make_disconnected_callback(
                    session_generation
                ),
                max_attempts=CONNECTION_ATTEMPTS,
                ble_device_callback=fresh_device_for_retry,
                use_services_cache=True,
            )
            # Capture the effective backend before HA can untrack on disconnect.
            route = connected_route(client)
            self._connected_route = (session_generation, route)
            if self._observer is not None:
                self._observer.emit("route_connected", session_generation, route)
        except BaseException as ex:
            self._record_connection_failure(stage, session_generation, ex)
            self._active_session_generation = None
            self._ready_event.clear()
            raise

        client_published = False
        setup_deadline: RuntimeSetupDeadline | None = None
        try:
            stage = "gatt_validation"
            notify_characteristic, write_characteristic = _required_characteristics(
                client
            )
            stage = "operation_lock"
            setup_deadline = RuntimeSetupDeadline(
                self._invalidate_runtime_session,
                lambda: self._record_connection_failure(
                    stage, session_generation, TimeoutError()
                ),
                self._emit_update,
            )
            async with setup_deadline, self._operation_lock:
                setup_deadline.check()
                self._client = client
                client_published = True
                self._write_characteristic = write_characteristic

                # Cached values cannot authorize writes until this session refreshes them.
                self._status_monotonic = None
                self._settings_monotonic = None
                self._last_packet_monotonic = None
                self._last_status_request_monotonic = None
                self._last_settings_keepalive_monotonic = None
                self._last_settings_keepalive_attempt_monotonic = None
                self._settings_keepalive_retry_not_before_monotonic = None
                self._status_version = 0
                self._settings_version = 0
                self._pending_output_transaction = None
                self._pending_settings_transaction = None
                self._output_blocked_until_version = None
                self._settings_blocked_until_version = None
                self._initial_settings_keepalive_pending = (
                    self._options.settings_keepalive
                )
                self._reported_freshness = (False, False)

                stage = "notification_subscription"
                notification_handler = self._make_notification_handler(
                    session_generation, client, setup_deadline
                )
                await setup_deadline.wait(
                    client.start_notify(notify_characteristic, notification_handler)
                )

                now = self._loop_time()
                self._connected = True
                self._connected_monotonic = now
                self._last_connected_at = _utcnow()
                if self._observer is not None:
                    self._observer.emit("connection", "connected", session_generation)
                self._last_error = None
                self._persist_model_identity_if_validated()
                self._statistics = replace(
                    self._statistics,
                    successful_connections=self._statistics.successful_connections + 1,
                )

                stage = "initial_status_request"
                self._runtime_setup_deadline = setup_deadline
                await setup_deadline.wait(
                    self._write_frame_unlocked(encode_status_request())
                )
                self._last_status_request_monotonic = self._loop_time()
                self._wake_maintenance_loop()
        except BaseException as ex:
            if setup_deadline is None or not setup_deadline.expired:
                self._record_connection_failure(stage, session_generation, ex)
            # Invalidate before yielding so queued writers cannot use this session.
            self._active_session_generation = None
            self._ready_event.clear()

            # Independent cleanup prevents cancellation from abandoning the client.
            cleanup_task = asyncio.create_task(
                self._cleanup_failed_connection(
                    client,
                    published=client_published,
                    session_generation=session_generation,
                ),
                name=f"allpowers-connect-cleanup-{self.address}",
            )
            while not cleanup_task.done():
                try:
                    await asyncio.shield(cleanup_task)
                except asyncio.CancelledError:
                    # Preserve the *original* exception after cleanup completes.
                    continue
                except Exception:
                    break
            try:
                cleanup_task.result()
            except (Exception, asyncio.CancelledError) as ex:
                _LOGGER.error(
                    "Failed to disconnect after GATT setup failure (%s)",
                    type(ex).__name__,
                )
                if self._client is None:
                    self._client = client
                self._active_session_generation = None
                self._ready_event.clear()
                self._connected = False
                self._write_characteristic = None
                self._last_error = (
                    "GATT cleanup failed after connection setup failure "
                    f"({type(ex).__name__})"
                )
                self._set_terminal_runtime_failure(
                    "GATT cleanup failed after connection setup failure "
                    f"({type(ex).__name__})"
                )
            raise
        self._emit_update()

    async def _cleanup_failed_connection(
        self,
        client: BleakClient,
        *,
        published: bool,
        session_generation: int | None = None,
    ) -> None:
        """Release a failed setup using its ownership at publication time."""
        async with asyncio.timeout(WRITE_TIMEOUT):
            if published:
                # Wait for teardown even if it cleared self._client but is disconnecting.
                await self._disconnect_client(
                    failed_client=client, failed_generation=session_generation
                )
            elif client.is_connected:
                # Unpublished setup may be cancelled while acquiring _operation_lock.
                await client.disconnect()
                if client.is_connected:
                    raise RuntimeError(
                        "Unpublished BLE client remained connected after cleanup"
                    )

    async def _disconnect_client(
        self,
        *,
        failed_client: BleakClient | None = None,
        failed_generation: int | None = None,
        expected_session_generation: int | None = None,
        reconnect_reason: str | None = None,
    ) -> None:
        cancelled = False
        async with self._operation_lock:
            if expected_session_generation is not None and (
                not self._connected
                or self._active_session_generation != expected_session_generation
            ):
                return
            if reconnect_reason is not None:
                self._last_error = reconnect_reason
                if self._disconnect_reason_category is None:
                    self._disconnect_reason_category = {
                        "Settings confirmation unavailable; renewing BLE session": (
                            "settings_recovery"
                        ),
                    }.get(reconnect_reason, "manual")
                self._request_disconnect(self._advertisement_generation)
            client = self._client
            was_connected = self._connected
            self._revoke_hil_grants()
            old_generation = self._active_session_generation
            if old_generation is None and was_connected and client is failed_client:
                old_generation = failed_generation
            cause = self._disconnect_reason_category or "unsolicited_disconnect"
            self._report_pending_observations(disconnected=True)
            self._disconnect_reason_category = None
            self._active_session_generation = None
            self._connected_route = None
            self._ready_event.clear()
            self._hil_status_event.set()
            self._write_characteristic = None
            self._connected = False
            self._connected_monotonic = None
            self._session_hardware_revision = None
            self._pending_output_transaction = None
            self._pending_settings_transaction = None
            self._output_blocked_until_version = None
            self._settings_blocked_until_version = None
            self._initial_settings_keepalive_pending = False
            self._last_settings_keepalive_attempt_monotonic = None
            self._settings_keepalive_retry_not_before_monotonic = None
            self._reported_freshness = (False, False)

            refresh_task = self._refresh_task
            self._refresh_task = None
            if refresh_task is not None and refresh_task is not asyncio.current_task():
                refresh_task.cancel()

            if was_connected:
                self._record_disconnected_session(old_generation, cause)
            disconnect_error: BaseException | None = None
            if client is not None and client.is_connected:

                async def disconnect_bounded() -> None:
                    async with asyncio.timeout(WRITE_TIMEOUT):
                        await client.disconnect()

                # Keep the lock through the physical disconnect even if another
                # stop cancels the connection task during teardown.
                disconnect_task = asyncio.create_task(disconnect_bounded())
                while not disconnect_task.done():
                    try:
                        await asyncio.shield(disconnect_task)
                    except asyncio.CancelledError:
                        cancelled = True
                    except Exception as ex:
                        disconnect_error = ex
                        break
                try:
                    disconnect_task.result()
                except (Exception, asyncio.CancelledError) as ex:
                    disconnect_error = ex
                if disconnect_error is None and client.is_connected:
                    disconnect_error = RuntimeError(
                        "BLE client remained connected after disconnect returned"
                    )
            if disconnect_error is not None:
                _LOGGER.error(
                    "BLE disconnect failed; retaining transport ownership (%s)",
                    type(disconnect_error).__name__,
                )
                if was_connected:
                    self._emit_update()
                raise disconnect_error
            if self._client is client:
                self._client = None
            if was_connected:
                self._emit_update()
        self._wake_maintenance_loop()
        if cancelled:
            raise asyncio.CancelledError

    def _disconnected_callback(self, client: BleakClient) -> None:
        del client
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        advertisement_generation = self._advertisement_generation
        loop.call_soon_threadsafe(
            self._request_disconnect,
            advertisement_generation,
        )

    def _request_disconnect(self, after_generation: int) -> None:
        """Wake the connection loop and require a newer advertisement for retry."""
        if self._disconnect_reason_category is None:
            self._disconnect_reason_category = "unsolicited_disconnect"
        self._retry_after_advertisement_generation = after_generation
        self._disconnect_event.set()

    def _activate_session_generation(self) -> int:
        """Bind pre-connect candidates forward and discard prior-session candidates."""
        self._revoke_hil_grants()
        if self._pending_model_identity is not None:
            if self._pending_model_identity_generation is None:
                self._pending_model_identity_generation = (
                    self._session_generation_counter + 1
                )
            else:
                self._pending_model_identity = None
                self._pending_model_identity_generation = None
        self._session_generation_counter += 1
        self._session_status_notification_count = 0
        self._active_session_generation = self._session_generation_counter
        self._connected_route = None
        self._disconnect_reason_category = None
        self._session_hardware_revision = None
        self._clear_runtime_status_poll()
        self._functional_health_generation = None
        self._functional_health_event.clear()
        self._decoder = NotificationStreamDecoder()
        self._ready_event.clear()
        return self._session_generation_counter

    def _make_disconnected_callback(
        self,
        generation: int,
    ) -> Callable[[BleakClient], None]:
        def _callback(client: BleakClient) -> None:
            loop = self._loop
            if loop is None or loop.is_closed():
                return
            if generation != self._active_session_generation:
                return
            if self._client is not client:
                return
            advertisement_generation = self._advertisement_generation
            loop.call_soon_threadsafe(
                self._request_disconnect,
                advertisement_generation,
            )

        return _callback

    def _make_notification_handler(
        self,
        generation: int,
        expected_client: BleakClient,
        setup_deadline: RuntimeSetupDeadline | None = None,
    ) -> Callable[[BleakGATTCharacteristic, bytearray], None]:
        return make_notify_handler(setup_deadline, self, generation, expected_client)

    def _notification_handler(
        self,
        characteristic: BleakGATTCharacteristic,
        data: bytearray,
    ) -> None:
        if self._observer is not None:
            self._observer.emit(
                "notification_received", self._active_session_generation, bytes(data)
            )
        del characteristic
        self._statistics = replace(
            self._statistics,
            notifications=self._statistics.notifications + 1,
        )
        discarded_bytes_before = self._decoder.discarded_bytes
        discarded_before = self._decoder.discarded_frames
        packets = self._decoder.feed(data)
        discarded_bytes = self._decoder.discarded_bytes - discarded_bytes_before
        discarded = self._decoder.discarded_frames - discarded_before
        if discarded_bytes or discarded:
            self._statistics = replace(
                self._statistics,
                parser_discards=self._statistics.parser_discards + discarded_bytes,
                protocol_errors=self._statistics.protocol_errors + discarded,
            )

        for packet in packets:
            now = self._loop_time()
            self._last_packet_monotonic = now
            self._last_packet_at = _utcnow()
            self._statistics = replace(
                self._statistics,
                valid_packets=self._statistics.valid_packets + 1,
            )
            if isinstance(packet, StatusData):
                self._status = packet
                self._status_monotonic = now
                self._status_version += 1
                self._session_status_notification_count += 1
                poll_id = self._runtime_status_poll_id
                if (
                    poll_id is not None
                    and self._runtime_status_poll_generation
                    == self._active_session_generation
                ):
                    self._runtime_status_poll_response_id = poll_id
                if (
                    self._output_blocked_until_version is not None
                    and self._status_version >= self._output_blocked_until_version
                ):
                    self._output_blocked_until_version = None
                pending_output = self._pending_output_transaction
                if pending_output is not None:
                    if (
                        pending_output.session_generation
                        != self._active_session_generation
                    ):
                        self._observe_transaction(
                            "transaction_abandoned",
                            pending_output,
                            reason="session_changed",
                        )
                        self._pending_output_transaction = None
                    elif now > pending_output.confirm_deadline_monotonic:
                        self._observe_transaction(
                            "transaction_timed_out",
                            pending_output,
                            reason="telemetry_after_deadline",
                        )
                        self._pending_output_transaction = None
                        self._output_blocked_until_version = self._status_version + 1
                    elif (
                        self._status_version > pending_output.source_version
                        and not status_write_validation_errors(
                            self._runtime_model_support().profile, packet
                        )
                        and packet.dc_enabled == pending_output.target_dc
                        and packet.ac_enabled == pending_output.target_ac
                        and packet.light_enabled == pending_output.target_light
                    ):
                        if pending_output.phase is TransactionPhase.SENDING:
                            self._observe_transaction(
                                "telemetry_match_pending_submission",
                                pending_output,
                                reason="matching_validated_telemetry",
                            )
                        elif (
                            pending_output.phase
                            is TransactionPhase.AWAITING_CONFIRMATION
                        ):
                            self._observe_transaction(
                                "transaction_confirmed",
                                pending_output,
                                reason="matching_validated_telemetry",
                            )
                        self._pending_output_transaction = (
                            None
                            if pending_output.phase
                            is TransactionPhase.AWAITING_CONFIRMATION
                            else replace(
                                pending_output, phase=TransactionPhase.CONFIRMED
                            )
                        )
                    elif pending_output.phase is TransactionPhase.CONFIRMED:
                        self._observe_transaction(
                            "telemetry_mismatch",
                            pending_output,
                            reason="unconfirmed_or_contradictory",
                        )
                        self._pending_output_transaction = replace(
                            pending_output, phase=TransactionPhase.SENDING
                        )
                    else:
                        self._observe_transaction(
                            "telemetry_mismatch",
                            pending_output,
                            reason="unconfirmed_or_contradictory",
                        )
                self._ready_event.set()
                self._hil_status_event.set()
                self._mark_functionally_healthy(
                    self._active_session_generation,
                    self._runtime_status_poll_id,
                )
            elif isinstance(packet, SettingsData):
                previous_settings = self._settings
                if previous_settings is not None and (
                    previous_settings.hardware_version != packet.hardware_version
                    or previous_settings.raw_hardware_version
                    != packet.raw_hardware_version
                    or previous_settings.firmware_version != packet.firmware_version
                    or previous_settings.raw_firmware_version
                    != packet.raw_firmware_version
                ):
                    self._revoke_hil_grants()
                self._settings = packet
                self._settings_monotonic = now
                self._session_hardware_revision = (
                    packet.hardware_version,
                    packet.raw_hardware_version,
                )
                self._persist_model_identity_if_validated()
                self._settings_version += 1
                if (
                    self._settings_blocked_until_version is not None
                    and self._settings_version >= self._settings_blocked_until_version
                ):
                    self._settings_blocked_until_version = None
                pending_settings = self._pending_settings_transaction
                if pending_settings is not None:
                    if (
                        pending_settings.session_generation
                        != self._active_session_generation
                    ):
                        self._observe_transaction(
                            "transaction_abandoned",
                            pending_settings,
                            reason="session_changed",
                        )
                        self._pending_settings_transaction = None
                    elif now > pending_settings.confirm_deadline_monotonic:
                        self._observe_transaction(
                            "transaction_timed_out",
                            pending_settings,
                            reason="telemetry_after_deadline",
                        )
                        self._pending_settings_transaction = None
                        self._settings_blocked_until_version = (
                            self._settings_version + 1
                        )
                    elif (
                        self._settings_version > pending_settings.source_version
                        and not settings_write_validation_errors(
                            self._runtime_model_support().profile, packet
                        )
                        and packet == pending_settings.target
                    ):
                        if pending_settings.phase is TransactionPhase.SENDING:
                            self._observe_transaction(
                                "telemetry_match_pending_submission",
                                pending_settings,
                                reason="matching_validated_telemetry",
                            )
                        elif (
                            pending_settings.phase
                            is TransactionPhase.AWAITING_CONFIRMATION
                        ):
                            self._observe_transaction(
                                "transaction_confirmed",
                                pending_settings,
                                reason="matching_validated_telemetry",
                            )
                        self._pending_settings_transaction = (
                            None
                            if pending_settings.phase
                            is TransactionPhase.AWAITING_CONFIRMATION
                            else replace(
                                pending_settings, phase=TransactionPhase.CONFIRMED
                            )
                        )
                    elif pending_settings.phase is TransactionPhase.CONFIRMED:
                        self._observe_transaction(
                            "telemetry_mismatch",
                            pending_settings,
                            reason="unconfirmed_or_contradictory",
                        )
                        self._pending_settings_transaction = replace(
                            pending_settings, phase=TransactionPhase.SENDING
                        )
                    else:
                        self._observe_transaction(
                            "telemetry_mismatch",
                            pending_settings,
                            reason="unconfirmed_or_contradictory",
                        )
            elif isinstance(packet, DeviceNameData) and packet.name:
                self._advertised_name = packet.name
                self._observe_model_identity(packet.name.strip())

        if self._observer is not None:
            latest_status = next(
                (
                    packet
                    for packet in reversed(packets)
                    if isinstance(packet, StatusData)
                ),
                None,
            )
            self._observer.emit(
                "notification_decoded",
                self._active_session_generation,
                packet_types=tuple(type(packet).__name__ for packet in packets),
                status_measurement=(
                    {
                        "battery": latest_status.battery_percent,
                        "input_power": latest_status.input_power_w,
                        "output_power": latest_status.output_power_w,
                        "remaining_time": latest_status.remaining_minutes,
                    }
                    if latest_status is not None
                    else None
                ),
                profile=self._runtime_model_support().profile,
                hardware_revision=(
                    self._session_hardware_revision[0]
                    if self._session_hardware_revision is not None
                    else None
                ),
                discarded_frames=discarded,
                discarded_bytes=discarded_bytes,
            )
        if packets or discarded or discarded_bytes:
            self._reported_freshness = self._freshness(self._loop_time())
            self._wake_maintenance_loop()
            self._emit_update()

    async def _write_frame_unlocked(
        self, frame: bytes, *, observation_id: str | None = None
    ) -> None:
        client = self._client
        characteristic = self._write_characteristic
        active_generation = self._active_session_generation
        if (
            not self._connected
            or client is None
            or not client.is_connected
            or characteristic is None
            or active_generation is None
        ):
            if self._observer is not None:
                self._observer.emit(
                    "write",
                    "write_rejected",
                    active_generation,
                    transaction_id=observation_id,
                    frame=frame,
                )
            raise NotConnectedError("The ALLPOWERS device is not connected")

        if self._observer is not None:
            self._observer.emit(
                "write",
                "write_attempt",
                active_generation,
                transaction_id=observation_id,
                frame=frame,
                write_with_response=_write_with_response(characteristic),
            )
        try:
            async with asyncio.timeout(WRITE_TIMEOUT):
                await client.write_gatt_char(
                    characteristic,
                    frame,
                    response=_write_with_response(characteristic),
                )
            if not session_matches(self, active_generation, client):
                raise NotConnectedError("The ALLPOWERS device session changed")
            if self._observer is not None:
                self._observer.emit(
                    "write",
                    "write_ok",
                    active_generation,
                    transaction_id=observation_id,
                )
        except (TimeoutError, *BLEAK_RETRY_EXCEPTIONS) as ex:
            if self._observer is not None:
                self._observer.emit(
                    "write",
                    "write_error",
                    active_generation,
                    transaction_id=observation_id,
                    error_type=type(ex).__name__,
                    reason_category="transport_failure",
                )
            self._statistics = replace(
                self._statistics,
                write_errors=self._statistics.write_errors + 1,
            )
            check_setup_deadline(getattr(self, "_runtime_setup_deadline", None))
            if session_matches(self, active_generation, client):
                self._last_error = f"{type(ex).__name__}: {ex}"
                if self._disconnect_reason_category is None:
                    self._disconnect_reason_category = "write_failure"
                self._request_disconnect(self._advertisement_generation)
                self._emit_update()
            raise
        except (Exception, asyncio.CancelledError) as ex:
            if self._observer is not None:
                self._observer.emit(
                    "write_unexpected_error",
                    active_generation,
                    transaction_id=observation_id,
                    error_type=type(ex).__name__,
                    session_changed=isinstance(ex, NotConnectedError),
                    cancelled=isinstance(ex, asyncio.CancelledError),
                )
            raise

    def _schedule_status_refresh(self) -> None:
        if self._refresh_task is not None:
            self._refresh_task.cancel()
        self._refresh_task = asyncio.create_task(
            self._delayed_status_refresh(),
            name=f"allpowers-command-refresh-{self.address}",
        )

    async def _delayed_status_refresh(self) -> None:
        try:
            await asyncio.sleep(COMMAND_REFRESH_DELAY)
            await self.async_request_status()
        except asyncio.CancelledError:
            raise
        except (NotConnectedError, TimeoutError, *BLEAK_RETRY_EXCEPTIONS):
            return
        finally:
            if self._refresh_task is asyncio.current_task():
                self._refresh_task = None

    async def _maintenance_loop(self) -> None:
        while not self._stop_event.is_set() and self._runtime_failure_reason is None:
            if self._runtime_recovery_in_progress:
                await self._runtime_recovery_done.wait()
                continue
            if not self._connected:
                await self._wait_for_maintenance_wakeup(timeout=None)
                continue

            now = self._loop_time()
            action_taken = False
            maintenance_poll_id: int | None = None
            self._emit_freshness_change(now)

            packet_reference = self._last_packet_monotonic or self._connected_monotonic
            if (
                packet_reference is not None
                and now - packet_reference > self._options.watchdog_timeout
            ):
                self._statistics = replace(
                    self._statistics,
                    watchdog_resets=self._statistics.watchdog_resets + 1,
                    transport_watchdog_resets=(
                        self._statistics.transport_watchdog_resets + 1
                    ),
                )
                await self.async_reconnect("Transport watchdog expired")
                action_taken = True

            if not action_taken:
                status_reference = self._status_monotonic or self._connected_monotonic
                if (
                    status_reference is not None
                    and now - status_reference > self._options.watchdog_timeout
                ):
                    self._statistics = replace(
                        self._statistics,
                        watchdog_resets=self._statistics.watchdog_resets + 1,
                        telemetry_watchdog_resets=(
                            self._statistics.telemetry_watchdog_resets + 1
                        ),
                    )
                    await self.async_reconnect("Telemetry watchdog expired")
                    action_taken = True

            if not action_taken:
                keepalive_deadline = self._settings_keepalive_deadline(now)
                if keepalive_deadline is not None and keepalive_deadline <= now:
                    session_generation = self._active_session_generation
                    self._last_settings_keepalive_attempt_monotonic = now
                    if session_generation is not None:
                        try:
                            await self.async_send_settings_keepalive(
                                expected_session_generation=session_generation
                            )
                        except StateUnavailableError as ex:
                            _LOGGER.debug(
                                "Automatic settings keepalive for %s needs a fresh "
                                "settings snapshot: %s",
                                self.address,
                                ex,
                            )
                            support = self._runtime_model_support()
                            if (
                                self._connected
                                and (
                                    self._active_session_generation
                                    == session_generation
                                )
                                and (
                                    support.capabilities.write_settings_keepalive
                                    or self._settings_keepalive_authorization_pending(
                                        support
                                    )
                                )
                            ):
                                reference = (
                                    self._last_settings_keepalive_monotonic
                                    or self._settings_monotonic
                                    or self._connected_monotonic
                                )
                                settings_are_stale_or_missing = (
                                    self._settings is None
                                    or self._settings_monotonic is None
                                    or now - self._settings_monotonic
                                    > self._options.settings_stale_timeout
                                )
                                settings_confirmation_unavailable = (
                                    self._pending_settings_transaction is not None
                                    or self._settings_blocked_until_version is not None
                                )
                                if (
                                    reference is not None
                                    and (
                                        now - reference
                                        >= self._options.settings_keepalive_interval
                                    )
                                    and (
                                        support.capabilities.write_settings_keepalive
                                        or settings_are_stale_or_missing
                                        or settings_confirmation_unavailable
                                    )
                                ):
                                    await self.async_reconnect(
                                        "Settings confirmation unavailable; renewing BLE session",
                                        expected_session_generation=session_generation,
                                    )
                                else:
                                    previous_status_request_at = (
                                        self._last_status_request_monotonic
                                    )
                                    try:
                                        maintenance_poll_id = await self._request_maintenance_status(
                                            expected_session_generation=session_generation
                                        )
                                    except (
                                        NotConnectedError,
                                        TimeoutError,
                                        *BLEAK_RETRY_EXCEPTIONS,
                                    ) as refresh_ex:
                                        _LOGGER.debug(
                                            "Settings keepalive recovery status request failed "
                                            "for %s: %s",
                                            self.address,
                                            refresh_ex,
                                        )
                                    finally:
                                        if (
                                            self._connected
                                            and self._active_session_generation
                                            == session_generation
                                        ):
                                            status_request_at = (
                                                self._last_status_request_monotonic
                                            )
                                            cooldown_anchor = self._loop_time()
                                            if status_request_at is not None and (
                                                status_request_at
                                                != previous_status_request_at
                                                or status_request_at == cooldown_anchor
                                            ):
                                                cooldown_anchor = status_request_at
                                            retry_delay = min(
                                                self._options.status_interval,
                                                _SETTINGS_KEEPALIVE_RETRY_MAX_DELAY,
                                            )
                                            self._settings_keepalive_retry_not_before_monotonic = (
                                                cooldown_anchor + retry_delay
                                            )
                        except (
                            NotConnectedError,
                            TimeoutError,
                            *BLEAK_RETRY_EXCEPTIONS,
                        ) as ex:
                            if (
                                self._connected
                                and self._active_session_generation
                                == session_generation
                            ):
                                retry_delay = min(
                                    self._options.status_interval,
                                    _SETTINGS_KEEPALIVE_RETRY_MAX_DELAY,
                                )
                                self._settings_keepalive_retry_not_before_monotonic = (
                                    self._loop_time() + retry_delay
                                )
                            _LOGGER.debug(
                                "Automatic settings keepalive failed for %s: %s",
                                self.address,
                                ex,
                            )
                    action_taken = True

            if not action_taken and (
                self._last_status_request_monotonic is None
                or now - self._last_status_request_monotonic
                >= self._options.status_interval
            ):
                try:
                    maintenance_poll_id = await self._request_maintenance_status()
                except (NotConnectedError, TimeoutError, *BLEAK_RETRY_EXCEPTIONS):
                    pass
                action_taken = True

            generation = self._active_session_generation
            if (
                generation is not None
                and maintenance_poll_id is not None
                and self._runtime_status_poll_id == maintenance_poll_id
                and self._runtime_status_poll_generation == generation
                and self._runtime_status_poll_write_completed_id == maintenance_poll_id
            ):
                self._runtime_status_poll_cycle_completed_id = maintenance_poll_id
                self._mark_functionally_healthy(
                    generation,
                    maintenance_poll_id,
                )

            wait_reference = self._loop_time()
            next_deadline = (
                self._next_maintenance_deadline(wait_reference)
                if self._connected
                else None
            )
            timeout: float | None = None
            if next_deadline is not None:
                timeout = max(0.001, next_deadline - wait_reference)
            await self._wait_for_maintenance_wakeup(timeout)

    async def _request_maintenance_status(
        self,
        *,
        expected_session_generation: int | None = None,
    ) -> int:
        """Track a maintenance poll for functional-recovery evidence."""
        generation = (
            expected_session_generation
            if expected_session_generation is not None
            else self._active_session_generation
        )
        if generation is None:
            raise NotConnectedError("No active BLE session for maintenance poll")
        self._runtime_status_poll_counter += 1
        poll_id = self._runtime_status_poll_counter
        try:
            await self.async_request_status(
                expected_session_generation=generation,
                _maintenance_poll_id=poll_id,
            )
        except BaseException:
            self._clear_runtime_status_poll(poll_id)
            raise
        return poll_id

    def _arm_runtime_status_poll(self, poll_id: int, generation: int | None) -> None:
        """Bind functional-health evidence to a poll at the locked write boundary."""
        self._runtime_status_poll_id = poll_id
        self._runtime_status_poll_generation = generation
        self._runtime_status_poll_write_completed_id = None
        self._runtime_status_poll_response_id = None
        self._runtime_status_poll_cycle_completed_id = None

    def _clear_runtime_status_poll(self, poll_id: int | None = None) -> None:
        """Discard poll evidence, optionally only when it belongs to one attempt."""
        if poll_id is not None and self._runtime_status_poll_id != poll_id:
            return
        self._runtime_status_poll_id = None
        self._runtime_status_poll_generation = None
        self._runtime_status_poll_write_completed_id = None
        self._runtime_status_poll_response_id = None
        self._runtime_status_poll_cycle_completed_id = None

    def _mark_functionally_healthy(
        self,
        generation: int | None,
        poll_id: int | None,
    ) -> None:
        """Record a full maintenance poll/response on a healthy live runtime."""
        if (
            generation is None
            or poll_id is None
            or generation != self._active_session_generation
            or self._runtime_failure_reason is not None
            or poll_id != self._runtime_status_poll_id
            or generation != self._runtime_status_poll_generation
            or poll_id != self._runtime_status_poll_write_completed_id
            or poll_id != self._runtime_status_poll_response_id
            or poll_id != self._runtime_status_poll_cycle_completed_id
            or self._functional_health_generation == generation
            or not self.is_connected
            or not self._ready_event.is_set()
            or self._status is None
            or self._status_monotonic is None
            or self._connection_task is None
            or self._connection_task.done()
            or self._maintenance_task is None
            or self._maintenance_task.done()
        ):
            return

        self._functional_health_generation = generation
        self._functional_recovery_count += 1
        self._runtime_failure_count = 0
        self._clear_runtime_status_poll(poll_id)
        self._functional_health_event.set()
        _LOGGER.info("ALLPOWERS BLE runtime passed functional maintenance check")
        self._emit_update()

    def _wake_maintenance_loop(self) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            self._maintenance_wakeup.set()
            return
        loop.call_soon_threadsafe(self._maintenance_wakeup.set)

    async def _wait_for_maintenance_wakeup(self, timeout: float | None) -> None:
        stop_wait = asyncio.create_task(self._stop_event.wait())
        wake_wait = asyncio.create_task(self._maintenance_wakeup.wait())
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
                self._maintenance_wakeup.clear()
        finally:
            for task in (stop_wait, wake_wait):
                if not task.done():
                    task.cancel()
            await asyncio.gather(stop_wait, wake_wait, return_exceptions=True)

    def _next_maintenance_deadline(self, now: float) -> float | None:
        deadlines: list[float] = []

        status_reference = self._status_monotonic or self._connected_monotonic
        if status_reference is not None:
            deadlines.append(status_reference + self._options.watchdog_timeout)

        packet_reference = self._last_packet_monotonic or self._connected_monotonic
        if packet_reference is not None:
            deadlines.append(packet_reference + self._options.watchdog_timeout)

        if self._last_status_request_monotonic is None:
            deadlines.append(now)
        else:
            deadlines.append(
                self._last_status_request_monotonic + self._options.status_interval
            )

        keepalive_deadline = self._settings_keepalive_deadline(now)
        if keepalive_deadline is not None:
            deadlines.append(keepalive_deadline)

        if self._status_monotonic is not None:
            status_freshness_deadline = (
                self._status_monotonic + self._options.stale_timeout
            )
            if now <= status_freshness_deadline:
                deadlines.append(status_freshness_deadline)

        if self._settings_monotonic is not None:
            settings_freshness_deadline = (
                self._settings_monotonic + self._options.settings_stale_timeout
            )
            if now <= settings_freshness_deadline:
                deadlines.append(settings_freshness_deadline)

        return min(deadlines)

    def _settings_keepalive_deadline(self, now: float) -> float | None:
        if not self._options.settings_keepalive:
            return None
        support = self._runtime_model_support()
        if not support.capabilities.write_settings_keepalive and (
            not self._settings_keepalive_authorization_pending(support)
        ):
            return None

        should_send_initial = (
            self._initial_settings_keepalive_pending
            and self._settings is not None
            and self._settings_monotonic is not None
            and now - self._settings_monotonic <= self._options.settings_stale_timeout
        )
        if should_send_initial:
            assert self._settings_monotonic is not None
            deadline = self._settings_monotonic
        else:
            reference = (
                self._last_settings_keepalive_monotonic
                or self._settings_monotonic
                or self._connected_monotonic
            )
            if reference is None:
                return None
            deadline = reference + self._options.settings_keepalive_interval

        retry_not_before = self._settings_keepalive_retry_not_before_monotonic
        if retry_not_before is not None:
            return max(deadline, retry_not_before)
        return deadline

    def _settings_keepalive_authorization_pending(
        self,
        support: ModelSupport | None = None,
    ) -> bool:
        """Return whether a supported candidate still lacks live identity evidence."""
        current_support = support or self._runtime_model_support()
        if not current_support.supported:
            return False
        identity = canonical_model_identity(self._device_identity)
        if self._identity_conflicted or identity is None:
            return True
        return self._session_hardware_revision is None and identity in {
            "R600",
            "VOLIX P1800",
        }

    async def _sleep_until_retry(self, delay: float) -> None:
        await self._wait_for_retry_trigger(
            after_generation=self._advertisement_generation,
            timeout=delay,
        )

    async def _wait_for_retry_trigger(
        self,
        *,
        after_generation: int,
        timeout: float,
    ) -> bool:
        """Wait for a newer advertisement or a bounded fallback timeout."""
        deadline = self._loop_time() + max(0.0, timeout)
        while not self._stop_event.is_set():
            if self._advertisement_generation > after_generation:
                return True

            self._advertisement_event.clear()
            if self._advertisement_generation > after_generation:
                return True

            remaining = deadline - self._loop_time()
            if remaining <= 0:
                return False

            try:
                async with asyncio.timeout(remaining):
                    await self._advertisement_event.wait()
            except TimeoutError:
                return False

        return False

    def _fresh_ble_device(self) -> BLEDevice | None:
        return bluetooth.async_ble_device_from_address(
            self._hass, self.address, connectable=True
        )

    def _loop_time(self) -> float:
        return monotonic()

    def _retry_delay_with_jitter(self, delay: float) -> float:
        """Return a bounded reconnect delay with symmetric jitter."""
        bounded_delay = min(max(0.0, delay), self._options.reconnect_max_delay)
        jitter_span = bounded_delay * _RECONNECT_JITTER_RATIO
        jitter = self._reconnect_jitter(-jitter_span, jitter_span)
        return min(
            max(0.0, bounded_delay + jitter),
            self._options.reconnect_max_delay,
        )

    def _should_publish_rssi(self, rssi: int | None) -> bool:
        """Throttle RSSI-only updates while preserving meaningful changes."""
        if rssi is None:
            should_publish = self._last_published_rssi is not None
            if should_publish:
                self._last_published_rssi = None
                self._last_rssi_publish_monotonic = self._loop_time()
            return should_publish

        now = self._loop_time()
        if self._last_published_rssi is None:
            self._last_published_rssi = rssi
            self._last_rssi_publish_monotonic = now
            return True

        if abs(rssi - self._last_published_rssi) >= _RSSI_UPDATE_MIN_DELTA:
            self._last_published_rssi = rssi
            self._last_rssi_publish_monotonic = now
            return True

        last_publish = self._last_rssi_publish_monotonic
        if last_publish is not None and now - last_publish >= _RSSI_UPDATE_MAX_INTERVAL:
            self._last_published_rssi = rssi
            self._last_rssi_publish_monotonic = now
            return True
        return False

    def _freshness(self, now: float) -> tuple[bool, bool]:
        status_is_fresh = (
            self._connected
            and self._status_monotonic is not None
            and now - self._status_monotonic <= self._options.stale_timeout
        )
        settings_are_fresh = (
            self._connected
            and self._settings_monotonic is not None
            and now - self._settings_monotonic <= self._options.settings_stale_timeout
        )
        return status_is_fresh, settings_are_fresh

    def _emit_freshness_change(self, now: float) -> None:
        freshness = self._freshness(now)
        if freshness == self._reported_freshness:
            return
        self._reported_freshness = freshness
        self._emit_update()

    def _record_settings_write_activity(self, now: float) -> None:
        self._last_settings_keepalive_monotonic = now
        self._last_settings_keepalive_attempt_monotonic = None
        self._settings_keepalive_retry_not_before_monotonic = None
        self._initial_settings_keepalive_pending = False

    def _emit_update(self) -> None:
        callback = self._update_callback
        if callback is None:
            return
        try:
            callback()
        except Exception:
            _LOGGER.exception(
                "ALLPOWERS BLE update callback failed; preserving runtime safety actions"
            )

    def _record_connection_failure(
        self, stage: str, generation: int | None, error: BaseException
    ) -> None:
        if stage == "initial_status_request" and not self._disconnect_reason_category:
            self._disconnect_reason_category = "write_failure"
        self._last_error = f"{type(error).__name__}: {stage}"
        ObserverSlot.report_failure(self._observer, _LOGGER, generation, stage, error)


async def async_probe_device(
    hass: HomeAssistant,
    *,
    address: str,
    advertised_name: str,
    timeout: float,
    observer: ClientObserver | None = None,
) -> ProbeResult:
    """Use HA's existing GATT probe, with optional read-only observations."""
    slot = ObserverSlot(observer) if observer is not None else None
    generation = 1
    normalized_address = address.upper()
    support = identify_model(advertised_name)
    if slot is not None:
        slot.emit(
            "connection",
            "model_profile_selected",
            generation,
            profile=support.profile,
            classification=support.classification,
        )
    if not support.supported:
        raise UnsupportedDeviceError(support.reason or "Unsupported model")

    def fresh_device() -> BLEDevice | None:
        return bluetooth.async_ble_device_from_address(
            hass, normalized_address, connectable=True
        )

    if slot is not None:
        slot.emit("connection", "connect_attempt", generation)
    device = fresh_device()
    if device is None:
        if slot is not None:
            slot.emit(
                "connection",
                "connect_failed",
                generation,
                stage="device_selection",
                error_type="DeviceNotFoundError",
            )
        raise DeviceNotFoundError(
            f"No connectable Bluetooth adapter or proxy can reach {normalized_address}"
        )

    def fresh_device_for_retry() -> BLEDevice:
        return fresh_device() or device

    deadline = monotonic() + timeout

    def remaining(stage: str) -> float:
        del stage
        return max(0.001, deadline - monotonic())

    try:
        async with asyncio.timeout(remaining("connection")):
            client = await establish_connection(
                brc.BleakClientWithServiceCache,
                device,
                advertised_name,
                max_attempts=CONNECTION_ATTEMPTS,
                ble_device_callback=fresh_device_for_retry,
                use_services_cache=True,
            )
    except BaseException as ex:
        if slot is not None:
            slot.emit(
                "connection",
                "connect_failed",
                generation,
                stage="gatt_connection",
                error_type=type(ex).__name__,
            )
        if isinstance(ex, TimeoutError):
            raise ProbeConnectionTimeoutError(
                f"Probe connection timed out for {normalized_address}"
            ) from ex
        raise

    if slot is not None:
        slot.emit("route_connected", generation, connected_route(client))
        slot.emit("connection", "connected", generation)

    decoder = NotificationStreamDecoder()
    status: StatusData | None = None
    settings: SettingsData | None = None
    status_event = asyncio.Event()
    notify_characteristic: BleakGATTCharacteristic | None = None
    notify_started = False
    probe_transaction_id: str | None = None

    def notification_handler(
        characteristic: BleakGATTCharacteristic,
        data: bytearray,
    ) -> None:
        nonlocal status, settings
        del characteristic
        if slot is not None:
            slot.emit(
                "notification_received",
                generation,
                bytes(data),
                transaction_id=probe_transaction_id,
            )
        discarded_before = decoder.discarded_frames
        bytes_before = decoder.discarded_bytes
        packets = decoder.feed(data)
        if slot is not None:
            slot.emit(
                "notification_decoded",
                generation,
                packet_types=tuple(type(packet).__name__ for packet in packets),
                profile=support.profile,
                hardware_revision=None,
                discarded_frames=decoder.discarded_frames - discarded_before,
                discarded_bytes=decoder.discarded_bytes - bytes_before,
                transaction_id=probe_transaction_id,
            )
        for packet in packets:
            if isinstance(packet, StatusData):
                status = packet
                if slot is not None:
                    slot.emit(
                        "probe_record",
                        "probe_status_received",
                        generation,
                        transaction_id=probe_transaction_id,
                    )
                status_event.set()
            elif isinstance(packet, SettingsData):
                settings = packet
                if slot is not None:
                    slot.emit("probe_record", "probe_settings_received", generation)

    try:
        try:
            notify_characteristic, write_characteristic = _required_characteristics(
                client
            )
        except UnsupportedDeviceError as ex:
            if slot is not None:
                slot.emit(
                    "probe_record",
                    "probe_gatt_rejected",
                    generation,
                    reason_category="missing_characteristics",
                )
            raise ProbeGattValidationError(str(ex)) from ex
        if slot is not None:
            slot.emit("probe_record", "probe_gatt_validated", generation)

        try:
            async with asyncio.timeout(remaining("notify")):
                await client.start_notify(notify_characteristic, notification_handler)
            notify_started = True
        except BaseException as ex:
            if slot is not None:
                slot.emit(
                    "probe_record",
                    "probe_notify_failed",
                    generation,
                    reason_category=(
                        "timeout" if isinstance(ex, TimeoutError) else "error"
                    ),
                )
            if isinstance(ex, TimeoutError):
                raise ProbeNotificationSetupError(
                    f"Probe notification setup timed out for {normalized_address}"
                ) from ex
            if isinstance(ex, BLEAK_RETRY_EXCEPTIONS):
                raise ProbeNotificationSetupError(
                    f"Probe notification setup failed for {normalized_address}: {ex}"
                ) from ex
            raise
        if slot is not None:
            slot.emit("probe_record", "probe_notify_started", generation)

        frame = encode_status_request()
        with_response = _write_with_response(write_characteristic)
        if slot is not None:
            probe_transaction_id = slot.transaction_id()
        if slot is not None:
            slot.emit(
                "write",
                "write_attempt",
                generation,
                transaction_id=probe_transaction_id,
                frame=frame,
                write_with_response=with_response,
            )
        try:
            async with asyncio.timeout(remaining("status_request")):
                await client.write_gatt_char(
                    write_characteristic,
                    frame,
                    response=with_response,
                )
        except BaseException as ex:
            if slot is not None:
                slot.emit(
                    "write",
                    "write_error",
                    generation,
                    transaction_id=probe_transaction_id,
                    error_type=type(ex).__name__,
                    reason_category=(
                        "timeout" if isinstance(ex, TimeoutError) else "write_failure"
                    ),
                )
            if isinstance(ex, TimeoutError):
                raise ProbeNotificationSetupError(
                    f"Probe status request timed out for {normalized_address}"
                ) from ex
            if isinstance(ex, BLEAK_RETRY_EXCEPTIONS):
                raise ProbeNotificationSetupError(
                    f"Probe status request failed for {normalized_address}: {ex}"
                ) from ex
            raise
        if slot is not None:
            slot.emit(
                "write",
                "write_ok",
                generation,
                transaction_id=probe_transaction_id,
            )

        try:
            async with asyncio.timeout(remaining("status")):
                await status_event.wait()
        except TimeoutError as ex:
            if slot is not None:
                slot.emit("probe_record", "probe_status_timeout", generation)
            raise ProbeStatusTimeoutError(
                f"Probe status timed out for {normalized_address}"
            ) from ex

        if status is None:  # pragma: no cover - event invariant
            raise TimeoutError("Status event was set without a status frame")
        resolved_support = identify_model(
            advertised_name,
            hardware_version=settings.hardware_version if settings else None,
            raw_hardware_version=(settings.raw_hardware_version if settings else None),
        )
        return ProbeResult(
            status=status,
            settings=settings,
            model_support=resolved_support,
        )
    finally:
        if client.is_connected:
            try:
                if notify_started and notify_characteristic is not None:
                    try:
                        stop_notify = getattr(client, "stop_notify", None)
                        if callable(stop_notify):
                            async with asyncio.timeout(WRITE_TIMEOUT):
                                await stop_notify(notify_characteristic)
                            if slot is not None:
                                slot.emit(
                                    "probe_record", "probe_notify_stopped", generation
                                )
                    except Exception:
                        if slot is not None:
                            slot.emit(
                                "probe_record",
                                "probe_notify_stop_failed",
                                generation,
                            )
                        _LOGGER.debug(
                            "Probe notification cleanup failed for %s",
                            normalized_address,
                            exc_info=True,
                        )
            finally:
                try:
                    async with asyncio.timeout(WRITE_TIMEOUT):
                        await client.disconnect()
                    if slot is not None:
                        slot.emit(
                            "connection",
                            "disconnected",
                            generation,
                            stage="probe_cleanup",
                        )
                except Exception:
                    if slot is not None:
                        slot.emit(
                            "probe_record",
                            "probe_disconnect_failed",
                            generation,
                        )
                    _LOGGER.debug(
                        "Probe disconnect failed for %s",
                        normalized_address,
                        exc_info=True,
                    )


def _required_characteristics(
    client: BleakClient,
) -> tuple[BleakGATTCharacteristic, BleakGATTCharacteristic]:
    services = client.services
    service = services.get_service(SERVICE_UUID)
    if service is None:
        raise UnsupportedDeviceError(f"Required service {SERVICE_UUID} is missing")
    # Resolve within FFF0, not from the collection (which may contain duplicate
    # UUIDs in unrelated services).
    notify_characteristic = service.get_characteristic(NOTIFY_UUID)
    write_characteristic = service.get_characteristic(WRITE_UUID)
    if notify_characteristic is None or write_characteristic is None:
        raise UnsupportedDeviceError(
            f"Required characteristics {NOTIFY_UUID} and {WRITE_UUID} are missing"
        )
    if not {"notify", "indicate"}.intersection(notify_characteristic.properties):
        raise UnsupportedDeviceError(
            f"Required characteristic {NOTIFY_UUID} must support notify or indicate"
        )
    _write_with_response(write_characteristic)
    return notify_characteristic, write_characteristic


def _write_with_response(characteristic: BleakGATTCharacteristic) -> bool:
    """Select a supported GATT write mode, preferring acknowledged writes."""
    properties = characteristic.properties
    if "write" in properties:
        return True
    if "write-without-response" in properties:
        return False
    raise UnsupportedDeviceError(
        f"Required characteristic {WRITE_UUID} must support write or "
        "write-without-response"
    )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)
