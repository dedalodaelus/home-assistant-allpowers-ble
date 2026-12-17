"""HA-independent value types and errors for the ALLPOWERS device client."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from .model_support import ModelFeature, ModelSupport, PhysicalPresence
from ..protocol import SettingsData, StatusData


@dataclass(frozen=True, slots=True)
class ConnectionStatistics:
    """Connection and parser counters exposed through diagnostics."""

    connection_attempts: int = 0
    successful_connections: int = 0
    disconnects: int = 0
    reconnects: int = 0
    notifications: int = 0
    valid_packets: int = 0
    parser_discards: int = 0
    protocol_errors: int = 0
    write_errors: int = 0
    watchdog_resets: int = 0
    telemetry_watchdog_resets: int = 0
    transport_watchdog_resets: int = 0


@dataclass(frozen=True, slots=True)
class ConnectionFailureOutcome:
    """A completed runtime connection failure, with identity local to its client."""

    generation: int
    reason: Literal["no_route", "other"]


@dataclass(frozen=True, slots=True)
class AllpowersSnapshot:
    """Immutable state snapshot returned by the standalone device client."""

    connected: bool
    status: StatusData | None
    settings: SettingsData | None
    status_monotonic: float | None
    settings_monotonic: float | None
    last_packet_monotonic: float | None
    rssi: int | None
    advertised_name: str
    model_identity: str
    last_connected_at: datetime | None
    last_disconnected_at: datetime | None
    last_packet_at: datetime | None
    last_error: str | None
    statistics: ConnectionStatistics
    session_hardware_version: str | None = None
    session_raw_hardware_version: int | None = None
    identity_conflicted: bool = False
    connection_failure: ConnectionFailureOutcome | None = None


Route = Literal["local_adapter", "active_proxy", "unverified"]
BackendKind = Literal["bluez", "esphome", "unknown"]
RouteEvidence = Literal[
    "bluez_device_path",
    "esphome_scanner_binding",
    "no_ha_wrapper",
    "not_connected",
    "missing_tracking",
    "local_backend_mismatch",
    "bluez_path_mismatch",
    "esphome_backend_mismatch",
    "esphome_scanner_mismatch",
    "unsupported_backend",
    "inspection_failed",
]


@dataclass(frozen=True, slots=True)
class ConnectedRoute:
    """Immutable attribution reported by the selected transport adapter."""

    observed_route: Route = "unverified"
    backend_kind: BackendKind = "unknown"
    evidence: RouteEvidence = "missing_tracking"
    adapter_id: str | None = None
    proxy_id: str | None = None


@dataclass(frozen=True, slots=True)
class CandidatePolicy:
    """Exact reviewed HIL candidate contract, independent of HA authorization."""

    model: str
    hardware: str
    firmware: str | None
    profile: str
    feature: ModelFeature
    gatt_contract: tuple[str, str, str]
    physical_presence: PhysicalPresence
    semantic_validator: Callable[[str, Any], bool]


class AllpowersClientError(RuntimeError):
    """Base device-client exception."""


class DeviceNotFoundError(AllpowersClientError):
    """Raised when the device provider has no connectable route."""


class UnsupportedDeviceError(AllpowersClientError):
    """Raised when the device does not expose the expected GATT API."""


class ProbeConnectionTimeoutError(AllpowersClientError, TimeoutError):
    """Raised when probe connection setup exceeds its configured deadline."""


class ProbeStatusTimeoutError(AllpowersClientError, TimeoutError):
    """Raised when probe status telemetry is not received before its deadline."""

    failure_reason = "timeout"


class ProbeGattValidationError(AllpowersClientError):
    """Raised when probe GATT validation fails for a connectable device."""


class ProbeNotificationSetupError(AllpowersClientError):
    """Raised when probe notification subscription cannot be established."""


class ProbeTransportOwnershipError(AllpowersClientError):
    """Raised when a temporary probe transport could not be released safely."""

    failure_reason = "transport_cleanup_failed"


class ProbeTransportBusyError(ProbeTransportOwnershipError):
    """Raised when another same-address operation currently owns acquisition."""

    failure_reason = "cannot_connect"


class NotConnectedError(AllpowersClientError):
    """Raised when a command is attempted without an active GATT connection."""


class RuntimeTaskFailureError(AllpowersClientError):
    """Raised when bounded runtime recovery stops before initial readiness."""


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Result of a non-persistent device probe."""

    status: StatusData
    settings: SettingsData | None
    model_support: ModelSupport
