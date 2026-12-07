"""HA-independent value types and errors for the ALLPOWERS device client."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from .model_support import ModelFeature, ModelSupport, PhysicalPresence
from .protocol import SettingsData, StatusData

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


class ProbeGattValidationError(AllpowersClientError):
    """Raised when probe GATT validation fails for a connectable device."""


class ProbeNotificationSetupError(AllpowersClientError):
    """Raised when probe notification subscription cannot be established."""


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
