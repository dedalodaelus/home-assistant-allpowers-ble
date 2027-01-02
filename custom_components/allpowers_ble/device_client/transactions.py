"""HA-independent device client transactions for the device state owner."""

from __future__ import annotations
import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING, Literal, cast
from .observer import ClientObserver, ObserverSlot, TransactionObservation
from .constants import OUTPUT_CONFIRMATION_TIMEOUT, SETTINGS_CONFIRMATION_TIMEOUT
from .decisions.session import telemetry_is_fresh
from .decisions.transactions import (
    PendingOutputTransaction,
    PendingSettingsTransaction,
    SNAPSHOT_REJECTION_REASONS,
    SnapshotReadiness,
    SnapshotReadinessDecision,
    TransactionPhase,
    TransactionEnd,
    decide_snapshot_readiness,
    snapshot_readiness_message,
)
from .model_support import (
    ModelFeature,
    ModelSupport,
    PhysicalPresence,
    resolve_runtime_model_support,
)
from ..protocol import (
    has_output_write_contract,
    has_settings_write_contract,
    SettingsData,
    StateUnavailableError,
    StatusData,
)
from .models import NotConnectedError

if TYPE_CHECKING:
    from .core import AllpowersDeviceClient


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
    owner: AllpowersDeviceClient,
) -> tuple[TransactionObservation | None, TransactionObservation | None]:
    """Build snapshots only while an observer is actually attached."""
    output = owner._pending_output_transaction
    settings = owner._pending_settings_transaction
    return (
        owner._transaction_observation(output) if output is not None else None,
        owner._transaction_observation(settings) if settings is not None else None,
    )


def attach_observer(owner: AllpowersDeviceClient, observer: ClientObserver) -> None:
    """Install an optional, non-owning observer without any BLE replay."""
    slot = ObserverSlot(observer)
    owner._observer = slot
    slot.emit("attach_runtime", *owner._pending_observations())
    route = owner._connected_route
    if (
        route is not None
        and owner._connected
        and owner._active_session_generation == route[0]
    ):
        slot.emit("route_connected", *route)


def detach_observer(
    owner: AllpowersDeviceClient, expected_observer: ClientObserver | None
) -> None:
    """Late cleanup cannot remove a more recently attached observer."""
    if owner._observer is not None and owner._observer.target is expected_observer:
        owner._observer = None


def finalize_observer(
    owner: AllpowersDeviceClient, expected_observer: ClientObserver | None
) -> None:
    """Finalize only the matching observer without modifying transaction state."""
    slot = owner._observer
    if slot is not None and slot.target is expected_observer:
        slot.emit(
            "finalize_runtime",
            *owner._pending_observations(),
            now=owner._loop_time(),
            disconnected=False,
        )


def _observe_rejection(owner: AllpowersDeviceClient, kind: str, reason: str) -> None:
    """Report a control guard outcome without altering the decision."""
    if owner._observer is not None:
        owner._observer.emit(
            "control_rejection", owner._active_session_generation, kind, reason
        )


def _observe_transaction(
    owner: AllpowersDeviceClient,
    event: str,
    transaction: PendingOutputTransaction | PendingSettingsTransaction,
    *,
    reason: str | None = None,
) -> None:
    """Report an already-decided transport transaction transition."""
    if owner._observer is not None:
        owner._observer.emit(
            "transaction_runtime",
            event,
            owner._transaction_observation(transaction),
            reason=reason,
        )


def _report_pending_observations(
    owner: AllpowersDeviceClient, *, disconnected: bool
) -> None:
    """Report pending outcomes before runtime teardown changes them."""
    if owner._observer is not None:
        output, settings = owner._pending_observations()
        if disconnected:
            output = (
                output
                if output is not None and output.phase == "awaiting_confirmation"
                else None
            )
            settings = (
                settings
                if settings is not None and settings.phase == "awaiting_confirmation"
                else None
            )
        owner._observer.emit(
            "finalize_runtime",
            output,
            settings,
            now=owner._loop_time(),
            disconnected=disconnected,
        )


def _publish_transaction(
    owner: AllpowersDeviceClient,
    transaction: PendingOutputTransaction | PendingSettingsTransaction,
) -> None:
    if isinstance(transaction, PendingOutputTransaction):
        owner._pending_output_transaction = transaction
    else:
        owner._pending_settings_transaction = transaction


def _clear_failed_transaction(
    owner: AllpowersDeviceClient,
    transaction: PendingOutputTransaction | PendingSettingsTransaction,
) -> None:
    if transaction.listener is not None:
        transaction.listener.finished(TransactionEnd.WRITE_FAILED)
    same_session = transaction.session_generation == owner._active_session_generation
    if isinstance(transaction, PendingOutputTransaction):
        failed_output = owner._pending_output_transaction
        if (
            failed_output is not None
            and failed_output.session_generation == transaction.session_generation
        ):
            owner._pending_output_transaction = None
        if same_session:
            owner._output_blocked_until_version = owner._status_version + 1
    else:
        failed_settings = owner._pending_settings_transaction
        if (
            failed_settings is not None
            and failed_settings.session_generation == transaction.session_generation
        ):
            owner._pending_settings_transaction = None
        if same_session:
            owner._settings_blocked_until_version = owner._settings_version + 1


def output_contract_accepts(owner: AllpowersDeviceClient, status: StatusData) -> bool:
    """Require a registered output contract; a missing validator is not evidence."""
    profile = owner._runtime_model_support().profile
    return has_output_write_contract(profile) and not owner._status_validator(
        profile, status
    )


def issuing_contract_accepts(
    owner: AllpowersDeviceClient,
    transaction: PendingOutputTransaction,
    status: StatusData | None,
) -> bool:
    """Accept telemetry only under the contract that issued the command."""
    profile = owner._runtime_model_support().profile
    if status is None or profile != transaction.issuing_profile:
        return False
    if transaction.candidate_validator is None:
        return output_contract_accepts(owner, status)
    return transaction.candidate_validator(
        profile, status
    ) is True and not owner._status_validator(profile, status)


def _submitted_transaction(
    owner: AllpowersDeviceClient,
    transaction: PendingOutputTransaction | PendingSettingsTransaction | None,
    confirm_deadline_monotonic: float,
) -> PendingOutputTransaction | PendingSettingsTransaction | None:
    if transaction is None:
        return None
    if transaction.phase is TransactionPhase.CONFIRMED and (
        not isinstance(transaction, PendingOutputTransaction)
        or issuing_contract_accepts(owner, transaction, owner._status)
    ):
        if transaction.listener is not None:
            transaction.listener.finished(TransactionEnd.CONFIRMED)
        owner._observe_transaction(
            "transaction_confirmed",
            transaction,
            reason="matching_validated_telemetry",
        )
        return None
    submitted = replace(
        transaction,
        phase=TransactionPhase.AWAITING_CONFIRMATION,
        confirm_deadline_monotonic=confirm_deadline_monotonic,
    )
    owner._wake_maintenance_loop()
    return submitted


async def _write_transaction_unlocked(
    owner: AllpowersDeviceClient,
    frame: bytes,
    transaction: PendingOutputTransaction | PendingSettingsTransaction,
    *,
    control_kind: Literal["output", "settings", "keepalive"] | None = None,
) -> float:
    """Publish before yielding; failed submissions require a new snapshot."""
    if owner.write_authority_revoked:
        kind = control_kind or (
            "output"
            if isinstance(transaction, PendingOutputTransaction)
            else "settings"
        )
        owner._observe_rejection(kind, "revoked")
        raise StateUnavailableError(
            "Write authority was revoked for this runtime", reason="revoked"
        )
    if owner._observer is not None:
        transaction = replace(
            transaction,
            observation_id=owner._observer.transaction_id(),
        )
    _publish_transaction(owner, transaction)
    owner._observe_transaction("transaction_accepted", transaction)
    try:
        await owner._write_frame_unlocked(
            frame, observation_id=transaction.observation_id
        )
        if owner._disconnect_event.is_set() or (
            owner._client is None or not owner._client.is_connected
        ):
            if transaction.listener is not None:
                transaction.listener.finished(TransactionEnd.SESSION_ENDED)
            raise NotConnectedError("The ALLPOWERS device disconnected during write")
    except Exception, asyncio.CancelledError:
        owner._observe_transaction(
            "transaction_failed", transaction, reason="gatt_write_failed"
        )
        _clear_failed_transaction(owner, transaction)
        raise
    confirm_deadline_monotonic = owner._loop_time() + (
        OUTPUT_CONFIRMATION_TIMEOUT
        if isinstance(transaction, PendingOutputTransaction)
        else SETTINGS_CONFIRMATION_TIMEOUT
    )
    transaction = replace(
        transaction, confirm_deadline_monotonic=confirm_deadline_monotonic
    )
    owner._observe_transaction("transaction_submitted", transaction)
    if isinstance(transaction, PendingOutputTransaction):
        owner._pending_output_transaction = cast(
            PendingOutputTransaction | None,
            _submitted_transaction(
                owner,
                owner._pending_output_transaction,
                confirm_deadline_monotonic,
            ),
        )
    else:
        owner._pending_settings_transaction = cast(
            PendingSettingsTransaction | None,
            _submitted_transaction(
                owner,
                owner._pending_settings_transaction,
                confirm_deadline_monotonic,
            ),
        )
    return confirm_deadline_monotonic


def _expire_transaction(
    owner: AllpowersDeviceClient,
    transaction: PendingOutputTransaction | PendingSettingsTransaction,
) -> None:
    """Record one terminal timeout and require a newer group snapshot."""
    owner._observe_transaction(
        "transaction_timed_out", transaction, reason="no_confirming_telemetry"
    )
    if transaction.listener is not None:
        transaction.listener.finished(TransactionEnd.TIMED_OUT)
    if isinstance(transaction, PendingOutputTransaction):
        owner._pending_output_transaction = None
        owner._output_blocked_until_version = owner._status_version + 1
    else:
        owner._pending_settings_transaction = None
        owner._settings_blocked_until_version = owner._settings_version + 1


def _expire_confirmation_deadlines(owner: AllpowersDeviceClient, now: float) -> None:
    """Expire submitted transactions without acquiring the operation lock."""
    for transaction in (
        owner._pending_output_transaction,
        owner._pending_settings_transaction,
    ):
        if (
            transaction is not None
            and transaction.phase is TransactionPhase.AWAITING_CONFIRMATION
            and now > transaction.confirm_deadline_monotonic
        ):
            _expire_transaction(owner, transaction)


def _require_snapshot_readiness(
    owner: AllpowersDeviceClient,
    decision: SnapshotReadinessDecision,
    *,
    control_kind: str,
    snapshot_kind: Literal["output", "settings"],
) -> None:
    """Apply a pure snapshot decision while retaining client state ownership."""
    readiness = decision.readiness
    if readiness is SnapshotReadiness.READY:
        return
    message = snapshot_readiness_message(readiness, snapshot_kind=snapshot_kind)
    if readiness in {
        SnapshotReadiness.CONFIRMATION_PENDING,
        SnapshotReadiness.CONFIRMATION_TIMED_OUT,
    }:
        pending = decision.pending_transaction
        assert pending is not None
        timed_out = readiness is SnapshotReadiness.CONFIRMATION_TIMED_OUT
        if timed_out:
            _expire_transaction(owner, pending)
        else:
            owner._observe_transaction(
                "transaction_rejected", pending, reason="confirmation_pending"
            )
    reason = SNAPSHOT_REJECTION_REASONS[readiness]
    owner._observe_rejection(control_kind, reason)
    raise StateUnavailableError(message, reason=reason)


def _safe_output_snapshot(owner: AllpowersDeviceClient) -> tuple[bool, bool, bool]:
    status = owner._status
    connected, disconnecting = owner._connected, owner._disconnect_event.is_set()
    decision = decide_snapshot_readiness(
        connected=connected,
        disconnecting=disconnecting,
        now=owner._loop_time() if connected and not disconnecting else None,
        pending_transaction=owner._pending_output_transaction,
        blocked_until_version=owner._output_blocked_until_version,
        current_version=owner._status_version,
        snapshot_available=status is not None,
        snapshot_monotonic=owner._status_monotonic,
        stale_timeout=owner._options.stale_timeout,
    )
    owner._require_snapshot_readiness(
        decision,
        control_kind="output",
        snapshot_kind="output",
    )
    status = cast(StatusData, status)
    support = owner._runtime_model_support()
    errors = owner._status_validator(support.profile, status)
    if errors:
        owner._observe_rejection("output", "semantic_validation")
        raise StateUnavailableError(
            "Output writes are blocked by semantic validation: " + "; ".join(errors),
            reason="semantic_validation",
        )
    return (
        status.dc_enabled,
        status.ac_enabled,
        status.light_enabled,
    )


def _safe_settings_snapshot(
    owner: AllpowersDeviceClient, *, control_kind: str = "settings"
) -> SettingsData:
    settings = owner._settings
    connected, disconnecting = owner._connected, owner._disconnect_event.is_set()
    decision = decide_snapshot_readiness(
        connected=connected,
        disconnecting=disconnecting,
        now=owner._loop_time() if connected and not disconnecting else None,
        pending_transaction=owner._pending_settings_transaction,
        blocked_until_version=owner._settings_blocked_until_version,
        current_version=owner._settings_version,
        snapshot_available=settings is not None,
        snapshot_monotonic=owner._settings_monotonic,
        stale_timeout=owner._options.settings_stale_timeout,
    )
    owner._require_snapshot_readiness(
        decision,
        control_kind=control_kind,
        snapshot_kind="settings",
    )
    settings = cast(SettingsData, settings)
    support = owner._runtime_model_support()
    errors = owner._settings_validator(support.profile, settings)
    if errors:
        owner._observe_rejection(control_kind, "semantic_validation")
        raise StateUnavailableError(
            "Settings writes are blocked by semantic validation: " + "; ".join(errors),
            reason="semantic_validation",
        )
    return settings


def _runtime_model_support(owner: AllpowersDeviceClient) -> ModelSupport:
    """Resolve support from revision evidence received in this GATT session."""
    revision = owner._session_hardware_revision
    if revision is None and owner._settings_are_fresh() and owner._settings is not None:
        revision = (
            owner._settings.hardware_version,
            owner._settings.raw_hardware_version,
        )
    return resolve_runtime_model_support(
        owner._device_identity,
        hardware_version=revision[0] if revision else None,
        raw_hardware_version=revision[1] if revision else None,
        identity_conflicted=owner._identity_conflicted,
    )


def _settings_are_fresh(owner: AllpowersDeviceClient) -> bool:
    return (
        owner._connected
        and not owner._disconnect_event.is_set()
        and owner._settings is not None
        and owner._settings_monotonic is not None
        and telemetry_is_fresh(
            owner._settings_monotonic,
            now=owner._loop_time(),
            stale_timeout=owner._options.settings_stale_timeout,
        )
    )


def _status_is_fresh(owner: AllpowersDeviceClient) -> bool:
    """Return whether status belongs to the connected, current GATT session."""
    return (
        owner._connected
        and not owner._disconnect_event.is_set()
        and owner._status is not None
        and telemetry_is_fresh(
            owner._status_monotonic,
            now=owner._loop_time(),
            stale_timeout=owner._options.stale_timeout,
        )
    )


def _require_feature_write_capability_unlocked(
    owner: AllpowersDeviceClient, feature: ModelFeature
) -> None:
    """Reject a write unless its exact feature is authorized by the profile."""
    support = owner._runtime_model_support()
    capability = owner._model_feature_capability(support, feature)
    group: Literal["output", "settings"] = (
        "output"
        if feature
        in {
            ModelFeature.AC_OUTPUT,
            ModelFeature.DC_OUTPUT,
            ModelFeature.LIGHT_OUTPUT,
        }
        else "settings"
    )
    if (
        capability.production_authorized
        and capability.physical_presence is not PhysicalPresence.ABSENT
    ):
        _require_semantic_contract(owner, group=group, profile=support.profile)
        return
    if _experimental_control_authorized(owner, support, feature):
        _require_semantic_contract(owner, group=group, profile=support.profile)
        return
    owner._observe_rejection(group, "unsupported_capability")
    raise StateUnavailableError(
        f"Unsupported {group} command for active model profile: "
        f"{support.profile} ({feature.value})",
        reason="unsupported_capability",
    )


def _experimental_control_scope(
    owner: AllpowersDeviceClient, feature: ModelFeature
) -> str | None:
    """Resolve a reviewed scope from fresh settings in this GATT session."""
    support = owner._runtime_model_support()
    status_compatible = (
        _status_is_fresh(owner)
        and has_output_write_contract(support.profile)
        and owner._status is not None
        and not owner._status_validator(support.profile, owner._status)
    )
    from .model_support import experimental_control_scope

    return experimental_control_scope(
        support,
        feature,
        owner._settings if _settings_are_fresh(owner) else None,
        status_compatible=status_compatible,
    )


def _experimental_control_authorized(
    owner: AllpowersDeviceClient, support: ModelSupport, feature: ModelFeature
) -> bool:
    scope = _experimental_control_scope(owner, feature)
    if scope is None:
        return False
    consent = (
        owner._options.experimental_ac_output_scope
        if feature is ModelFeature.AC_OUTPUT
        else owner._options.experimental_dc_output_scope
    )
    if consent != scope:
        owner._observe_rejection("output", "unsupported_capability")
        raise StateUnavailableError(
            "Experimental output control is disabled in integration options",
            reason="unsupported_capability",
        )
    return True


def _require_settings_keepalive_capability_unlocked(
    owner: AllpowersDeviceClient,
) -> None:
    """Reject keepalive writes when the active model profile disallows them."""
    support = owner._runtime_model_support()
    if support.capabilities.write_settings_keepalive:
        _require_semantic_contract(owner, group="keepalive", profile=support.profile)
        return
    owner._observe_rejection("keepalive", "unsupported_capability")
    raise StateUnavailableError(
        "Unsupported settings keepalive command for active model profile: "
        f"{support.profile}",
        reason="unsupported_capability",
    )


def _require_semantic_contract(
    owner: AllpowersDeviceClient,
    *,
    group: Literal["output", "settings", "keepalive"],
    profile: str,
) -> None:
    """Reject production writes whose runtime profile has no value contract."""
    has_contract = (
        has_output_write_contract(profile)
        if group == "output"
        else has_settings_write_contract(profile)
    )
    if has_contract:
        return
    owner._observe_rejection(group, "semantic_validation")
    label = "Output" if group == "output" else "Settings"
    raise StateUnavailableError(
        f"{label} writes are blocked by semantic validation: no semantic contract "
        f"is defined for active model profile {profile}",
        reason="semantic_validation",
    )
