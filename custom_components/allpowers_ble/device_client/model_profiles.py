"""Model profile types, evidence, and immutable support results."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    """Per-model command authorization flags."""

    read_telemetry: bool
    write_output_controls: bool
    write_settings_controls: bool
    write_settings_keepalive: bool


READ_ONLY_CAPABILITIES = ModelCapabilities(
    read_telemetry=True,
    write_output_controls=False,
    write_settings_controls=False,
    write_settings_keepalive=False,
)

FULL_R600_CAPABILITIES = ModelCapabilities(
    read_telemetry=True,
    write_output_controls=True,
    write_settings_controls=True,
    write_settings_keepalive=True,
)

_VERIFIED_R600_REVISIONS = {
    ("0.3", 0x03): "r600-hw-0.3",
}


class ModelFeature(StrEnum):
    """Stable feature identifiers shared with the HIL evidence matrix."""

    AC_OUTPUT = "ac_output"
    DC_OUTPUT = "dc_output"
    LIGHT_OUTPUT = "light_output"
    ECO_MODE = "eco_mode"
    WORK_MODE = "work_mode"
    ECO_TIMEOUT = "eco_timeout"
    CAR_CHARGER = "car_charger"
    TELEMETRY = "telemetry"


@dataclass(frozen=True, slots=True)
class ExperimentalControlPolicy:
    """Reviewed opt-in scope for experimental controls."""

    scope: str
    hardware: tuple[str, int] | None
    firmware: tuple[str, int] | None
    features: frozenset[ModelFeature]
    requires_status_contract: bool = False


EXPERIMENTAL_CONTROL_POLICIES: Mapping[str, ExperimentalControlPolicy] = (
    MappingProxyType(
        {
            "ap-r1500-lite-hw-0.1-evidence": ExperimentalControlPolicy(
                scope="ap-r1500-lite/hw-0.1/fw-0.6/v1",
                hardware=("0.1", 0x01),
                firmware=("0.6", 0x06),
                features=frozenset({ModelFeature.AC_OUTPUT, ModelFeature.DC_OUTPUT}),
            ),
            "ap-s700-v2.0-evidence": ExperimentalControlPolicy(
                scope="ap-s700-v2.0/hw-unreported/fw-unreported/v1",
                hardware=None,
                firmware=None,
                features=frozenset({ModelFeature.AC_OUTPUT, ModelFeature.DC_OUTPUT}),
                requires_status_contract=True,
            ),
        }
    )
)


class PhysicalPresence(StrEnum):
    """Evidence-backed physical presence; protocol bits do not establish it."""

    PRESENT = "present"
    ABSENT = "absent"
    UNKNOWN = "unknown"


class FeatureQualification(StrEnum):
    """Evidence-matrix state, kept separate from either authorization."""

    PENDING = "pending"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True, slots=True)
class ModelFeatureCapability:
    """Immutable metadata for one feature in an exact model profile."""

    feature: ModelFeature | str
    physical_presence: PhysicalPresence
    production_authorized: bool = False
    hil_candidate_eligible: bool = False
    qualification: FeatureQualification = FeatureQualification.PENDING
    read_authorized: bool = False
    evidence: str = ""


@dataclass(frozen=True, slots=True)
class ModelFeatureProfile:
    """Immutable feature inventory scoped to a model and hardware revision."""

    profile: str
    model: str
    hardware_revision: str
    firmware_evidence: str | None
    features: Mapping[ModelFeature, ModelFeatureCapability]


def _feature_profile(
    profile: str,
    model: str,
    hardware_revision: str,
    *,
    physical: Mapping[ModelFeature, PhysicalPresence],
    production: frozenset[ModelFeature] = frozenset(),
    readable: frozenset[ModelFeature] = frozenset(),
    evidence: Mapping[ModelFeature, str] | None = None,
    firmware_evidence: str | None = None,
) -> ModelFeatureProfile:
    evidence = evidence or {}
    features = {
        feature: ModelFeatureCapability(
            feature=feature,
            physical_presence=physical.get(feature, PhysicalPresence.UNKNOWN),
            production_authorized=feature in production,
            hil_candidate_eligible=False,
            qualification=FeatureQualification.PENDING,
            read_authorized=feature in readable,
            evidence=evidence.get(feature, ""),
        )
        for feature in ModelFeature
    }
    return ModelFeatureProfile(
        profile=profile,
        model=model,
        hardware_revision=hardware_revision,
        firmware_evidence=firmware_evidence,
        features=MappingProxyType(features),
    )


_R600_FEATURE_PRODUCTION = frozenset(
    {
        ModelFeature.AC_OUTPUT,
        ModelFeature.DC_OUTPUT,
        ModelFeature.LIGHT_OUTPUT,
        ModelFeature.ECO_MODE,
        ModelFeature.WORK_MODE,
        ModelFeature.ECO_TIMEOUT,
        ModelFeature.CAR_CHARGER,
    }
)


class ModelClassification(StrEnum):
    """Public classifications used by model support."""

    VERIFIED = "verified"
    EXPERIMENTAL_READ_ONLY = "experimental_read_only"
    REJECTED = "rejected"
    IDENTITY_CONFLICT = "identity_conflict"


class FallbackProfile(StrEnum):
    """Public profile identifiers for models without verified revision support."""

    R1500_LITE_UNVERIFIED = "ap-r1500-lite-unverified-revision"
    R600_UNVERIFIED = "r600-unverified-revision"
    KNOWN_DIFFERENT_PROTOCOL = "rejected-known-different-protocol"
    AP_S_EXPERIMENTAL = "ap-s-experimental"
    GENERIC_ALLPOWERS = "generic-allpowers-experimental"
    SERVICE_UUID_EXPERIMENTAL = "service-uuid-experimental"
    IDENTITY_CONFLICT = "identity-conflict-read-only"


GENERIC_MODEL_DISPLAY = "BLE power station"


@dataclass(frozen=True, slots=True)
class ModelSupport:
    """Known compatibility information for an advertised device name."""

    model: str
    supported: bool
    verified: bool
    classification: str
    profile: str
    capabilities: ModelCapabilities
    evidence: str
    reason: str | None = None
    passive_telemetry: bool = False


MODEL_FEATURE_PROFILES: Mapping[str, ModelFeatureProfile] = MappingProxyType(
    {
        profile: _feature_profile(
            profile,
            model,
            "0.3",
            physical={},
            production=_R600_FEATURE_PRODUCTION,
            readable=frozenset({ModelFeature.TELEMETRY}),
            evidence={
                feature: "Transitional production allowance from ADR 0017; "
                "physical qualification remains pending."
                for feature in _R600_FEATURE_PRODUCTION
            },
        )
        for profile, model in (
            ("r600-hw-0.3", "R600"),
            ("volix-p1800-hw-0.3", "VOLIX P1800"),
        )
    }
    | {
        "ap-r1500-lite-hw-0.1-evidence": _feature_profile(
            "ap-r1500-lite-hw-0.1-evidence",
            "AP R1500 LITE",
            "0.1",
            firmware_evidence="Experimental AC/DC scope requires current-session FW 0.6/raw 0x06",
            physical={
                ModelFeature.AC_OUTPUT: PhysicalPresence.PRESENT,
                ModelFeature.DC_OUTPUT: PhysicalPresence.PRESENT,
                ModelFeature.LIGHT_OUTPUT: PhysicalPresence.ABSENT,
            },
            readable=frozenset({ModelFeature.TELEMETRY}),
            evidence={
                ModelFeature.AC_OUTPUT: (
                    "AC off/on were reported in issue #248. Follow-ups also report "
                    "about 20 seconds of telemetry silence/reconnects and an AC-off "
                    "service call that returned success without changing the output. "
                    "The earlier E2 was attributed to a pre-existing fault after "
                    "restart; no production write authorization. Experimental AC "
                    "access is separately scope- and consent-gated."
                ),
                ModelFeature.DC_OUTPUT: (
                    "DC on/off were reported in issue #248. A DC write was once "
                    "followed by about 20 seconds of telemetry silence/reconnect; "
                    "no production write authorization. Experimental DC access is "
                    "separately scope- and consent-gated."
                ),
                ModelFeature.LIGHT_OUTPUT: (
                    "No physical light reported; echoed protocol bit 0x20 is not proof."
                ),
                ModelFeature.ECO_MODE: (
                    "ECO on/off transitions were reported in issue #248. Settings "
                    "writes were followed by telemetry silence/reconnects; no write "
                    "authorization."
                ),
                ModelFeature.WORK_MODE: (
                    "Work-mode transitions were reported in issue #248. Settings "
                    "writes were followed by telemetry silence/reconnects; no write "
                    "authorization."
                ),
                ModelFeature.ECO_TIMEOUT: (
                    "ECO timeout 6 h to 2 h and back was reported in issue #248. "
                    "Settings writes were followed by telemetry silence/reconnects; "
                    "no write authorization."
                ),
                ModelFeature.CAR_CHARGER: (
                    "Car-charger control was not tested in issue #248."
                ),
            },
        )
    }
    | {
        "ap-s700-v2.0-evidence": _feature_profile(
            "ap-s700-v2.0-evidence",
            "S700 V2.0",
            "unreported",
            firmware_evidence="Firmware revision is not available in runtime evidence",
            physical={
                ModelFeature.AC_OUTPUT: PhysicalPresence.PRESENT,
                ModelFeature.DC_OUTPUT: PhysicalPresence.PRESENT,
                ModelFeature.LIGHT_OUTPUT: PhysicalPresence.PRESENT,
            },
            readable=frozenset({ModelFeature.TELEMETRY}),
            evidence={
                ModelFeature.AC_OUTPUT: (
                    "One contributor-reported physical unit and local-adapter route; "
                    "AC off/on effects observed in issue #608. Firmware is unavailable; "
                    "experimental control requires a fresh compatible status contract."
                ),
                ModelFeature.DC_OUTPUT: (
                    "One contributor-reported physical unit and local-adapter route; "
                    "DC off/on effects observed in issue #608. Firmware is unavailable; "
                    "experimental control requires a fresh compatible status contract."
                ),
                ModelFeature.LIGHT_OUTPUT: (
                    "Light transitions were observed in issue #608; light control is not exposed."
                ),
            },
        )
    }
)

VERIFIED_VOLIX_SUPPORT = ModelSupport(
    model="VOLIX P1800",
    supported=True,
    verified=True,
    classification=ModelClassification.VERIFIED.value,
    profile="r600-hw-0.3",
    capabilities=FULL_R600_CAPABILITIES,
    evidence="VOLIX P1800 reports the verified R600 hardware revision and uses the same status/settings frames",
)

VERIFIED_R600_SUPPORT = ModelSupport(
    model="R600",
    supported=True,
    verified=True,
    classification=ModelClassification.VERIFIED.value,
    profile="r600-hw-0.3",
    capabilities=FULL_R600_CAPABILITIES,
    evidence="Verified R600 profile matched by model family and hardware revision",
)

R1500_EVIDENCE_SUPPORT = ModelSupport(
    model="AP R1500 LITE",
    supported=True,
    verified=False,
    classification=ModelClassification.EXPERIMENTAL_READ_ONLY.value,
    profile="ap-r1500-lite-hw-0.1-evidence",
    capabilities=READ_ONLY_CAPABILITIES,
    evidence="Exact AP R1500 LITE HW 0.1/raw 0x01 and FW 0.6/raw 0x06 have reviewed experimental AC/DC scopes; no physical qualification",
    reason="AC and DC remain disabled until individually opted in for the exact live scope",
)

S700_V2_SUPPORT = ModelSupport(
    model="S700 V2.0",
    supported=True,
    verified=False,
    classification=ModelClassification.EXPERIMENTAL_READ_ONLY.value,
    profile="ap-s700-v2.0-evidence",
    capabilities=READ_ONLY_CAPABILITIES,
    evidence=(
        "One contributor-reported AP S700 V2.0 unit, firmware unavailable; "
        "passive telemetry and experimental AC/DC scopes require compatible live status"
    ),
    reason="AC and DC remain disabled until individually opted in for a compatible live status scope",
    passive_telemetry=True,
)

R1500_UNVERIFIED_SUPPORT = ModelSupport(
    model="AP R1500 LITE",
    supported=True,
    verified=False,
    classification=ModelClassification.EXPERIMENTAL_READ_ONLY.value,
    profile=FallbackProfile.R1500_LITE_UNVERIFIED.value,
    capabilities=READ_ONLY_CAPABILITIES,
    evidence="AP R1500 LITE identity without the exact hardware 0.1 revision",
    reason="Only the documented hardware 0.1 evidence profile is known",
)

R600_UNVERIFIED_SUPPORT = ModelSupport(
    model="R600",
    supported=True,
    verified=False,
    classification=ModelClassification.EXPERIMENTAL_READ_ONLY.value,
    profile=FallbackProfile.R600_UNVERIFIED.value,
    capabilities=READ_ONLY_CAPABILITIES,
    evidence="R600 family detected but hardware revision is not in the verified capability map",
    reason="R600 detected, but this hardware revision is not yet verified for write controls",
)

KNOWN_DIFFERENT_PROTOCOL_SUPPORT = ModelSupport(
    model="S500",
    supported=False,
    verified=False,
    classification=ModelClassification.REJECTED.value,
    profile=FallbackProfile.KNOWN_DIFFERENT_PROTOCOL.value,
    capabilities=READ_ONLY_CAPABILITIES,
    evidence="Known incompatible protocol family",
    reason="This hardware revision is known to use a different protocol",
)

AP_S_EXPERIMENTAL_SUPPORT = ModelSupport(
    model="S300",
    supported=True,
    verified=False,
    classification=ModelClassification.EXPERIMENTAL_READ_ONLY.value,
    profile=FallbackProfile.AP_S_EXPERIMENTAL.value,
    capabilities=READ_ONLY_CAPABILITIES,
    evidence="Protocol family candidate passed discovery/probe gates but lacks write-capability verification",
    reason="Protocol family match; hardware verification is still required and write controls remain disabled",
)

GENERIC_ALLPOWERS_SUPPORT = ModelSupport(
    model=GENERIC_MODEL_DISPLAY,
    supported=True,
    verified=False,
    classification=ModelClassification.EXPERIMENTAL_READ_ONLY.value,
    profile=FallbackProfile.GENERIC_ALLPOWERS.value,
    capabilities=READ_ONLY_CAPABILITIES,
    evidence="Generic advertisement with probe-only validation",
    reason="Generic ALLPOWERS advertisement; only telemetry is enabled until write capabilities are verified",
)

SERVICE_UUID_SUPPORT = ModelSupport(
    model=GENERIC_MODEL_DISPLAY,
    supported=True,
    verified=False,
    classification=ModelClassification.EXPERIMENTAL_READ_ONLY.value,
    profile=FallbackProfile.SERVICE_UUID_EXPERIMENTAL.value,
    capabilities=READ_ONLY_CAPABILITIES,
    evidence="Service UUID candidate with probe-only validation",
    reason="Matched by service UUID; only telemetry is enabled until write capabilities are verified",
)
