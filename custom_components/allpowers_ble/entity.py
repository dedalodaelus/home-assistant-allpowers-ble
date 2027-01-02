"""Shared entity base classes for ALLPOWERS BLE."""

from __future__ import annotations

import asyncio
from typing import NoReturn, TypedDict

from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS

from homeassistant.const import CONF_ADDRESS
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import AllpowersClientError, NotConnectedError
from .device_client.models import CommandUnconfirmedError
from .const import CONF_ENTITY_ID_PREFIX, CONF_REGISTRY_ID, DOMAIN, MANUFACTURER
from .coordinator import AllpowersConfigEntry, AllpowersCoordinator
from .device_client.model_support import (
    ModelFeature,
    ModelSupport,
    PhysicalPresence,
    model_feature_capability,
    experimental_control_scope,
    resolve_session_model_support,
)
from .protocol import StateUnavailableError, status_satisfies_output_contract
from .protocol.codec import observed_version


def _translated_command_error(key: str) -> HomeAssistantError:
    """Build a translatable Home Assistant command error."""
    try:
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
        )
    except TypeError:
        # Compatibility fallback for runtimes where translation kwargs are unsupported.
        return HomeAssistantError(key)


def _state_error_key(error: StateUnavailableError) -> str:
    """Map typed state-guard failures to stable user-facing translation keys."""
    return {
        "revoked": "command_runtime_revoked",
        "confirmation_pending": "command_unconfirmed",
        "confirmation_timed_out": "command_unconfirmed",
        "ambiguous_state": "command_unconfirmed",
        "semantic_validation": "command_unsupported",
        "unsupported_capability": "command_unsupported",
        "disconnected": "command_disconnected",
        "stale_telemetry": "command_stale_state",
    }.get(error.reason or "", "command_stale_state")


def raise_command_error(error: Exception) -> NoReturn:
    """Normalize command failures into translatable Home Assistant exceptions."""
    if isinstance(error, asyncio.CancelledError):
        raise error

    key = "command_transport"
    if isinstance(error, CommandUnconfirmedError):
        key = {
            "timeout": "confirmation_timeout",
            "contradictory": "confirmation_contradicted",
            "disconnected": "confirmation_disconnected",
            "send_failed": "confirmation_send_failed",
        }[error.reason]
    elif isinstance(error, NotConnectedError):
        key = "command_disconnected"
    elif isinstance(error, TimeoutError):
        key = "command_timeout"
    elif isinstance(error, StateUnavailableError):
        key = _state_error_key(error)
    elif isinstance(error, AllpowersClientError) or isinstance(
        error, BLEAK_RETRY_EXCEPTIONS
    ):
        key = "command_transport"
    elif isinstance(error, (KeyError, ValueError)):
        key = "command_unsupported"

    raise _translated_command_error(key) from error


def runtime_model_support(coordinator: AllpowersCoordinator) -> ModelSupport:
    """Return model support using the same session and conflict evidence as client."""
    data = coordinator.data
    settings_fresh = coordinator.settings_are_fresh
    return resolve_session_model_support(
        data.model_identity,
        session_revision=(
            (data.session_hardware_version, data.session_raw_hardware_version)
            if data.session_hardware_version is not None
            or data.session_raw_hardware_version is not None
            else None
        ),
        settings=data.settings,
        settings_fresh=settings_fresh,
        identity_conflicted=data.identity_conflicted,
    )


def feature_is_production_authorized(
    coordinator: AllpowersCoordinator, key: str
) -> bool:
    """Return the fail-closed production permission for one entity key."""
    support = runtime_model_support(coordinator)
    if key == "settings_keepalive":
        return support.capabilities.write_settings_keepalive
    feature = model_feature_for_entity_key(key)
    if feature is None:
        return False
    capability = model_feature_capability(support, feature)
    return capability.production_authorized and (
        capability.physical_presence is not PhysicalPresence.ABSENT
    )


def model_feature_for_entity_key(key: str) -> ModelFeature | None:
    """Resolve an entity key to its protocol feature, including legacy light."""
    try:
        return ModelFeature.LIGHT_OUTPUT if key == "light" else ModelFeature(key)
    except ValueError:
        return None


def output_control_is_authorized(coordinator: AllpowersCoordinator, key: str) -> bool:
    """Return production authority or matching live per-control consent."""
    if feature_is_production_authorized(coordinator, key):
        return True
    try:
        feature = ModelFeature(key)
    except ValueError:
        return False
    data = coordinator.data
    settings = data.settings if coordinator.settings_are_fresh else None
    support = runtime_model_support(coordinator)
    scope = experimental_control_scope(
        support,
        feature,
        settings,
        status_compatible=status_supports_experimental_control(
            coordinator, support.profile
        ),
    )
    consent = (
        coordinator.client.options.experimental_ac_output_scope
        if feature is ModelFeature.AC_OUTPUT
        else coordinator.client.options.experimental_dc_output_scope
    )
    return scope is not None and scope == consent


def status_supports_experimental_control(
    coordinator: AllpowersCoordinator, profile: str
) -> bool:
    """Return whether fresh status satisfies this profile's output contract."""
    return coordinator.status_is_fresh and status_satisfies_output_contract(
        profile, coordinator.data.status
    )


class _ObservedVersions(TypedDict, total=False):
    """Device-registry versions included only when observed and usable."""

    hw_version: str
    sw_version: str


class AllpowersEntity(CoordinatorEntity[AllpowersCoordinator]):
    """Base entity tied to one ALLPOWERS power station."""

    _attr_has_entity_name = True

    def __init__(self, entry: AllpowersConfigEntry, key: str) -> None:
        super().__init__(entry.runtime_data.coordinator)
        self._entry = entry
        self._address = str(entry.data[CONF_ADDRESS]).upper()
        self._registry_id = str(entry.data.get(CONF_REGISTRY_ID, self._address))
        self._attr_unique_id = f"{self._registry_id}_{key}"
        self._key = key

    @property
    def suggested_object_id(self) -> str | None:
        """Namespace replacement defaults so old automation targets stay retired."""
        if prefix := self._entry.data.get(CONF_ENTITY_ID_PREFIX):
            return f"{prefix}_{self._key}"
        return super().suggested_object_id

    @property
    def device_info(self) -> DeviceInfo:
        """Return device-registry metadata from the latest protocol snapshot."""
        data = self.coordinator.data
        support = runtime_model_support(self.coordinator)
        settings = data.settings if self.coordinator.settings_are_fresh else None
        # Omit unusable versions instead of passing None so the registry keeps
        # the last valid value. HA 2026.10.4 exposes DeviceInfo as a TypedDict,
        # so pass versions to its constructor instead of mutating the object.
        versions: _ObservedVersions = {}
        if settings is not None:
            hardware = observed_version(
                settings.hardware_version, settings.raw_hardware_version
            )
            firmware = observed_version(
                settings.firmware_version, settings.raw_firmware_version
            )
            if hardware is not None:
                versions["hw_version"] = hardware
            if firmware is not None:
                versions["sw_version"] = firmware
        return DeviceInfo(
            identifiers={(DOMAIN, self._registry_id)},
            connections={(CONNECTION_BLUETOOTH, self._address)},
            manufacturer=MANUFACTURER,
            model=support.model,
            name=self._entry.title,
            **versions,
        )


class AllpowersStatusEntity(AllpowersEntity):
    """Entity backed by fresh status telemetry."""

    @property
    def available(self) -> bool:
        """Return availability based on telemetry freshness, not only connection."""
        return self.coordinator.status_is_fresh


class AllpowersSettingsEntity(AllpowersEntity):
    """Entity backed by fresh settings telemetry."""

    @property
    def available(self) -> bool:
        """Return availability based on settings freshness."""
        return self.coordinator.settings_are_fresh


class AllpowersOutputControlEntity(AllpowersEntity):
    """Output control requiring both connection and fresh status."""

    @property
    def available(self) -> bool:
        """Return whether a safe combined output command can be built."""
        return (
            output_control_is_authorized(self.coordinator, self._key)
            and self.coordinator.controls_available
        )

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        """Expose advisory write readiness while preserving telemetry availability."""
        feature = model_feature_for_entity_key(self._key)
        control = feature.value if feature is not None else self._key
        readiness = self.coordinator.client.command_readiness(control)
        return {"command_readiness": readiness.reason or "ready"}

    _unrecorded_attributes = frozenset({"command_readiness"})


class AllpowersSettingsControlEntity(AllpowersEntity):
    """Settings control requiring both connection and a fresh settings snapshot."""

    @property
    def available(self) -> bool:
        """Return whether a safe settings command can be built."""
        return (
            feature_is_production_authorized(self.coordinator, self._key)
            and self.coordinator.settings_controls_available
        )

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        """Expose advisory write readiness while preserving telemetry availability."""
        readiness = self.coordinator.client.command_readiness(self._key)
        return {"command_readiness": readiness.reason or "ready"}

    _unrecorded_attributes = frozenset({"command_readiness"})
