"""Pure, side-effect-free command readiness decisions."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from ...protocol.errors import StateRejectionReason
from ..model_support import ModelFeature
from .transactions import (
    SNAPSHOT_REJECTION_REASONS,
    SnapshotReadiness,
    decide_snapshot_readiness,
)

CommandGroup = Literal["output", "settings"]

CONTROL_GROUPS: dict[str, CommandGroup] = {
    "ac_output": "output",
    "dc_output": "output",
    "light_output": "output",
    "eco_mode": "settings",
    "work_mode": "settings",
    "eco_timeout": "settings",
    "car_charger": "settings",
    "settings_keepalive": "settings",
}


class FeatureAuthorization(StrEnum):
    AUTHORIZED = "authorized"
    UNSUPPORTED = "unsupported_capability"
    CONSENT_REQUIRED = "consent_required"
    EVIDENCE_REQUIRED = "evidence_required"
    CONTRACT_MISSING = "semantic_validation"


def feature_for_control(control: str) -> ModelFeature | None:
    """Map public control identifiers to model capability identifiers."""
    if control == "settings_keepalive":
        return None
    try:
        return ModelFeature(control)
    except ValueError:
        return None


def decide_feature_authorization(
    *,
    capability_authorized: bool,
    experimental_scope_available: bool = False,
    consent_matches: bool = False,
    fresh_evidence_required: bool = False,
    fresh_evidence_available: bool = True,
    semantic_contract_available: bool,
) -> FeatureAuthorization:
    """Resolve feature authorization without reading or changing runtime state."""
    if not capability_authorized and not experimental_scope_available:
        return (
            FeatureAuthorization.EVIDENCE_REQUIRED
            if fresh_evidence_required and not fresh_evidence_available
            else FeatureAuthorization.UNSUPPORTED
        )
    if experimental_scope_available and not consent_matches:
        return FeatureAuthorization.CONSENT_REQUIRED
    if not semantic_contract_available:
        return FeatureAuthorization.CONTRACT_MISSING
    return FeatureAuthorization.AUTHORIZED


def decide_command_readiness(
    *,
    control: str,
    connected: bool,
    revoked: bool,
    authorization: FeatureAuthorization,
    group_decision: SnapshotReadiness,
    semantically_valid: bool,
) -> StateRejectionReason | Literal["ready"]:
    """Apply documented readiness precedence to one already sampled group."""
    if revoked:
        return "revoked"
    if not connected:
        return "disconnected"
    if authorization is FeatureAuthorization.UNSUPPORTED:
        return "unsupported_capability"
    if authorization is FeatureAuthorization.EVIDENCE_REQUIRED:
        return "stale_telemetry"
    if authorization is FeatureAuthorization.CONSENT_REQUIRED:
        return "unsupported_capability"
    if authorization is FeatureAuthorization.CONTRACT_MISSING:
        return "semantic_validation"
    if group_decision is not SnapshotReadiness.READY:
        return SNAPSHOT_REJECTION_REASONS[group_decision]
    if not semantically_valid:
        return "semantic_validation"
    return "ready"


__all__ = [
    "CONTROL_GROUPS",
    "CommandGroup",
    "FeatureAuthorization",
    "decide_command_readiness",
    "decide_feature_authorization",
    "decide_snapshot_readiness",
    "feature_for_control",
]
