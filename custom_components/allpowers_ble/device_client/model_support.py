"""Model detection and compatibility policy."""

from __future__ import annotations

from dataclasses import replace
import re
from typing import Protocol

from .model_profiles import (
    ModelCapabilities as ModelCapabilities,
    READ_ONLY_CAPABILITIES as READ_ONLY_CAPABILITIES,
    FULL_R600_CAPABILITIES as FULL_R600_CAPABILITIES,
    _VERIFIED_R600_REVISIONS as _VERIFIED_R600_REVISIONS,
    ModelFeature as ModelFeature,
    EXPERIMENTAL_CONTROL_POLICIES as EXPERIMENTAL_CONTROL_POLICIES,
    PhysicalPresence as PhysicalPresence,
    FeatureQualification as FeatureQualification,
    ModelFeatureCapability as ModelFeatureCapability,
    ModelFeatureProfile as ModelFeatureProfile,
    _feature_profile as _feature_profile,
    _R600_FEATURE_PRODUCTION as _R600_FEATURE_PRODUCTION,
    MODEL_FEATURE_PROFILES as MODEL_FEATURE_PROFILES,
    ModelClassification as ModelClassification,
    FallbackProfile as FallbackProfile,
    GENERIC_MODEL_DISPLAY as GENERIC_MODEL_DISPLAY,
    ModelSupport as ModelSupport,
    VERIFIED_VOLIX_SUPPORT as VERIFIED_VOLIX_SUPPORT,
    VERIFIED_R600_SUPPORT as VERIFIED_R600_SUPPORT,
    R1500_EVIDENCE_SUPPORT as R1500_EVIDENCE_SUPPORT,
    S700_V2_SUPPORT as S700_V2_SUPPORT,
    R1500_UNVERIFIED_SUPPORT as R1500_UNVERIFIED_SUPPORT,
    R600_UNVERIFIED_SUPPORT as R600_UNVERIFIED_SUPPORT,
    KNOWN_DIFFERENT_PROTOCOL_SUPPORT as KNOWN_DIFFERENT_PROTOCOL_SUPPORT,
    AP_S_EXPERIMENTAL_SUPPORT as AP_S_EXPERIMENTAL_SUPPORT,
    GENERIC_ALLPOWERS_SUPPORT as GENERIC_ALLPOWERS_SUPPORT,
    SERVICE_UUID_SUPPORT as SERVICE_UUID_SUPPORT,
)


class _SessionSettingsRevision(Protocol):
    """Structural view of current-session settings revision fields."""

    @property
    def hardware_version(self) -> str: ...

    @property
    def raw_hardware_version(self) -> int: ...

    @property
    def firmware_version(self) -> str: ...

    @property
    def raw_firmware_version(self) -> int: ...


_DEVICE_SUFFIX = r"(?:\s+[A-F0-9]{4})?"
_R600_IDENTITY_RE = re.compile(
    rf"^(?:(?:ALLPOWERS|AP)\s+)?R600(?:\s+V\d+(?:\.\d+)*)?{_DEVICE_SUFFIX}$"
)
_VOLIX_P1800_IDENTITY_RE = re.compile(
    rf"^VOLIX\s+P1800(?:\s+V\d+(?:\.\d+)*)?{_DEVICE_SUFFIX}$"
)
_AP_S_IDENTITY_RE = re.compile(
    rf"^AP\s+(S\d{{3,4}})(?:\s+V\d+(?:\.\d+)*)?{_DEVICE_SUFFIX}$"
)
_AP_R1500_LITE_IDENTITY_RE = re.compile(
    rf"^AP\s+R1500\s+LITE(?:\s+V\d+(?:\.\d+)*)?{_DEVICE_SUFFIX}$"
)
_AP_S700_V2_IDENTITY_RE = re.compile(rf"^(?:AP\s+)?S700\s+V2\.0{_DEVICE_SUFFIX}$")


def model_feature_capability(
    support: ModelSupport, feature: ModelFeature | str
) -> ModelFeatureCapability:
    """Return effective feature metadata for a consistent resolved device."""
    try:
        feature_id = ModelFeature(feature)
    except ValueError:
        # Unknown feature IDs have no permission and no physical inference.
        return ModelFeatureCapability(
            feature=str(feature),
            physical_presence=PhysicalPresence.UNKNOWN,
            evidence="Unknown feature identifier",
        )
    if not _is_model_support(support):
        return ModelFeatureCapability(
            feature=feature_id,
            physical_presence=PhysicalPresence.UNKNOWN,
            evidence="A resolved model support record is required",
        )

    profile_id = support.profile
    profile_model: str | None = None
    legacy_write_enabled = False
    if (
        support.model == "R600"
        and profile_id == "r600-hw-0.3"
        and support.supported
        and support.verified
        and support.classification == "verified"
    ):
        profile_model = "R600"
        legacy_write_enabled = (
            support.capabilities.write_output_controls
            if feature_id
            in {
                ModelFeature.AC_OUTPUT,
                ModelFeature.DC_OUTPUT,
                ModelFeature.LIGHT_OUTPUT,
            }
            else support.capabilities.write_settings_controls
        )
    elif (
        support.model == "VOLIX P1800"
        and profile_id == "r600-hw-0.3"
        and support.supported
        and support.verified
        and support.classification == "verified"
    ):
        # Keep the historical shared R600 code-profile alias for VOLIX.
        profile_id = "volix-p1800-hw-0.3"
        profile_model = "VOLIX P1800"
        legacy_write_enabled = (
            support.capabilities.write_output_controls
            if feature_id
            in {
                ModelFeature.AC_OUTPUT,
                ModelFeature.DC_OUTPUT,
                ModelFeature.LIGHT_OUTPUT,
            }
            else support.capabilities.write_settings_controls
        )
    elif (
        support.model == "AP R1500 LITE"
        and profile_id == "ap-r1500-lite-hw-0.1-evidence"
        and support.supported
        and not support.verified
        and support.classification == "experimental_read_only"
    ):
        profile_model = "AP R1500 LITE"
    elif (
        support.model == "S700 V2.0"
        and profile_id == "ap-s700-v2.0-evidence"
        and support.supported
        and not support.verified
        and support.classification == "experimental_read_only"
    ):
        profile_model = "S700 V2.0"

    record = MODEL_FEATURE_PROFILES.get(profile_id)
    if record is not None and record.model == profile_model:
        declaration = record.features[feature_id]
        return replace(
            declaration,
            production_authorized=(
                declaration.production_authorized and legacy_write_enabled
            ),
            read_authorized=(
                declaration.read_authorized and support.capabilities.read_telemetry
            ),
        )
    # Preserve the established telemetry-only fallback without granting writes.
    return ModelFeatureCapability(
        feature=feature_id,
        physical_presence=PhysicalPresence.UNKNOWN,
        read_authorized=(
            feature_id is ModelFeature.TELEMETRY
            and support.capabilities.read_telemetry
            and support.supported
            and support.classification != "rejected"
        ),
        evidence="No consistent exact model/revision feature profile is available",
    )


def _is_model_support(value: object) -> bool:
    """Keep the runtime guard meaningful even when static callers are typed."""
    return isinstance(value, ModelSupport)


def canonical_model_identity(name: str | None) -> str | None:
    """Return a stable family identity for a specifically identifying name."""
    normalized = (name or "").strip().upper()
    if _R600_IDENTITY_RE.fullmatch(normalized):
        return "R600"
    if _VOLIX_P1800_IDENTITY_RE.fullmatch(normalized):
        return "VOLIX P1800"
    if _AP_R1500_LITE_IDENTITY_RE.fullmatch(normalized):
        return "AP R1500 LITE"
    if _AP_S700_V2_IDENTITY_RE.fullmatch(normalized):
        return "S700 V2.0"
    match = _AP_S_IDENTITY_RE.fullmatch(normalized)
    if match:
        return f"AP {match.group(1)}"
    return None


def has_specific_model_identity(name: str | None) -> bool:
    """Return whether a name identifies a model family rather than a placeholder."""
    return canonical_model_identity(name) is not None


def is_public_model_display(value: str) -> bool:
    """Match the exact display forms produced by model support."""
    return (
        value == GENERIC_MODEL_DISPLAY
        or (not value.startswith("AP S") and canonical_model_identity(value) == value)
        or (
            value.startswith("S")
            and canonical_model_identity(f"AP {value}") == f"AP {value}"
        )
    )


def identify_model(
    name: str | None,
    *,
    hardware_version: str | None = None,
    raw_hardware_version: int | None = None,
) -> ModelSupport:
    """Identify known protocol families without guessing across incompatible units."""
    normalized = (name or "").strip().upper()
    identity = canonical_model_identity(name)
    normalized_hw = (hardware_version or "").strip()
    revision_profile: str | None = None
    if normalized_hw and raw_hardware_version is not None:
        revision_profile = _VERIFIED_R600_REVISIONS.get(
            (normalized_hw, raw_hardware_version)
        )

    if identity == "VOLIX P1800" and revision_profile is not None:
        return replace(VERIFIED_VOLIX_SUPPORT, profile=revision_profile)

    if identity == "R600" and revision_profile is not None:
        return replace(VERIFIED_R600_SUPPORT, profile=revision_profile)

    if identity == "AP R1500 LITE":
        if normalized_hw == "0.1" and raw_hardware_version in (None, 0x01):
            return R1500_EVIDENCE_SUPPORT
        return R1500_UNVERIFIED_SUPPORT
    if identity == "S700 V2.0":
        return S700_V2_SUPPORT

    if identity == "R600":
        return R600_UNVERIFIED_SUPPORT
    if identity in {"AP S500", "AP S700"}:
        return replace(
            KNOWN_DIFFERENT_PROTOCOL_SUPPORT, model=identity.removeprefix("AP ")
        )
    if identity is not None and identity.startswith("AP S"):
        return replace(AP_S_EXPERIMENTAL_SUPPORT, model=identity.removeprefix("AP "))
    if normalized.startswith("ALLPOWERS"):
        return GENERIC_ALLPOWERS_SUPPORT
    return SERVICE_UUID_SUPPORT


def resolve_runtime_model_support(
    name: str | None,
    *,
    hardware_version: str | None = None,
    raw_hardware_version: int | None = None,
    identity_conflicted: bool = False,
) -> ModelSupport:
    """Apply one shared runtime authorization policy to the observed evidence."""
    support = identify_model(
        name,
        hardware_version=hardware_version,
        raw_hardware_version=raw_hardware_version,
    )
    if not identity_conflicted:
        return support
    return replace(
        support,
        verified=False,
        classification=ModelClassification.IDENTITY_CONFLICT.value,
        profile=FallbackProfile.IDENTITY_CONFLICT.value,
        capabilities=READ_ONLY_CAPABILITIES,
        reason="Conflicting model identities require a fresh identifying observation",
    )


def resolve_session_model_support(
    identity: str | None,
    *,
    session_revision: tuple[str | None, int | None] | None,
    settings: _SessionSettingsRevision | None,
    settings_fresh: bool,
    identity_conflicted: bool,
) -> ModelSupport:
    """Resolve identity from active-session revision or fresh session settings."""
    revision = session_revision
    if revision is None and settings_fresh and settings is not None:
        revision = (settings.hardware_version, settings.raw_hardware_version)
    return resolve_runtime_model_support(
        identity,
        hardware_version=revision[0] if revision is not None else None,
        raw_hardware_version=revision[1] if revision is not None else None,
        identity_conflicted=identity_conflicted,
    )


def has_verified_r600_keepalive_candidate(identity: str | None) -> bool:
    """Whether any verified R600 revision enables settings keepalive."""
    return any(
        identify_model(
            identity, hardware_version=hardware, raw_hardware_version=raw
        ).capabilities.write_settings_keepalive
        for hardware, raw in _VERIFIED_R600_REVISIONS
    )


def experimental_control_scope(
    support: ModelSupport,
    feature: ModelFeature | str,
    session_settings: _SessionSettingsRevision | None,
    *,
    status_compatible: bool = False,
) -> str | None:
    """Return a reviewed scope only when current-session revision evidence matches."""
    try:
        feature_id = ModelFeature(feature)
    except ValueError:
        return None
    policy = EXPERIMENTAL_CONTROL_POLICIES.get(support.profile)
    if policy is None or feature_id not in policy.features:
        return None
    if (
        model_feature_capability(support, feature_id).physical_presence
        is not PhysicalPresence.PRESENT
    ):
        return None
    if policy.requires_status_contract:
        if not status_compatible:
            return None
        return policy.scope
    if session_settings is None:
        return None
    if (
        policy.hardware is not None
        and (
            session_settings.hardware_version,
            session_settings.raw_hardware_version,
        )
        != policy.hardware
    ):
        return None
    if (
        policy.firmware is not None
        and (
            session_settings.firmware_version,
            session_settings.raw_firmware_version,
        )
        != policy.firmware
    ):
        return None
    return policy.scope
