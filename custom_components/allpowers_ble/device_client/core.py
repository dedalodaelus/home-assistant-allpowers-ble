"""HA-independent BLE device client and sole runtime state owner."""

from __future__ import annotations
import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from random import Random
from typing import Any, Literal
from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
import bleak_retry_connector as brc
from bleak_retry_connector import establish_connection
from .constants import COMMAND_REFRESH_DELAY, CONNECTION_ATTEMPTS, WRITE_TIMEOUT
from .observer import ClientObserver, ObserverSlot, TransactionObservation
from .decisions.transactions import (
    PendingOutputTransaction,
    PendingSettingsTransaction,
    SnapshotReadinessDecision,
)
from .setup import RuntimeSetupDeadline
from .model_support import (
    ModelFeature,
    ModelSupport,
    model_feature_capability,
)
from .models import ConnectionFailureOutcome, ConnectionStatistics, DisconnectReason
from .options import ConnectionOptions
from ..protocol import (
    NotificationStreamDecoder,
    SettingsData,
    StatusData,
    WorkMode,
    encode_output_control,
    encode_settings_control,
    settings_write_validation_errors,
    status_write_validation_errors,
)
from .models import CandidatePolicy, ConnectedRoute
from .api import DeviceClientPublicAPI
from . import commands as _commands
from . import transactions as _transactions
from . import identity as _identity
from . import supervision as _supervision
from . import connection as _connection
from . import notifications as _notifications
from . import maintenance as _maintenance
from . import acquisition as _acquisition
from . import session as _session
from .transport_release import TransportReleaseState


def _unverified_route(_client: object) -> ConnectedRoute:
    """Return unknown attribution when the consumer has no route adapter."""
    return ConnectedRoute(evidence="no_ha_wrapper")


class AllpowersDeviceClient(DeviceClientPublicAPI):
    """Own one live BLE client, its session state, and serialized commands."""

    def __init__(
        self,
        *,
        address: str,
        advertised_name: str,
        device_identity: str | None = None,
        identity_conflicted: bool = False,
        passive_hint: bool = False,
        passive_hint_callback: Callable[[bool], None] | None = None,
        model_identity_callback: Callable[[str], None] | None = None,
        identity_conflict_callback: Callable[[bool], None] | None = None,
        options: ConnectionOptions,
        device_provider: Callable[[str], BLEDevice | None],
        route_provider: Callable[[object], ConnectedRoute] | None = None,
        hil_candidate_policy_provider: Callable[
            [], Mapping[tuple[str, str, str | None, ModelFeature], CandidatePolicy]
        ]
        | None = None,
        hil_grant_revoker: Callable[[], None] | None = None,
        establish_connection_callback: Callable[..., Awaitable[BleakClient]]
        | None = None,
        bleak_client_factory: Callable[[], type[BleakClient]] | None = None,
        connection_attempts: int = CONNECTION_ATTEMPTS,
        runtime_setup_deadline_factory: Callable[..., RuntimeSetupDeadline]
        | None = None,
        write_timeout: Callable[[], float] | None = None,
        command_refresh_delay: Callable[[], float] | None = None,
        random_factory: Callable[[str], Random] | None = None,
        output_encoder: Callable[..., bytes] | None = None,
        settings_encoder: Callable[..., bytes] | None = None,
        feature_capability: Callable[..., Any] | None = None,
        settings_validator: Callable[..., tuple[str, ...]] | None = None,
        status_validator: Callable[..., tuple[str, ...]] | None = None,
    ) -> None:
        self.address = address.upper()
        self._device_provider = device_provider
        self._route_provider = route_provider or _unverified_route
        self._hil_candidate_policy_provider = hil_candidate_policy_provider or (
            lambda: {}
        )
        self._hil_grant_revoker = hil_grant_revoker or (lambda: None)
        self._establish_connection = (
            establish_connection_callback or establish_connection
        )
        self._bleak_client_factory = bleak_client_factory or (
            lambda: brc.BleakClientWithServiceCache
        )
        self._connection_attempts = connection_attempts
        self._runtime_setup_deadline_factory = (
            runtime_setup_deadline_factory or RuntimeSetupDeadline
        )
        self._write_timeout = write_timeout or (lambda: WRITE_TIMEOUT)
        self._command_refresh_delay = command_refresh_delay or (
            lambda: COMMAND_REFRESH_DELAY
        )
        self._random_factory = random_factory or Random
        self._encode_output_control = output_encoder or encode_output_control
        self._encode_settings_control = settings_encoder or encode_settings_control
        self._model_feature_capability = feature_capability or model_feature_capability
        self._settings_validator = (
            settings_validator or settings_write_validation_errors
        )
        self._status_validator = status_validator or status_write_validation_errors
        self._advertised_name = advertised_name
        self._device_identity = _identity.canonical_initial_identity(
            device_identity, identity_conflicted
        )
        self._identity_conflicted = identity_conflicted
        self._passive_hint = passive_hint
        self._passive_hint_callback = passive_hint_callback
        self._pending_model_identity: str | None = None
        self._pending_model_identity_generation: int | None = None
        self._model_identity_callback = model_identity_callback
        self._identity_conflict_callback = identity_conflict_callback
        self._options = options

        self._initialize_runtime_state()
        self._initialize_snapshot_state()

    def _initialize_runtime_state(self) -> None:
        """Create session ownership, task, and lifecycle synchronization state."""
        self._observer: ObserverSlot | None = None
        self._connected_route: tuple[int, ConnectedRoute] | None = None
        self._disconnect_reason_category: DisconnectReason | None = None
        self._client: BleakClient | None = None
        self._runtime_setup_deadline: RuntimeSetupDeadline | None = None
        self._write_characteristic: BleakGATTCharacteristic | None = None
        self._decoder = NotificationStreamDecoder()
        self._update_callback: Callable[[], None] | None = None

        self._connection_task: asyncio.Task[None] | None = None
        self._maintenance_task: asyncio.Task[None] | None = None
        self._refresh_task: asyncio.Task[None] | None = None
        self._runtime_failure_reason: str | None = None
        self._runtime_failure_count = 0
        self._transport_release_states: dict[int, TransportReleaseState] = {}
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
        self._retry_route_generation = 0
        self._retry_route_key: tuple[str, str] | None = None
        self._retry_not_before_monotonic: float | None = None
        self._ready_event = asyncio.Event()
        self._readiness_changed_event = asyncio.Event()
        self._hil_status_event = asyncio.Event()
        self._maintenance_wakeup = asyncio.Event()
        # One lock owns every operation that mutates or uses the active client.
        self._operation_lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._session_generation_counter = 0
        self._active_session_generation: int | None = None
        self._advertisement_generation = 0
        self._retry_after_route_generation = 0

    def _initialize_snapshot_state(self) -> None:
        """Start all observed device values and pending transactions as unknown."""
        self._connected = False
        self._connected_monotonic: float | None = None
        self._status: StatusData | None = None
        self._settings: SettingsData | None = None
        self._session_hardware_revision: tuple[str | None, int | None] | None = None
        self._status_monotonic: float | None = None
        self._settings_monotonic: float | None = None
        self._status_version = 0
        self._session_status_notification_count = 0
        self._passive_health_marker: tuple[int, int] | None = None
        self._settings_version = 0
        self._last_packet_monotonic: float | None = None
        self._last_status_request_monotonic: float | None = None
        self._status_poll_retry_not_before_monotonic: float | None = None
        self._last_settings_keepalive_monotonic: float | None = None
        self._last_settings_keepalive_attempt_monotonic: float | None = None
        self._settings_keepalive_retry_not_before_monotonic: float | None = None
        self._rssi: int | None = None
        self._last_connected_at: datetime | None = None
        self._last_disconnected_at: datetime | None = None
        self._last_packet_at: datetime | None = None
        self._last_error: str | None = None
        self._connection_failure: ConnectionFailureOutcome | None = None
        self._statistics = ConnectionStatistics()

        self._pending_output_transaction: PendingOutputTransaction | None = None
        self._pending_settings_transaction: PendingSettingsTransaction | None = None
        self._output_blocked_until_version: int | None = None
        self._settings_blocked_until_version: int | None = None
        self._initial_settings_keepalive_pending = self._options.settings_keepalive
        self._reported_freshness = (False, False)
        self._reconnect_jitter = self._random_factory(self.address).uniform
        self._last_published_rssi: int | None = None
        self._last_rssi_publish_monotonic: float | None = None

    async def async_start(self) -> None:
        return await _supervision.async_start(self)

    async def async_stop(self) -> None:
        return await _supervision.async_stop(self)

    async def async_wait_ready(self, timeout: float) -> None:
        return await _supervision.async_wait_ready(self, timeout)

    async def async_set_ac(self, enabled: bool) -> None:
        return await _commands.async_set_ac(self, enabled)

    async def async_set_dc(self, enabled: bool) -> None:
        return await _commands.async_set_dc(self, enabled)

    async def async_set_light(self, enabled: bool) -> None:
        return await _commands.async_set_light(self, enabled)

    async def _async_set_output(
        self,
        feature: ModelFeature,
        *,
        dc: bool | None = None,
        ac: bool | None = None,
        light: bool | None = None,
    ) -> float | None:
        return await _commands._async_set_output(
            self, feature, dc=dc, ac=ac, light=light
        )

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
        return await _commands.async_hil_set_output(
            self,
            feature,
            target,
            expected_generation=expected_generation,
            semantic_validator=semantic_validator,
            expected_model=expected_model,
            expected_hardware=expected_hardware,
            expected_firmware=expected_firmware,
            execution_guard=execution_guard,
        )

    async def async_set_eco(self, enabled: bool) -> None:
        return await _commands.async_set_eco(self, enabled)

    async def async_set_work_mode(self, mode: WorkMode) -> None:
        return await _commands.async_set_work_mode(self, mode)

    async def async_set_eco_timeout(self, hours: int) -> None:
        return await _commands.async_set_eco_timeout(self, hours)

    async def async_set_car_charger(self, enabled: bool) -> None:
        return await _commands.async_set_car_charger(self, enabled)

    async def _async_update_settings(
        self,
        feature: ModelFeature,
        *,
        eco_enabled: bool | None = None,
        work_mode: WorkMode | None = None,
        car_charger_enabled: bool | None = None,
        eco_timeout_hours: int | None = None,
    ) -> float | None:
        return await _commands._async_update_settings(
            self,
            feature,
            eco_enabled=eco_enabled,
            work_mode=work_mode,
            car_charger_enabled=car_charger_enabled,
            eco_timeout_hours=eco_timeout_hours,
        )

    async def async_send_settings_keepalive(
        self,
        *,
        expected_session_generation: int | None = None,
        automatic: bool = False,
    ) -> None:
        return await _commands.async_send_settings_keepalive(
            self,
            expected_session_generation=expected_session_generation,
            automatic=automatic,
        )

    @staticmethod
    def _transaction_observation(
        transaction: PendingOutputTransaction | PendingSettingsTransaction,
    ) -> TransactionObservation:
        return _transactions._transaction_observation(transaction)

    def _pending_observations(
        self,
    ) -> tuple[TransactionObservation | None, TransactionObservation | None]:
        return _transactions._pending_observations(self)

    def attach_observer(self, observer: ClientObserver) -> None:
        return _transactions.attach_observer(self, observer)

    def detach_observer(self, expected_observer: ClientObserver | None) -> None:
        return _transactions.detach_observer(self, expected_observer)

    def finalize_observer(self, expected_observer: ClientObserver | None) -> None:
        return _transactions.finalize_observer(self, expected_observer)

    def _observe_rejection(self, kind: str, reason: str) -> None:
        return _transactions._observe_rejection(self, kind, reason)

    def _observe_transaction(
        self,
        event: str,
        transaction: PendingOutputTransaction | PendingSettingsTransaction,
        *,
        reason: str | None = None,
    ) -> None:
        return _transactions._observe_transaction(
            self, event, transaction, reason=reason
        )

    def _report_pending_observations(self, *, disconnected: bool) -> None:
        return _transactions._report_pending_observations(
            self, disconnected=disconnected
        )

    async def _write_transaction_unlocked(
        self,
        frame: bytes,
        transaction: PendingOutputTransaction | PendingSettingsTransaction,
    ) -> float:
        return await _transactions._write_transaction_unlocked(self, frame, transaction)

    def _require_snapshot_readiness(
        self,
        decision: SnapshotReadinessDecision,
        *,
        control_kind: str,
        snapshot_kind: Literal["output", "settings"],
    ) -> None:
        return _transactions._require_snapshot_readiness(
            self, decision, control_kind=control_kind, snapshot_kind=snapshot_kind
        )

    def _safe_output_snapshot(self) -> tuple[bool, bool, bool]:
        return _transactions._safe_output_snapshot(self)

    def _safe_settings_snapshot(
        self, *, control_kind: str = "settings"
    ) -> SettingsData:
        return _transactions._safe_settings_snapshot(self, control_kind=control_kind)

    def _runtime_model_support(self) -> ModelSupport:
        return _transactions._runtime_model_support(self)

    def _settings_are_fresh(self) -> bool:
        return _transactions._settings_are_fresh(self)

    def _observe_model_identity(self, name: str) -> bool:
        return _identity._observe_model_identity(self, name)

    def _persist_model_identity_if_validated(self) -> None:
        return _identity._persist_model_identity_if_validated(self)

    def _require_feature_write_capability_unlocked(self, feature: ModelFeature) -> None:
        return _transactions._require_feature_write_capability_unlocked(self, feature)

    def _require_settings_keepalive_capability_unlocked(self) -> None:
        return _transactions._require_settings_keepalive_capability_unlocked(self)

    async def _connection_loop(self) -> None:
        return await _supervision._connection_loop(self)

    async def _run_connection_task(self) -> None:
        return await _supervision._run_connection_task(self)

    async def _run_maintenance_task(self) -> None:
        return await _supervision._run_maintenance_task(self)

    async def _recover_unexpected_task_failure(
        self,
        task_name: str,
        error: BaseException,
    ) -> None:
        return await _supervision._recover_unexpected_task_failure(
            self, task_name, error
        )

    @staticmethod
    def _unexpected_task_recovery_delay(failure_count: int) -> float:
        return _supervision._unexpected_task_recovery_delay(failure_count)

    def _invalidate_runtime_session(self) -> None:
        return _session._invalidate_runtime_session(self)

    def _record_disconnected_session(
        self,
        generation: int | None,
        cause: DisconnectReason,
    ) -> None:
        return _session._record_disconnected_session(self, generation, cause)

    def _set_terminal_runtime_failure(self, reason: str) -> None:
        return _supervision._set_terminal_runtime_failure(self, reason)

    async def _connect_once(self) -> None:
        return await _connection._connect_once(self)

    async def _cleanup_failed_connection(
        self,
        client: BleakClient,
        *,
        published: bool,
        session_generation: int | None = None,
    ) -> None:
        return await _connection._cleanup_failed_connection(
            self, client, published=published, session_generation=session_generation
        )

    async def _disconnect_client(
        self,
        *,
        failed_client: BleakClient | None = None,
        failed_generation: int | None = None,
        expected_session_generation: int | None = None,
        reconnect_reason: str | None = None,
        reconnect_category: DisconnectReason = "manual",
    ) -> None:
        return await _connection._disconnect_client(
            self,
            failed_client=failed_client,
            failed_generation=failed_generation,
            expected_session_generation=expected_session_generation,
            reconnect_reason=reconnect_reason,
            reconnect_category=reconnect_category,
        )

    def _disconnected_callback(self, client: BleakClient) -> None:
        return _connection._disconnected_callback(self, client)

    def _request_disconnect(self, after_generation: int) -> None:
        return _connection._request_disconnect(self, after_generation)

    def _activate_session_generation(self) -> int:
        return _connection._activate_session_generation(self)

    def _make_disconnected_callback(
        self,
        generation: int,
    ) -> Callable[[BleakClient], None]:
        return _connection._make_disconnected_callback(self, generation)

    def _make_notification_handler(
        self,
        generation: int,
        expected_client: BleakClient,
        setup_deadline: RuntimeSetupDeadline | None = None,
    ) -> Callable[[BleakGATTCharacteristic, bytearray], None]:
        return _connection._make_notification_handler(
            self, generation, expected_client, setup_deadline
        )

    def _notification_handler(
        self,
        characteristic: BleakGATTCharacteristic,
        data: bytearray,
    ) -> None:
        return _notifications._notification_handler(self, characteristic, data)

    async def _write_frame_unlocked(
        self, frame: bytes, *, observation_id: str | None = None
    ) -> None:
        return await _notifications._write_frame_unlocked(
            self, frame, observation_id=observation_id
        )

    def _schedule_status_refresh(self) -> None:
        return _notifications._schedule_status_refresh(self)

    async def _delayed_status_refresh(self) -> None:
        return await _notifications._delayed_status_refresh(self)

    async def _maintenance_loop(self) -> None:
        return await _maintenance._maintenance_loop(self)

    async def _request_maintenance_status(
        self,
        *,
        expected_session_generation: int | None = None,
    ) -> int:
        return await _maintenance._request_maintenance_status(
            self, expected_session_generation=expected_session_generation
        )

    def _arm_runtime_status_poll(self, poll_id: int, generation: int | None) -> None:
        return _acquisition.arm_runtime_status_poll(self, poll_id, generation)

    def _clear_runtime_status_poll(self, poll_id: int | None = None) -> None:
        return _acquisition.clear_runtime_status_poll(self, poll_id)

    def _mark_functionally_healthy(
        self,
        generation: int | None,
        poll_id: int | None,
    ) -> None:
        return _acquisition.mark_functionally_healthy(self, generation, poll_id)

    def _wake_maintenance_loop(self) -> None:
        return _maintenance._wake_maintenance_loop(self)

    async def _wait_for_maintenance_wakeup(self, timeout: float | None) -> None:
        return await _maintenance._wait_for_maintenance_wakeup(self, timeout)

    def _next_maintenance_deadline(self, now: float) -> float | None:
        return _maintenance._next_maintenance_deadline(self, now)

    def _settings_keepalive_deadline(self, now: float) -> float | None:
        return _maintenance._settings_keepalive_deadline(self, now)

    def _settings_keepalive_authorization_pending(
        self,
        support: ModelSupport | None = None,
    ) -> bool:
        return _maintenance._settings_keepalive_authorization_pending(self, support)

    async def _sleep_until_retry(self, delay: float) -> None:
        return await _maintenance._sleep_until_retry(self, delay)

    async def _wait_for_retry_trigger(
        self,
        *,
        after_generation: int,
        timeout: float,
    ) -> bool:
        return await _maintenance._wait_for_retry_trigger(
            self, after_generation=after_generation, timeout=timeout
        )

    def _fresh_ble_device(self) -> BLEDevice | None:
        return _session._fresh_ble_device(self)

    def _loop_time(self) -> float:
        return _maintenance._loop_time(self)

    def _retry_delay_with_jitter(self, delay: float) -> float:
        return _maintenance._retry_delay_with_jitter(self, delay)

    def _should_publish_rssi(self, rssi: int | None) -> bool:
        return _maintenance._should_publish_rssi(self, rssi)

    def _freshness(self, now: float) -> tuple[bool, bool]:
        return _maintenance._freshness(self, now)

    def _emit_freshness_change(self, now: float) -> None:
        return _maintenance._emit_freshness_change(self, now)

    def _record_settings_write_activity(self, now: float) -> None:
        return _maintenance._record_settings_write_activity(self, now)

    def _emit_update(self) -> None:
        return _maintenance._emit_update(self)

    def _record_connection_failure(
        self, stage: str, generation: int | None, error: BaseException
    ) -> None:
        return _maintenance._record_connection_failure(self, stage, generation, error)
