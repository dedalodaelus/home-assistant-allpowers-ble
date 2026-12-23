"""Tests for profile-driven semantic write validation."""

from typing import TypedDict, Unpack

from custom_components.allpowers_ble.protocol import (
    SettingsData,
    StatusData,
    WorkMode,
    updated_settings,
)
from custom_components.allpowers_ble.protocol.semantics import (
    has_output_write_contract,
    has_settings_write_contract,
    settings_write_validation_errors,
    preserved_output_flags,
    status_satisfies_output_contract,
    status_write_validation_errors,
)
from tests.helpers import settings


class _StatusOverrides(TypedDict, total=False):
    dc_enabled: bool
    ac_enabled: bool
    light_enabled: bool
    battery_percent: int
    input_power_w: int
    output_power_w: int
    remaining_minutes: int
    raw_flags: int


class _StatusValues(TypedDict):
    dc_enabled: bool
    ac_enabled: bool
    light_enabled: bool
    battery_percent: int
    input_power_w: int
    output_power_w: int
    remaining_minutes: int
    raw_flags: int


class _SettingsOverrides(TypedDict, total=False):
    eco_enabled: bool
    work_mode: WorkMode | None
    car_charger_enabled: bool
    eco_timeout_hours: int
    hardware_version: str
    firmware_version: str
    raw_flags: int
    raw_hardware_version: int
    raw_firmware_version: int


class _SettingsValues(TypedDict):
    eco_enabled: bool
    work_mode: WorkMode | None
    car_charger_enabled: bool
    eco_timeout_hours: int
    hardware_version: str
    firmware_version: str
    raw_flags: int
    raw_hardware_version: int
    raw_firmware_version: int


def _status(**changes: Unpack[_StatusOverrides]) -> StatusData:
    values: _StatusValues = {
        "dc_enabled": False,
        "ac_enabled": False,
        "light_enabled": False,
        "battery_percent": 50,
        "input_power_w": 100,
        "output_power_w": 50,
        "remaining_minutes": 120,
        "raw_flags": 0x00,
    }
    values.update(changes)
    return StatusData(**values)


def _settings(**changes: Unpack[_SettingsOverrides]) -> SettingsData:
    values: _SettingsValues = {
        "eco_enabled": False,
        "work_mode": WorkMode.MUTE,
        "car_charger_enabled": False,
        "eco_timeout_hours": 2,
        "hardware_version": "0.3",
        "firmware_version": "1.1",
        "raw_flags": 0x00,
        "raw_hardware_version": 0x03,
        "raw_firmware_version": 0x11,
    }
    values.update(changes)
    return SettingsData(**values)


def test_verified_profile_rejects_unknown_status_bits() -> None:
    errors = status_write_validation_errors("r600-hw-0.3", _status(raw_flags=0x14))

    assert errors
    assert "unknown flag bits" in errors[0]


def test_verified_profile_rejects_reserved_settings_mode() -> None:
    errors = settings_write_validation_errors("r600-hw-0.3", _settings(work_mode=None))

    assert errors
    assert "reserved work mode" in errors[0]


def test_verified_profile_rejects_unsupported_eco_timeout() -> None:
    errors = settings_write_validation_errors(
        "r600-hw-0.3",
        _settings(eco_timeout_hours=9),
    )

    assert errors
    assert "unsupported ECO timeout" in errors[0]


def test_empty_errors_for_unverified_profile_are_not_authorization() -> None:
    assert not has_output_write_contract("r600-unverified-revision")
    assert not has_settings_write_contract("r600-unverified-revision")
    status_errors = status_write_validation_errors(
        "r600-unverified-revision",
        _status(raw_flags=0xFF),
    )
    settings_errors = settings_write_validation_errors(
        "r600-unverified-revision",
        _settings(work_mode=None, eco_timeout_hours=9),
    )

    assert status_errors == ()
    assert settings_errors == ()


def test_verified_profile_has_output_and_settings_contracts() -> None:
    assert has_output_write_contract("r600-hw-0.3")
    assert has_settings_write_contract("r600-hw-0.3")


def test_r1500_has_only_output_contract_and_rejects_unknown_status_bits() -> None:
    profile = "ap-r1500-lite-hw-0.1-evidence"
    assert has_output_write_contract(profile)
    assert not has_settings_write_contract(profile)
    assert status_write_validation_errors(profile, _status(raw_flags=0x18))


def test_s700_output_contract_requires_baseline_and_rejects_unknown_bits() -> None:
    profile = "ap-s700-v2.0-evidence"
    assert has_output_write_contract(profile)
    assert not has_settings_write_contract(profile)
    assert status_write_validation_errors(profile, _status(raw_flags=0x01))
    assert status_write_validation_errors(profile, _status(raw_flags=0x29))
    assert not status_write_validation_errors(profile, _status(raw_flags=0x0D))


def test_s700_preserves_baseline_and_frequency_from_status() -> None:
    profile = "ap-s700-v2.0-evidence"
    assert preserved_output_flags(profile, _status(raw_flags=0x09)) == 0x10
    assert preserved_output_flags(profile, _status(raw_flags=0x0D)) == 0x18
    assert preserved_output_flags("r600-hw-0.3", _status(raw_flags=0x0D)) == 0
    assert status_satisfies_output_contract(profile, _status(raw_flags=0x0D))
    assert not status_satisfies_output_contract(profile, None)
    assert not status_satisfies_output_contract(profile, _status(raw_flags=0xE9))


def test_updated_settings_preserves_reserved_work_mode() -> None:
    current = settings(raw_flags=0xA6, work_mode=None)
    updated = updated_settings(current, eco_enabled=True)
    assert updated.work_mode is None
    assert updated.raw_flags & 0x06 == 0x06
