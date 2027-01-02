"""Pure precedence and authorization tests for command readiness."""

from __future__ import annotations

import pytest

from custom_components.allpowers_ble.device_client.decisions.readiness import (
    FeatureAuthorization,
    decide_command_readiness,
    decide_feature_authorization,
    feature_for_control,
)
from custom_components.allpowers_ble.device_client.model_support import ModelFeature
from custom_components.allpowers_ble.device_client.decisions.transactions import (
    SnapshotReadiness,
)


@pytest.mark.parametrize(
    ("authorization", "snapshot", "valid", "revoked", "connected", "expected"),
    [
        (
            FeatureAuthorization.AUTHORIZED,
            SnapshotReadiness.READY,
            True,
            True,
            True,
            "revoked",
        ),
        (
            FeatureAuthorization.AUTHORIZED,
            SnapshotReadiness.READY,
            True,
            False,
            False,
            "disconnected",
        ),
        # Higher-precedence shutdown and transport causes win when combined.
        (
            FeatureAuthorization.AUTHORIZED,
            SnapshotReadiness.READY,
            True,
            True,
            False,
            "revoked",
        ),
        (
            FeatureAuthorization.UNSUPPORTED,
            SnapshotReadiness.READY,
            True,
            False,
            False,
            "disconnected",
        ),
        (
            FeatureAuthorization.UNSUPPORTED,
            SnapshotReadiness.READY,
            True,
            False,
            True,
            "unsupported_capability",
        ),
        # Authorization/evidence/contract resolution precedes group state.
        (
            FeatureAuthorization.UNSUPPORTED,
            SnapshotReadiness.CONFIRMATION_PENDING,
            True,
            False,
            True,
            "unsupported_capability",
        ),
        (
            FeatureAuthorization.EVIDENCE_REQUIRED,
            SnapshotReadiness.READY,
            True,
            False,
            True,
            "stale_telemetry",
        ),
        (
            FeatureAuthorization.EVIDENCE_REQUIRED,
            SnapshotReadiness.CONFIRMATION_PENDING,
            True,
            False,
            True,
            "stale_telemetry",
        ),
        (
            FeatureAuthorization.CONSENT_REQUIRED,
            SnapshotReadiness.READY,
            True,
            False,
            True,
            "unsupported_capability",
        ),
        (
            FeatureAuthorization.CONTRACT_MISSING,
            SnapshotReadiness.READY,
            True,
            False,
            True,
            "semantic_validation",
        ),
        (
            FeatureAuthorization.CONTRACT_MISSING,
            SnapshotReadiness.CONFIRMATION_PENDING,
            True,
            False,
            True,
            "semantic_validation",
        ),
        (
            FeatureAuthorization.AUTHORIZED,
            SnapshotReadiness.CONFIRMATION_PENDING,
            True,
            False,
            True,
            "confirmation_pending",
        ),
        (
            FeatureAuthorization.AUTHORIZED,
            SnapshotReadiness.CONFIRMATION_PENDING,
            False,
            False,
            True,
            "confirmation_pending",
        ),
        (
            FeatureAuthorization.AUTHORIZED,
            SnapshotReadiness.CONFIRMATION_TIMED_OUT,
            True,
            False,
            True,
            "confirmation_timed_out",
        ),
        (
            FeatureAuthorization.AUTHORIZED,
            SnapshotReadiness.CONFIRMATION_TIMED_OUT,
            False,
            False,
            True,
            "confirmation_timed_out",
        ),
        (
            FeatureAuthorization.AUTHORIZED,
            SnapshotReadiness.AMBIGUOUS_STATE,
            True,
            False,
            True,
            "ambiguous_state",
        ),
        (
            FeatureAuthorization.AUTHORIZED,
            SnapshotReadiness.AMBIGUOUS_STATE,
            False,
            False,
            True,
            "ambiguous_state",
        ),
        (
            FeatureAuthorization.AUTHORIZED,
            SnapshotReadiness.STALE_TELEMETRY,
            True,
            False,
            True,
            "stale_telemetry",
        ),
        (
            FeatureAuthorization.AUTHORIZED,
            SnapshotReadiness.READY,
            False,
            False,
            True,
            "semantic_validation",
        ),
        (
            FeatureAuthorization.AUTHORIZED,
            SnapshotReadiness.READY,
            True,
            False,
            True,
            "ready",
        ),
    ],
)
def test_readiness_reason_precedence(
    authorization: FeatureAuthorization,
    snapshot: SnapshotReadiness,
    valid: bool,
    revoked: bool,
    connected: bool,
    expected: str,
) -> None:
    assert (
        decide_command_readiness(
            control="ac_output",
            connected=connected,
            revoked=revoked,
            authorization=authorization,
            group_decision=snapshot,
            semantically_valid=valid,
        )
        == expected
    )


def test_feature_authorization_distinguishes_evidence_consent_and_contract() -> None:
    assert (
        decide_feature_authorization(
            capability_authorized=False,
            fresh_evidence_required=True,
            fresh_evidence_available=False,
            semantic_contract_available=True,
        )
        is FeatureAuthorization.EVIDENCE_REQUIRED
    )
    assert (
        decide_feature_authorization(
            capability_authorized=False,
            experimental_scope_available=True,
            consent_matches=False,
            semantic_contract_available=True,
        )
        is FeatureAuthorization.CONSENT_REQUIRED
    )
    assert (
        decide_feature_authorization(
            capability_authorized=True,
            semantic_contract_available=False,
        )
        is FeatureAuthorization.CONTRACT_MISSING
    )


def test_feature_for_control_maps_keepalive_and_rejects_unknown_names() -> None:
    assert feature_for_control("ac_output") is ModelFeature.AC_OUTPUT
    assert feature_for_control("settings_keepalive") is None
    assert feature_for_control("unknown") is None
