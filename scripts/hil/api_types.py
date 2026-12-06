"""Typed Home Assistant HIL API boundary values."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import NotRequired, TypedDict


class HAAPIError(Exception):
    """Safe message about a Home Assistant API operation."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = (
            code
            if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,40}", code)
            else None
        )


@dataclass(frozen=True, slots=True)
class ReadOnlyRefreshButton:
    """Refresh target carrying the registry facts established by discovery."""

    entity_id: str
    unique_id: str
    platform: str
    device_id: str
    config_entry_id: str


class SettingsOptions(TypedDict):
    """Validated timing configuration returned by the integration."""

    keepalive_enabled: bool
    keepalive_interval_seconds: float
    stale_timeout_seconds: float


class CapabilityFlags(TypedDict):
    """Validated device capability flags from the selected config entry."""

    read_telemetry: bool
    write_output_controls: bool
    write_settings_controls: bool
    write_settings_keepalive: bool
    car_charger_enabled: bool


class FeatureCapability(TypedDict):
    """Validated feature authorization facts."""

    physical_presence: str
    production_authorized: bool
    candidate_hil_eligible: bool
    runtime_ready: bool


class HILCapabilities(TypedDict):
    """Normalized capability response after API boundary validation."""

    schema_version: int
    model: str
    profile: str
    classification: str
    verified: bool
    identity_conflicted: bool
    connected: bool
    status_fresh: bool
    settings_fresh: bool
    pending_transaction: bool
    hardware_revision: str | None
    firmware_revision: str | None
    raw_hardware_revision: int | None
    raw_firmware_revision: int | None
    session_generation: int | None
    observed_route: str
    status_notification_count: int | None
    output_states: dict[str, bool | None] | None
    settings_options: SettingsOptions | None
    capabilities: CapabilityFlags
    features: NotRequired[dict[str, FeatureCapability]]
    available: NotRequired[bool]
