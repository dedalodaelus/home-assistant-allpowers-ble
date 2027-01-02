"""Read-only runtime sampling for command readiness and shared guards."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .decisions.readiness import (
    CONTROL_GROUPS,
    decide_command_readiness,
    decide_feature_authorization,
    feature_for_control,
)
from .decisions.session import telemetry_is_fresh
from .decisions.transactions import decide_snapshot_readiness
from .model_support import (
    EXPERIMENTAL_CONTROL_POLICIES,
    ModelFeature,
    ModelSupport,
    PhysicalPresence,
    experimental_control_scope,
    model_feature_capability,
    resolve_session_model_support,
)
from .models import CommandReadiness
from ..protocol import has_output_write_contract, has_settings_write_contract

if TYPE_CHECKING:
    from .core import AllpowersDeviceClient


def _settings_are_fresh(
    owner: AllpowersDeviceClient, *, now: float | None = None
) -> bool:
    sample = owner._loop_time() if now is None else now
    return bool(
        owner._connected
        and not owner._disconnect_event.is_set()
        and owner._settings is not None
        and telemetry_is_fresh(
            owner._settings_monotonic,
            now=sample,
            stale_timeout=owner._options.settings_stale_timeout,
        )
    )


def _status_is_fresh(owner: AllpowersDeviceClient, *, now: float | None = None) -> bool:
    sample = owner._loop_time() if now is None else now
    return bool(
        owner._connected
        and not owner._disconnect_event.is_set()
        and owner._status is not None
        and telemetry_is_fresh(
            owner._status_monotonic,
            now=sample,
            stale_timeout=owner._options.stale_timeout,
        )
    )


def _runtime_model_support(
    owner: AllpowersDeviceClient, *, now: float | None = None
) -> ModelSupport:
    sample = owner._loop_time() if now is None else now
    settings_fresh = _settings_are_fresh(owner, now=sample)
    return resolve_session_model_support(
        owner._device_identity,
        session_revision=owner._session_hardware_revision,
        settings=owner._settings if settings_fresh else None,
        settings_fresh=settings_fresh,
        identity_conflicted=owner._identity_conflicted,
    )


def command_readiness(
    owner: AllpowersDeviceClient, control: str, *, now: float | None = None
) -> CommandReadiness:
    """Return one immutable readiness value without applying runtime transitions."""
    if control not in CONTROL_GROUPS:
        raise ValueError(f"Unknown command readiness control: {control}")
    sample = owner._loop_time() if now is None else now
    group = CONTROL_GROUPS[control]
    connected = bool(
        owner.is_connected
        and owner._active_session_generation is not None
        and owner._write_characteristic is not None
    )
    support = _runtime_model_support(owner, now=sample)
    settings_fresh = _settings_are_fresh(owner, now=sample)
    status_fresh = _status_is_fresh(owner, now=sample)
    feature = feature_for_control(control)
    capability = (
        support.capabilities.write_settings_keepalive
        if feature is None
        else (
            model_feature_capability(support, feature).production_authorized
            and model_feature_capability(support, feature).physical_presence
            is not PhysicalPresence.ABSENT
        )
    )
    if control == "car_charger" and not owner._options.enable_car_charger:
        capability = False
    policy = EXPERIMENTAL_CONTROL_POLICIES.get(support.profile)
    experimental_scope = None
    if feature in {ModelFeature.AC_OUTPUT, ModelFeature.DC_OUTPUT}:
        experimental_scope = experimental_control_scope(
            support,
            feature,
            owner._settings if settings_fresh else None,
            status_compatible=(
                status_fresh
                and has_output_write_contract(support.profile)
                and owner._status is not None
                and not owner._status_validator(support.profile, owner._status)
            ),
        )
    consent_value = (
        owner._options.experimental_ac_output_scope
        if feature is ModelFeature.AC_OUTPUT
        else owner._options.experimental_dc_output_scope
    )
    experimental = experimental_scope is not None
    group_contract = (
        has_output_write_contract(support.profile)
        if group == "output"
        else has_settings_write_contract(support.profile)
    )
    authorization = decide_feature_authorization(
        capability_authorized=capability,
        experimental_scope_available=experimental,
        consent_matches=not experimental or consent_value == experimental_scope,
        fresh_evidence_required=(policy is not None and feature in policy.features),
        fresh_evidence_available=(
            status_fresh
            if policy is not None and policy.requires_status_contract
            else settings_fresh
        ),
        semantic_contract_available=group_contract,
    )
    if group == "output":
        group_decision = decide_snapshot_readiness(
            connected=connected,
            disconnecting=owner._disconnect_event.is_set(),
            now=sample if connected else None,
            pending_transaction=owner._pending_output_transaction,
            blocked_until_version=owner._output_blocked_until_version,
            current_version=owner._status_version,
            snapshot_available=owner._status is not None,
            snapshot_monotonic=owner._status_monotonic,
            stale_timeout=owner._options.stale_timeout,
        ).readiness
        semantically_valid = bool(
            owner._status is not None
            and has_output_write_contract(support.profile)
            and not owner._status_validator(support.profile, owner._status)
        )
    else:
        group_decision = decide_snapshot_readiness(
            connected=connected,
            disconnecting=owner._disconnect_event.is_set(),
            now=sample if connected else None,
            pending_transaction=owner._pending_settings_transaction,
            blocked_until_version=owner._settings_blocked_until_version,
            current_version=owner._settings_version,
            snapshot_available=owner._settings is not None,
            snapshot_monotonic=owner._settings_monotonic,
            stale_timeout=owner._options.settings_stale_timeout,
        ).readiness
        semantically_valid = bool(
            owner._settings is not None
            and has_settings_write_contract(support.profile)
            and not owner._settings_validator(support.profile, owner._settings)
        )
    reason = decide_command_readiness(
        control=control,
        connected=connected,
        revoked=owner.write_authority_revoked,
        authorization=authorization,
        group_decision=group_decision,
        semantically_valid=semantically_valid,
    )
    return CommandReadiness(
        control, group, reason == "ready", None if reason == "ready" else reason
    )


def command_readiness_values(
    owner: AllpowersDeviceClient, *, now: float
) -> tuple[CommandReadiness, ...]:
    """Sample all public controls against one monotonic instant."""
    return tuple(
        command_readiness(owner, control, now=now) for control in CONTROL_GROUPS
    )
