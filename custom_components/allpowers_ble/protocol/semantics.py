"""Profile-driven semantic validation for write authorization."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType

from .codec import STATUS_AC_MASK, STATUS_DC_MASK, STATUS_LIGHT_MASK, VALID_ECO_TIMEOUTS
from .models import SettingsData, StatusData

_R600_HW_03_PROFILE = "r600-hw-0.3"
_R1500_PROFILE = "ap-r1500-lite-hw-0.1-evidence"
_S700_V2_PROFILE = "ap-s700-v2.0-evidence"
_KNOWN_R600_STATUS_MASK = STATUS_DC_MASK | STATUS_AC_MASK | STATUS_LIGHT_MASK
_S700_STATUS_BASELINE_MASK = 0x08
_S700_STATUS_FREQUENCY_MASK = 0x04
_S700_KNOWN_STATUS_MASK = 0x1F
_S700_OUTPUT_BASELINE_MASK = 0x10
_S700_OUTPUT_FREQUENCY_MASK = 0x08


def _r600_output_errors(status: StatusData) -> tuple[str, ...]:
    errors: list[str] = []
    unknown_status_bits = status.raw_flags & ~_KNOWN_R600_STATUS_MASK
    if unknown_status_bits:
        errors.append(
            "status contains unknown flag bits "
            f"0x{unknown_status_bits:02X}; cannot safely preserve unrelated output flags"
        )
    return tuple(errors)


def _r600_settings_errors(settings: SettingsData) -> tuple[str, ...]:
    errors: list[str] = []
    if settings.work_mode is None:
        errors.append(
            "settings report a reserved work mode value; cannot safely reuse this snapshot"
        )
    if settings.eco_timeout_hours not in VALID_ECO_TIMEOUTS:
        errors.append(
            "settings report unsupported ECO timeout "
            f"{settings.eco_timeout_hours}; cannot safely reuse this snapshot"
        )
    return tuple(errors)


def _s700_output_errors(status: StatusData) -> tuple[str, ...]:
    errors: list[str] = []
    unknown_status_bits = status.raw_flags & ~_S700_KNOWN_STATUS_MASK
    if unknown_status_bits:
        errors.append(
            "status contains unknown flag bits "
            f"0x{unknown_status_bits:02X}; cannot safely preserve unrelated output flags"
        )
    if not status.raw_flags & _S700_STATUS_BASELINE_MASK:
        errors.append("status is missing the required S700 baseline flag")
    return tuple(errors)


_OUTPUT_WRITE_CONTRACTS: Mapping[str, Callable[[StatusData], tuple[str, ...]]] = (
    MappingProxyType(
        {
            _R600_HW_03_PROFILE: _r600_output_errors,
            _R1500_PROFILE: _r600_output_errors,
            _S700_V2_PROFILE: _s700_output_errors,
        }
    )
)
_SETTINGS_WRITE_CONTRACTS: Mapping[str, Callable[[SettingsData], tuple[str, ...]]] = (
    MappingProxyType({_R600_HW_03_PROFILE: _r600_settings_errors})
)


def has_output_write_contract(profile: str) -> bool:
    """Return whether a runtime profile has an output semantic contract."""
    return profile in _OUTPUT_WRITE_CONTRACTS


def has_settings_write_contract(profile: str) -> bool:
    """Return whether a runtime profile has a settings semantic contract."""
    return profile in _SETTINGS_WRITE_CONTRACTS


def status_write_validation_errors(profile: str, status: StatusData) -> tuple[str, ...]:
    """Return value errors; empty for an unregistered profile is not authorization.

    Production callers must require an output contract before using this result.
    """
    validator = _OUTPUT_WRITE_CONTRACTS.get(profile)
    return validator(status) if validator is not None else ()


def preserved_output_flags(profile: str, status: StatusData) -> int:
    """Return non-output flags required by a profile's output encoder."""
    if profile != _S700_V2_PROFILE:
        return 0
    preserved = _S700_OUTPUT_BASELINE_MASK
    if status.raw_flags & _S700_STATUS_FREQUENCY_MASK:
        preserved |= _S700_OUTPUT_FREQUENCY_MASK
    return preserved


def status_satisfies_output_contract(profile: str, status: StatusData | None) -> bool:
    """Return whether current status satisfies a registered output contract."""
    return (
        status is not None
        and has_output_write_contract(profile)
        and not status_write_validation_errors(profile, status)
    )


def settings_write_validation_errors(
    profile: str,
    settings: SettingsData,
) -> tuple[str, ...]:
    """Return value errors; empty for an unregistered profile is not authorization.

    Production callers must require a settings contract before using this result.
    """
    validator = _SETTINGS_WRITE_CONTRACTS.get(profile)
    return validator(settings) if validator is not None else ()
