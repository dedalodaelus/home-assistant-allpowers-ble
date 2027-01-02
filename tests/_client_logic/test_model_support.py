"""Tests for conservative model-family detection."""

from dataclasses import replace
from types import MappingProxyType
from typing import Any, cast

import pytest
import custom_components.allpowers_ble.device_client.model_support as support_module

from custom_components.allpowers_ble.device_client.model_support import (
    MODEL_FEATURE_PROFILES,
    _VERIFIED_R600_REVISIONS,
    FeatureQualification,
    ModelFeature,
    ModelSupport,
    PhysicalPresence,
    canonical_model_identity,
    has_specific_model_identity,
    is_public_model_display,
    identify_model,
    model_feature_capability,
    experimental_control_scope,
    has_verified_r600_keepalive_candidate,
    resolve_runtime_model_support,
)
from custom_components.allpowers_ble.device_client.model_profiles import (
    ExperimentalControlPolicy,
)
from custom_components.allpowers_ble.protocol import (
    has_output_write_contract,
    has_settings_write_contract,
)
from tests.helpers import settings


@pytest.mark.parametrize(
    ("identity", "expected"),
    [
        ("R600", True),
        ("VOLIX P1800", True),
        ("AP R1500 LITE", False),
        ("AP S700 V2.0", False),
        ("AP S300", False),
        (None, False),
    ],
)
def test_verified_r600_keepalive_candidate_uses_revision_capability(
    identity: str | None, expected: bool
) -> None:
    assert has_verified_r600_keepalive_candidate(identity) is expected


@pytest.mark.parametrize(
    ("name", "expected"),
    (
        ("AP R600 V2.0", "R600"),
        ("AP R600 V2.0 CE3A", "R600"),
        ("ALLPOWERS R600", "R600"),
        ("allpowers r600", "R600"),
        ("R600", "R600"),
        ("Living room R600", None),
        ("AP R600 kitchen", None),
        ("AP R600 V2.0 TEST", None),
        ("AP R6000", None),
        ("AP S", None),
        ("AP S300", "AP S300"),
        ("AP S300 V2.0", "AP S300"),
        ("AP S300 V3.0", "AP S300"),
        ("AP S300 V2.0 1A2B", "AP S300"),
        ("AP S3000", "AP S3000"),
        ("AP S300 PRO", None),
        ("AP S500 V2.0 CE3A", "AP S500"),
        ("AP S700 V2.0", "S700 V2.0"),
        ("AP S700 V2.0 CE3A", "S700 V2.0"),
        ("S700 V2.0", "S700 V2.0"),
        ("VOLIX P1800 CE3A", "VOLIX P1800"),
        ("AP R1500 LITE", "AP R1500 LITE"),
        ("AP R1500 LITE 1A2B", "AP R1500 LITE"),
        ("AP R1500 LITE kitchen", None),
    ),
)
def test_model_identity_is_specific_and_canonical(
    name: str, expected: str | None
) -> None:
    assert canonical_model_identity(name) == expected
    assert has_specific_model_identity(name) is (expected is not None)
    if expected == "S700 V2.0":
        assert is_public_model_display(expected)


@pytest.mark.parametrize(
    ("hardware_version", "raw_hardware_version", "expected_profile"),
    (("0.3", 0x03, "r600-hw-0.3"),),
)
@pytest.mark.parametrize("name", ["ALLPOWERS R600", "AP R600 V2.0 CE3A"])
def test_r600_is_verified(
    name: str,
    hardware_version: str,
    raw_hardware_version: int,
    expected_profile: str,
) -> None:
    support = identify_model(
        name,
        hardware_version=hardware_version,
        raw_hardware_version=raw_hardware_version,
    )

    assert support.model == "R600"
    assert support.supported is True
    assert support.verified is True
    assert support.classification == "verified"
    assert support.profile == expected_profile
    assert support.capabilities.write_output_controls is True
    assert support.capabilities.write_settings_controls is True
    assert support.reason is None


def test_r600_unknown_revision_is_read_only_experimental() -> None:
    support = identify_model(
        "ALLPOWERS R600",
        hardware_version="9.9",
        raw_hardware_version=0x99,
    )

    assert support.supported is True
    assert support.verified is False
    assert support.classification == "experimental_read_only"
    assert support.capabilities.read_telemetry is True
    assert support.capabilities.write_output_controls is False
    assert support.capabilities.write_settings_controls is False
    assert support.capabilities.write_settings_keepalive is False


def test_every_verified_r600_revision_has_contracts_for_authorized_groups() -> None:
    for identity in ("ALLPOWERS R600", "VOLIX P1800"):
        for (
            hardware_version,
            raw_hardware_version,
        ), _profile in _VERIFIED_R600_REVISIONS.items():
            support = identify_model(
                identity,
                hardware_version=hardware_version,
                raw_hardware_version=raw_hardware_version,
            )
            assert support.capabilities.write_output_controls
            assert support.capabilities.write_settings_controls
            assert support.capabilities.write_settings_keepalive
            assert has_output_write_contract(support.profile)
            assert has_settings_write_contract(support.profile)


def test_r1500_experimental_scope_requires_exact_session_revision() -> None:
    support = resolve_runtime_model_support(
        "AP R1500 LITE", hardware_version="0.1", raw_hardware_version=0x01
    )
    exact = settings(
        hardware_version="0.1",
        raw_hardware_version=0x01,
        firmware_version="0.6",
        raw_firmware_version=0x06,
    )
    scope = "ap-r1500-lite/hw-0.1/fw-0.6/v1"

    assert experimental_control_scope(support, ModelFeature.AC_OUTPUT, exact) == scope
    assert experimental_control_scope(support, ModelFeature.DC_OUTPUT, exact) == scope
    assert experimental_control_scope(support, ModelFeature.LIGHT_OUTPUT, exact) is None
    assert experimental_control_scope(support, ModelFeature.AC_OUTPUT, None) is None
    assert (
        experimental_control_scope(
            support, ModelFeature.AC_OUTPUT, settings(raw_hardware_version=2)
        )
        is None
    )
    assert (
        experimental_control_scope(
            support,
            ModelFeature.AC_OUTPUT,
            settings(
                hardware_version="0.1",
                raw_hardware_version=0x01,
                firmware_version="0.5",
                raw_firmware_version=5,
            ),
        )
        is None
    )


def test_experimental_scope_handles_unknown_and_optional_revision_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = resolve_runtime_model_support(
        "AP R1500 LITE", hardware_version="0.1", raw_hardware_version=1
    )
    assert experimental_control_scope(base, "not-a-feature", settings()) is None
    assert (
        experimental_control_scope(
            replace(base, profile="missing"), ModelFeature.AC_OUTPUT, settings()
        )
        is None
    )

    policy = ExperimentalControlPolicy(
        scope="test-profile/v1",
        hardware=None,
        firmware=None,
        features=frozenset({ModelFeature.AC_OUTPUT, ModelFeature.LIGHT_OUTPUT}),
    )
    monkeypatch.setattr(
        support_module,
        "EXPERIMENTAL_CONTROL_POLICIES",
        MappingProxyType({"test-profile": policy}),
    )
    monkeypatch.setattr(
        support_module,
        "model_feature_capability",
        lambda support, feature: replace(
            model_feature_capability(base, feature),
            physical_presence=(
                PhysicalPresence.PRESENT
                if feature is ModelFeature.AC_OUTPUT
                else PhysicalPresence.ABSENT
            ),
        ),
    )
    assert (
        experimental_control_scope(
            replace(base, profile="test-profile"),
            ModelFeature.AC_OUTPUT,
            settings(hardware_version="9.9", raw_hardware_version=99),
        )
        == "test-profile/v1"
    )
    assert (
        experimental_control_scope(
            replace(base, profile="test-profile"),
            ModelFeature.LIGHT_OUTPUT,
            settings(),
        )
        is None
    )


def test_writable_feature_profiles_are_explicitly_allowlisted() -> None:
    writable = {
        profile_id
        for profile_id, profile in MODEL_FEATURE_PROFILES.items()
        if any(cap.production_authorized for cap in profile.features.values())
    }
    assert writable == {"r600-hw-0.3", "volix-p1800-hw-0.3"}


def test_s500_and_other_s700_revisions_are_rejected() -> None:
    for name, expected in (
        ("AP S500", "S500"),
        ("AP S500 V2 CE3A", "S500"),
        ("AP S500 V2.0 CE3A", "S500"),
        ("AP S700 V2", "S700"),
        ("AP S700 V2 CE3A", "S700"),
        ("AP S700 V2.1", "S700"),
        ("AP S700 V3.0", "S700"),
    ):
        support = identify_model(name)
        assert support.model == expected
        assert support.supported is False
        assert support.verified is False
        assert support.classification == "rejected"
        assert "different protocol" in (support.reason or "")
        assert (
            model_feature_capability(support, ModelFeature.TELEMETRY).read_authorized
            is False
        )


@pytest.mark.parametrize("name", ["XAP S700 V2.0", "AP S700 V2.0 ZZ99"])
def test_malformed_s700_identity_cannot_select_s700_profile(name: str) -> None:
    support = identify_model(name)
    assert support.model != "S700 V2.0"
    assert support.profile != "ap-s700-v2.0-evidence"


def test_s700_v2_is_passive_and_requires_compatible_status_for_opt_in() -> None:
    support = identify_model("AP S700 V2.0")
    scope = "ap-s700-v2.0/hw-unreported/fw-unreported/v1"

    assert support.model == "S700 V2.0"
    assert support.supported and not support.verified
    assert support.classification == "experimental_read_only"
    assert support.passive_telemetry
    assert support.capabilities.read_telemetry
    assert not support.capabilities.write_output_controls
    assert model_feature_capability(support, ModelFeature.TELEMETRY).read_authorized
    assert experimental_control_scope(support, ModelFeature.AC_OUTPUT, None) is None
    assert (
        experimental_control_scope(
            support, ModelFeature.AC_OUTPUT, None, status_compatible=True
        )
        == scope
    )
    assert (
        experimental_control_scope(
            support, ModelFeature.LIGHT_OUTPUT, None, status_compatible=True
        )
        is None
    )
    assert (
        experimental_control_scope(
            resolve_runtime_model_support("AP S700 V2.0", identity_conflicted=True),
            ModelFeature.AC_OUTPUT,
            None,
            status_compatible=True,
        )
        is None
    )


def test_ap_s_family_is_unverified() -> None:
    support = identify_model("AP S300")

    assert support.model == "S300"
    assert support.supported is True
    assert support.verified is False
    assert support.classification == "experimental_read_only"
    assert support.capabilities.write_output_controls is False
    assert support.capabilities.write_settings_controls is False


@pytest.mark.parametrize(("hardware", "raw"), (("0.3", 3), ("0.1", 1)))
def test_s300_revision_signatures_remain_telemetry_only(
    hardware: str, raw: int
) -> None:
    support = identify_model(
        "AP S300", hardware_version=hardware, raw_hardware_version=raw
    )
    assert support.profile == "ap-s-experimental"
    assert support.capabilities.write_output_controls is False
    assert support.capabilities.write_settings_controls is False
    assert support.capabilities.write_settings_keepalive is False
    for feature in ModelFeature:
        capability = model_feature_capability(support, feature)
        assert capability.production_authorized is False
        assert capability.hil_candidate_eligible is False
        assert experimental_control_scope(support, feature, settings()) is None
    assert not has_output_write_contract(support.profile)
    assert not has_settings_write_contract(support.profile)


def test_generic_allpowers_requires_probe() -> None:
    support = identify_model("ALLPOWERS Power Station")

    assert support.supported is True
    assert support.model == "BLE power station"
    assert support.classification == "experimental_read_only"
    assert "telemetry" in (support.reason or "")


def test_service_uuid_only_candidate_requires_probe() -> None:
    support = identify_model("Unknown")

    assert support.supported is True
    assert support.verified is False
    assert support.classification == "experimental_read_only"
    assert "service UUID" in (support.reason or "")
    assert (
        model_feature_capability(support, ModelFeature.TELEMETRY).read_authorized
        is True
    )


def test_unnamed_candidate_requires_probe() -> None:
    support = identify_model(None)

    assert support.supported is True
    assert support.verified is False
    assert "service UUID" in (support.reason or "")


def test_volix_p1800_hw_0_3_uses_verified_r600_profile() -> None:
    support = identify_model(
        "VOLIX P1800",
        hardware_version="0.3",
        raw_hardware_version=0x03,
    )

    assert support.model == "VOLIX P1800"
    assert support.supported is True
    assert support.verified is True
    assert support.classification == "verified"
    assert support.profile == "r600-hw-0.3"
    assert support.capabilities.write_output_controls is True
    assert support.capabilities.write_settings_controls is True
    assert support.reason is None


def test_volix_p1800_unknown_revision_stays_read_only() -> None:
    revisions: tuple[tuple[str | None, int | None], ...] = (
        (None, None),
        ("9.9", 0x99),
    )
    for hardware_version, raw_hardware_version in revisions:
        support = identify_model(
            "VOLIX P1800",
            hardware_version=hardware_version,
            raw_hardware_version=raw_hardware_version,
        )
        assert support.supported is True
        assert support.verified is False
        assert support.capabilities.write_output_controls is False
        assert support.capabilities.write_settings_controls is False


def test_other_volix_models_are_not_verified() -> None:
    support = identify_model(
        "VOLIX P2400",
        hardware_version="0.3",
        raw_hardware_version=0x03,
    )

    assert support.verified is False
    assert support.capabilities.write_output_controls is False


def test_r1500_lite_hw_01_is_evidence_only_and_fail_closed() -> None:
    support = identify_model("AP R1500 LITE 1A2B", hardware_version="0.1")

    assert support.profile == "ap-r1500-lite-hw-0.1-evidence"
    assert support.capabilities.write_output_controls is False
    assert support.capabilities.write_settings_controls is False
    assert (
        model_feature_capability(support, ModelFeature.AC_OUTPUT).physical_presence
        is PhysicalPresence.PRESENT
    )
    for feature in (
        ModelFeature.AC_OUTPUT,
        ModelFeature.DC_OUTPUT,
        ModelFeature.LIGHT_OUTPUT,
        ModelFeature.ECO_MODE,
        ModelFeature.WORK_MODE,
        ModelFeature.ECO_TIMEOUT,
        ModelFeature.CAR_CHARGER,
    ):
        capability = model_feature_capability(support, feature)
        assert capability.production_authorized is False
        assert capability.hil_candidate_eligible is False
    assert (
        model_feature_capability(support, ModelFeature.LIGHT_OUTPUT).physical_presence
        is PhysicalPresence.ABSENT
    )
    assert (
        model_feature_capability(support, ModelFeature.LIGHT_OUTPUT).qualification
        is FeatureQualification.PENDING
    )
    assert (
        model_feature_capability(support, ModelFeature.DC_OUTPUT).physical_presence
        is PhysicalPresence.PRESENT
    )
    assert (
        model_feature_capability(support, ModelFeature.ECO_MODE).physical_presence
        is PhysicalPresence.UNKNOWN
    )


def test_r1500_lite_other_revision_and_conflict_do_not_match_evidence_profile() -> None:
    other_revision = identify_model("AP R1500 LITE", hardware_version="0.2")
    assert other_revision.profile == "ap-r1500-lite-unverified-revision"
    assert (
        model_feature_capability(
            other_revision, ModelFeature.DC_OUTPUT
        ).production_authorized
        is False
    )

    contradictory_revision = identify_model(
        "AP R1500 LITE", hardware_version="0.1", raw_hardware_version=0x02
    )
    assert contradictory_revision.profile == "ap-r1500-lite-unverified-revision"
    assert (
        model_feature_capability(
            contradictory_revision, ModelFeature.AC_OUTPUT
        ).production_authorized
        is False
    )

    conflicted = resolve_runtime_model_support(
        "AP R1500 LITE", hardware_version="0.1", identity_conflicted=True
    )
    assert conflicted.profile == "identity-conflict-read-only"
    assert (
        model_feature_capability(
            conflicted, ModelFeature.AC_OUTPUT
        ).production_authorized
        is False
    )


def test_feature_metadata_preserves_transitional_r600_and_volix_permissions() -> None:
    for name in ("AP R600", "VOLIX P1800"):
        support = identify_model(
            name, hardware_version="0.3", raw_hardware_version=0x03
        )
        for feature in (
            ModelFeature.AC_OUTPUT,
            ModelFeature.DC_OUTPUT,
            ModelFeature.LIGHT_OUTPUT,
            ModelFeature.ECO_MODE,
            ModelFeature.WORK_MODE,
            ModelFeature.ECO_TIMEOUT,
            ModelFeature.CAR_CHARGER,
        ):
            capability = model_feature_capability(support, feature)
            assert capability.production_authorized is True
            assert capability.hil_candidate_eligible is False
            assert capability.qualification is FeatureQualification.PENDING


def test_unknown_feature_profile_and_metadata_are_fail_closed_and_immutable() -> None:
    support = identify_model("Unknown")
    unknown = model_feature_capability(support, "future_control")
    assert unknown.production_authorized is False
    assert unknown.hil_candidate_eligible is False

    missing_support = model_feature_capability(
        cast(ModelSupport, "r600-hw-0.3"), ModelFeature.AC_OUTPUT
    )
    assert missing_support.production_authorized is False

    support = identify_model("AP R600", hardware_version="0.3", raw_hardware_version=3)
    with pytest.raises((AttributeError, TypeError)):
        cast(
            Any, model_feature_capability(support, ModelFeature.AC_OUTPUT)
        ).production_authorized = False


def test_feature_permissions_require_consistent_verified_model_support() -> None:
    verified = identify_model(
        "AP R600", hardware_version="0.3", raw_hardware_version=0x03
    )
    readonly = replace(
        identify_model("AP R600", hardware_version="9.9", raw_hardware_version=0x99),
        profile="r600-hw-0.3",
    )
    mismatched_model = replace(verified, model="AP R1500 LITE")
    readonly_capabilities = replace(
        verified, capabilities=identify_model("Unknown").capabilities
    )

    for inconsistent in (readonly, mismatched_model, readonly_capabilities):
        for feature in (ModelFeature.AC_OUTPUT, ModelFeature.ECO_MODE):
            assert (
                model_feature_capability(inconsistent, feature).production_authorized
                is False
            )


def test_unknown_revision_and_identity_conflict_cannot_use_writable_profile() -> None:
    unknown_revision = identify_model(
        "AP R600", hardware_version="9.9", raw_hardware_version=0x99
    )
    conflicted = resolve_runtime_model_support(
        "AP R600",
        hardware_version="0.3",
        raw_hardware_version=0x03,
        identity_conflicted=True,
    )

    for unresolved in (unknown_revision, conflicted):
        assert (
            model_feature_capability(
                unresolved, ModelFeature.AC_OUTPUT
            ).production_authorized
            is False
        )


def test_absent_physical_feature_does_not_assign_hil_qualification() -> None:
    support = identify_model("AP R1500 LITE", hardware_version="0.1")
    light = model_feature_capability(support, ModelFeature.LIGHT_OUTPUT)

    assert light.physical_presence is PhysicalPresence.ABSENT
    assert light.qualification is FeatureQualification.PENDING
    assert light.production_authorized is False
    assert light.hil_candidate_eligible is False
