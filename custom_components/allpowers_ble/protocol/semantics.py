"""Profile-driven semantic validation for write authorization."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType

from .codec import STATUS_AC_MASK, STATUS_DC_MASK, STATUS_LIGHT_MASK, VALID_ECO_TIMEOUTS
from .models import SettingsData, StatusData

_R600_HW_03_PROFILE = "r600-hw-0.3"
_R1500_PROFILE = "ap-r1500-lite-hw-0.1-evidence"
_KNOWN_R600_STATUS_MASK = STATUS_DC_MASK | STATUS_AC_MASK | STATUS_LIGHT_MASK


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


_OUTPUT_WRITE_CONTRACTS: Mapping[str, Callable[[StatusData], tuple[str, ...]]] = (
    MappingProxyType(
        {_R600_HW_03_PROFILE: _r600_output_errors, _R1500_PROFILE: _r600_output_errors}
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


def settings_write_validation_errors(
    profile: str,
    settings: SettingsData,
) -> tuple[str, ...]:
    """Return value errors; empty for an unregistered profile is not authorization.

    Production callers must require a settings contract before using this result.
    """
    validator = _SETTINGS_WRITE_CONTRACTS.get(profile)
    return validator(settings) if validator is not None else ()
