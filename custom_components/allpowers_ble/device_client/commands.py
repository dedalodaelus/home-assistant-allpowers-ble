"""HA-independent device client commands for the device state owner."""

from __future__ import annotations
import asyncio
from collections.abc import Callable
from typing import Any, cast
from .constants import NOTIFY_UUID, SERVICE_UUID, WRITE_UUID
from .decisions.transactions import (
    CONFIRMATION_DEADLINE_NOT_STARTED,
    PendingOutputTransaction,
    PendingSettingsTransaction,
    TransactionListener,
    TransactionPhase,
)
from .model_support import ModelFeature, PhysicalPresence
from . import transactions as _transactions
from ..protocol import (
    StateUnavailableError,
    StatusData,
    WorkMode,
    preserved_output_flags,
    updated_settings,
)
from .models import CandidatePolicy, NotConnectedError
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import AllpowersDeviceClient


async def async_set_ac(owner: AllpowersDeviceClient, enabled: bool) -> None:
    """Set AC output while preserving DC and light state."""
    await owner._async_set_output(ModelFeature.AC_OUTPUT, ac=enabled)


async def async_set_dc(owner: AllpowersDeviceClient, enabled: bool) -> None:
    """Set DC output while preserving AC and light state."""
    await owner._async_set_output(ModelFeature.DC_OUTPUT, dc=enabled)


async def async_set_light(owner: AllpowersDeviceClient, enabled: bool) -> None:
    """Set light output while preserving AC and DC state."""
    await owner._async_set_output(ModelFeature.LIGHT_OUTPUT, light=enabled)


async def _async_set_output(
    owner: AllpowersDeviceClient,
    feature: ModelFeature,
    *,
    dc: bool | None = None,
    ac: bool | None = None,
    light: bool | None = None,
    listener: TransactionListener | None = None,
) -> float | None:
    if feature in {ModelFeature.AC_OUTPUT, ModelFeature.DC_OUTPUT}:
        from .model_support import EXPERIMENTAL_CONTROL_POLICIES
        from .transactions import (
            _experimental_control_authorized,
            _settings_are_fresh,
            _status_is_fresh,
        )

        support = owner._runtime_model_support()
        policy = EXPERIMENTAL_CONTROL_POLICIES.get(support.profile)
        if policy is not None and policy.requires_status_contract:
            if not _status_is_fresh(owner):
                owner._observe_rejection("output", "stale_telemetry")
                raise StateUnavailableError(
                    "Fresh status is required for experimental output control",
                    reason="stale_telemetry",
                )
        if not owner._model_feature_capability(support, feature).production_authorized:
            if (
                (policy is None or not policy.requires_status_contract)
                and not _experimental_control_authorized(owner, support, feature)
                and support.profile in EXPERIMENTAL_CONTROL_POLICIES
                and not _settings_are_fresh(owner)
            ):
                owner._observe_rejection("output", "stale_telemetry")
                raise StateUnavailableError(
                    "Fresh settings are required for experimental output control",
                    reason="stale_telemetry",
                )
    async with owner._operation_lock:
        owner._require_feature_write_capability_unlocked(feature)
        current_dc, current_ac, current_light = owner._safe_output_snapshot()
        support = owner._runtime_model_support()
        status = owner._status
        if status is None:
            raise StateUnavailableError(
                "Fresh status is required for output control", reason="stale_telemetry"
            )
        preserved = preserved_output_flags(support.profile, status)
        target_dc = current_dc if dc is None else dc
        target_ac = current_ac if ac is None else ac
        target_light = current_light if light is None else light
        active_generation = owner._active_session_generation
        if active_generation is None:
            owner._observe_rejection("output", "disconnected")
            raise NotConnectedError("The ALLPOWERS device is not connected")
        if (target_dc, target_ac, target_light) == (
            current_dc,
            current_ac,
            current_light,
        ):
            return None
        frame = owner._encode_output_control(
            dc=target_dc,
            ac=target_ac,
            light=target_light,
            preserved_flags=preserved,
        )
        now = owner._loop_time()
        transaction = PendingOutputTransaction(
            session_generation=active_generation,
            source_version=owner._status_version,
            target_dc=target_dc,
            target_ac=target_ac,
            target_light=target_light,
            target_preserved_flags=preserved,
            issuing_profile=support.profile,
            sent_monotonic=now,
            confirm_deadline_monotonic=CONFIRMATION_DEADLINE_NOT_STARTED,
            phase=TransactionPhase.SENDING,
            listener=listener,
        )
        deadline = await owner._write_transaction_unlocked(frame, transaction)
    owner._schedule_status_refresh()
    return deadline


def _preserved_flags_for_status(support: Any, status: StatusData | None) -> int:
    """Return profile-specific flags that must survive output writes."""
    if status is None:
        raise StateUnavailableError(
            "Fresh status is required for output control", reason="stale_telemetry"
        )
    return preserved_output_flags(support.profile, status)


def _hil_status_matches_target(
    profile: str, status: StatusData, transaction: PendingOutputTransaction
) -> bool:
    """Require output and preserved flags to match the submitted HIL target."""
    actual = (status.dc_enabled, status.ac_enabled, status.light_enabled)
    wanted = (transaction.target_dc, transaction.target_ac, transaction.target_light)
    preserved_matches = (
        preserved_output_flags(profile, status) == transaction.target_preserved_flags
    )
    return actual == wanted and preserved_matches


async def async_hil_set_output(
    owner: AllpowersDeviceClient,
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
        raise StateUnavailableError(
            "Unsupported experimental output target", reason="unsupported_capability"
        )

    async with owner._operation_lock:
        support = owner._runtime_model_support()
        hardware = (
            owner._session_hardware_revision[0]
            if owner._session_hardware_revision is not None
            else None
        )
        firmware = (
            owner._settings.firmware_version
            if owner._settings_are_fresh() and owner._settings
            else None
        )
        policy = (
            owner._hil_candidate_policy_provider().get(
                (support.model, hardware, firmware, feature)
            )
            if isinstance(hardware, str)
            else None
        )
        capability = owner._model_feature_capability(support, feature)
        route = owner._connected_route
        if (
            not isinstance(policy, CandidatePolicy)
            or capability.hil_candidate_eligible is not True
            or capability.physical_presence is not PhysicalPresence.PRESENT
            or policy.semantic_validator is not semantic_validator
            or policy.profile != support.profile
            or policy.gatt_contract != (SERVICE_UUID, WRITE_UUID, NOTIFY_UUID)
            or (support.model, hardware, firmware)
            != (expected_model, expected_hardware, expected_firmware)
            or owner._identity_conflicted
            or owner._active_session_generation != expected_generation
            or not owner.is_connected
            or route is None
            or route[0] != expected_generation
            or route[1].observed_route == "unverified"
            or owner.has_pending_transaction
        ):
            raise StateUnavailableError("Experimental candidate preflight failed")

        current_dc, current_ac, current_light = owner._safe_output_snapshot()
        preserved = _preserved_flags_for_status(support, owner._status)
        current = {
            ModelFeature.DC_OUTPUT: current_dc,
            ModelFeature.AC_OUTPUT: current_ac,
            ModelFeature.LIGHT_OUTPUT: current_light,
        }
        if (
            owner._status is None
            or semantic_validator(support.profile, owner._status) is not True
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
        next_light = target if feature is ModelFeature.LIGHT_OUTPUT else current_light
        generation = owner._active_session_generation
        if generation != expected_generation:
            raise StateUnavailableError("BLE session changed before transmission")
        status = owner._status
        status_version = owner._status_version
        if status is None or semantic_validator(support.profile, status) is not True:
            raise StateUnavailableError("Candidate semantic validation failed")
        frame = owner._encode_output_control(
            dc=next_dc,
            ac=next_ac,
            light=next_light,
            preserved_flags=preserved,
        )
        now = owner._loop_time()
        transaction = PendingOutputTransaction(
            session_generation=generation,
            source_version=status_version,
            target_dc=next_dc,
            target_ac=next_ac,
            target_light=next_light,
            target_preserved_flags=preserved,
            issuing_profile=support.profile,
            candidate_validator=semantic_validator,
            sent_monotonic=now,
            confirm_deadline_monotonic=CONFIRMATION_DEADLINE_NOT_STARTED,
            phase=TransactionPhase.SENDING,
        )
        owner._hil_status_event.clear()
        # Last synchronous pre-send check under the operation lock.
        if (
            not owner.is_connected
            or owner._active_session_generation != generation
            or owner._status_version != status_version
            or owner.has_pending_transaction
            or owner._connected_route is None
            or owner._connected_route[0] != generation
            or owner._connected_route[1].observed_route == "unverified"
            or (execution_guard is not None and execution_guard() is not True)
        ):
            raise StateUnavailableError("Experimental write preconditions changed")
        confirm_deadline_monotonic = await owner._write_transaction_unlocked(
            frame, transaction
        )
    # Poll only after releasing the operation lock: async_request_status also
    # owns it, and the pending transaction prevents overlapping writes.
    owner._schedule_status_refresh()
    while True:
        if not owner.is_connected or owner._active_session_generation != generation:
            raise NotConnectedError("BLE disconnected during HIL execution")
        final_support = owner._runtime_model_support()
        final_hardware = (
            owner._session_hardware_revision[0]
            if owner._session_hardware_revision is not None
            else None
        )
        final_firmware = (
            owner._settings.firmware_version
            if owner._settings_are_fresh() and owner._settings
            else None
        )
        final_route = owner._connected_route
        final_capability = owner._model_feature_capability(final_support, feature)
        if (
            owner._identity_conflicted
            or (final_support.model, final_support.profile)
            != (expected_model, support.profile)
            or final_hardware != expected_hardware
            or final_firmware != expected_firmware
            or owner._hil_candidate_policy_provider().get(
                (final_support.model, final_hardware, final_firmware, feature)
            )
            is not policy
            or final_capability.hil_candidate_eligible is not True
            or final_capability.physical_presence is not PhysicalPresence.PRESENT
            or final_route is None
            or final_route[0] != generation
            or final_route[1].observed_route == "unverified"
        ):
            raise StateUnavailableError("HIL device identity changed during execution")
        observed = owner._status
        if (
            owner._status_version > status_version
            and observed is not None
            and _transactions.issuing_contract_accepts(owner, transaction, observed)
        ):
            if not _hil_status_matches_target(
                final_support.profile, observed, transaction
            ):
                raise StateUnavailableError(
                    "Contradictory telemetry; outcome inconclusive"
                )
            observed_monotonic = cast(float, owner._status_monotonic)
            if observed_monotonic > confirm_deadline_monotonic:
                raise TimeoutError("HIL output confirmation arrived after deadline")
            return {
                "outcome": "confirmed",
                "feature": feature.value,
                "source": current[feature],
                "target": target,
                "confirmed": True,
            }
        remaining = confirm_deadline_monotonic - owner._loop_time()
        if remaining <= 0:
            raise TimeoutError("HIL output confirmation timed out")
        try:
            await asyncio.wait_for(owner._hil_status_event.wait(), remaining)
        except TimeoutError:
            raise TimeoutError("HIL output confirmation timed out") from None
        owner._hil_status_event.clear()


async def async_set_eco(owner: AllpowersDeviceClient, enabled: bool) -> None:
    """Set ECO mode while preserving every unrelated settings bit."""
    await owner._async_update_settings(ModelFeature.ECO_MODE, eco_enabled=enabled)


async def async_set_work_mode(owner: AllpowersDeviceClient, mode: WorkMode) -> None:
    """Set charging work mode while preserving every unrelated setting."""
    await owner._async_update_settings(ModelFeature.WORK_MODE, work_mode=mode)


async def async_set_eco_timeout(owner: AllpowersDeviceClient, hours: int) -> None:
    """Set ECO shutdown timeout."""
    await owner._async_update_settings(
        ModelFeature.ECO_TIMEOUT, eco_timeout_hours=hours
    )


async def async_set_car_charger(owner: AllpowersDeviceClient, enabled: bool) -> None:
    """Set the optional car-charger bit when explicitly enabled by the user."""
    _require_car_charger_opt_in(owner)
    await owner._async_update_settings(
        ModelFeature.CAR_CHARGER, car_charger_enabled=enabled
    )


def _require_car_charger_opt_in(owner: AllpowersDeviceClient) -> None:
    """Require the option both when admitted and when serialized for sending."""
    if owner._options.enable_car_charger:
        return
    owner._observe_rejection("settings", "unsupported_capability")
    raise StateUnavailableError(
        "Car charger control is disabled in integration options",
        reason="unsupported_capability",
    )


async def _async_update_settings(
    owner: AllpowersDeviceClient,
    feature: ModelFeature,
    *,
    eco_enabled: bool | None = None,
    work_mode: WorkMode | None = None,
    car_charger_enabled: bool | None = None,
    eco_timeout_hours: int | None = None,
    listener: TransactionListener | None = None,
) -> float | None:
    async with owner._operation_lock:
        if feature is ModelFeature.CAR_CHARGER:
            _require_car_charger_opt_in(owner)
        owner._require_feature_write_capability_unlocked(feature)
        current = owner._safe_settings_snapshot()
        try:
            target = updated_settings(
                current,
                eco_enabled=eco_enabled,
                work_mode=work_mode,
                car_charger_enabled=car_charger_enabled,
                eco_timeout_hours=eco_timeout_hours,
            )
        except ValueError, TypeError:
            owner._observe_rejection("settings", "semantic_validation")
            raise
        active_generation = owner._active_session_generation
        if active_generation is None:
            owner._observe_rejection("settings", "disconnected")
            raise NotConnectedError("The ALLPOWERS device is not connected")
        if target == current:
            return None
        frame = owner._encode_settings_control(target)
        now = owner._loop_time()
        transaction = PendingSettingsTransaction(
            session_generation=active_generation,
            source_version=owner._settings_version,
            target=target,
            sent_monotonic=now,
            confirm_deadline_monotonic=CONFIRMATION_DEADLINE_NOT_STARTED,
            phase=TransactionPhase.SENDING,
            listener=listener,
        )
        deadline = await owner._write_transaction_unlocked(frame, transaction)
        owner._record_settings_write_activity(now)
    owner._schedule_status_refresh()
    return deadline


async def async_send_settings_keepalive(
    owner: AllpowersDeviceClient,
    *,
    expected_session_generation: int | None = None,
    automatic: bool = False,
) -> None:
    """Re-send current settings, optionally for the periodic keepalive."""
    async with owner._operation_lock:
        if expected_session_generation is not None and (
            not owner._connected
            or owner._active_session_generation != expected_session_generation
        ):
            raise NotConnectedError("BLE session changed before keepalive")
        if automatic and not owner._options.settings_keepalive:
            return
        if automatic and owner.write_authority_revoked:
            return
        owner._require_settings_keepalive_capability_unlocked()
        current = owner._safe_settings_snapshot(control_kind="keepalive")
        frame = owner._encode_settings_control(current)
        now = owner._loop_time()
        active_generation = owner._active_session_generation
        if active_generation is None:
            owner._observe_rejection("keepalive", "disconnected")
            raise NotConnectedError("The ALLPOWERS device is not connected")
        transaction = PendingSettingsTransaction(
            session_generation=active_generation,
            source_version=owner._settings_version,
            target=current,
            sent_monotonic=now,
            confirm_deadline_monotonic=CONFIRMATION_DEADLINE_NOT_STARTED,
            phase=TransactionPhase.SENDING,
        )
        await _transactions._write_transaction_unlocked(
            owner, frame, transaction, control_kind="keepalive"
        )
        owner._record_settings_write_activity(now)
    owner._schedule_status_refresh()
