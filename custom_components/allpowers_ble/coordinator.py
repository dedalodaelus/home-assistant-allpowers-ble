"""Push coordinator for ALLPOWERS BLE state."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from time import monotonic
from typing import TYPE_CHECKING, Any, override

from homeassistant.const import CONF_ADDRESS
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import CONF_REGISTRY_ID, DOMAIN
from .client import AllpowersBLEClient
from .device_client.models import AllpowersSnapshot
from .device_client.options import ConnectionOptions

if TYPE_CHECKING:
    from .repairs import AllpowersRepairsManager

_LOGGER = logging.getLogger(__name__)


type AllpowersConfigEntry = ConfigEntry[AllpowersRuntimeData]


@dataclass(slots=True)
class AllpowersRuntimeData:
    """Runtime objects owned by one config entry."""

    client: AllpowersBLEClient
    coordinator: AllpowersCoordinator
    config_data: dict[str, Any]
    config_title: str
    reload_pending: bool = False


class AllpowersCoordinator(DataUpdateCoordinator[AllpowersSnapshot]):
    """Bridge client push callbacks into CoordinatorEntity updates."""

    config_entry: AllpowersConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: AllpowersConfigEntry,
        client: AllpowersBLEClient,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=None,
            always_update=False,
        )
        self.client = client
        self._registry_id = str(
            entry.data.get(CONF_REGISTRY_ID, entry.data.get(CONF_ADDRESS, ""))
        )
        self._repairs_manager: AllpowersRepairsManager | None = None
        self._functional_recovery_count = client.functional_recovery_count
        self.client.set_update_callback(self._handle_client_update)
        self.async_set_updated_data(client.snapshot())

    async def async_start(self) -> None:
        """Start the active BLE client."""
        await self.client.async_start()

    async def async_wait_ready(self, timeout: float) -> None:
        """Wait for initial valid telemetry."""
        await self.client.async_wait_ready(timeout)

    async def async_shutdown(self) -> None:
        """Stop the active client and release callbacks."""
        await super().async_shutdown()
        if self._repairs_manager is not None:
            try:
                self._repairs_manager.clear()
            except Exception:
                _LOGGER.exception(
                    "Failed to clear ALLPOWERS BLE Repairs during shutdown"
                )
        self.client.set_update_callback(None)
        await self.client.async_stop()

    def set_repairs_manager(self, manager: AllpowersRepairsManager) -> None:
        """Attach entry-scoped Repairs manager."""
        self._repairs_manager = manager

    async def async_apply_options(self, options: ConnectionOptions) -> None:
        """Apply config-entry options live."""
        await self.client.async_apply_options(options)
        self.async_set_updated_data(self.client.snapshot())

    @override
    async def _async_update_data(self) -> AllpowersSnapshot:
        """Return cached push data; network I/O is handled by the client."""
        return self.client.snapshot()

    @callback
    def _handle_client_update(self) -> None:
        snapshot = self.client.snapshot()
        repairs_manager = self._repairs_manager
        if repairs_manager is not None:
            if self.client.runtime_failure_reason is not None:
                try:
                    repairs_manager.runtime_task_failed()
                except Exception:
                    _LOGGER.exception(
                        "Unable to create the terminal ALLPOWERS BLE Repair; "
                        "the Home Assistant issue registry may be unavailable"
                    )
            elif (
                self.client.functional_recovery_count > self._functional_recovery_count
            ):
                try:
                    repairs_manager.runtime_task_recovered()
                except Exception:
                    _LOGGER.exception(
                        "Unable to dismiss the recovered ALLPOWERS BLE Repair"
                    )
                else:
                    self._functional_recovery_count = (
                        self.client.functional_recovery_count
                    )
        self.async_set_updated_data(snapshot)
        if repairs_manager is not None:
            try:
                repairs_manager.evaluate(
                    snapshot,
                    status_is_fresh=self.status_is_fresh,
                )
            except Exception:
                _LOGGER.exception("Failed to evaluate ALLPOWERS BLE Repairs")
        try:
            self._async_refresh_device_registry_metadata()
        except Exception:
            _LOGGER.exception(
                "Failed to refresh ALLPOWERS BLE device registry metadata"
            )

    @callback
    def _async_refresh_device_registry_metadata(self) -> None:
        """Refresh persisted version metadata when valid settings arrive or change."""
        settings = self.data.settings
        if settings is None:
            return

        address = self._registry_id
        if not address:
            return

        get_registry = getattr(dr, "async_get", None)
        if get_registry is None:
            return

        registry = get_registry(self.hass)
        device = registry.async_get_device_by_identifier(
            (DOMAIN, address),
            self.config_entry.entry_id,
        )
        if device is None:
            return

        updates: dict[str, str] = {}
        hardware_version = _validated_registry_version(
            settings.hardware_version,
            settings.raw_hardware_version,
        )
        firmware_version = _validated_registry_version(
            settings.firmware_version,
            settings.raw_firmware_version,
        )
        if hardware_version is not None and hardware_version != device.hw_version:
            updates["hw_version"] = hardware_version
        if firmware_version is not None and firmware_version != device.sw_version:
            updates["sw_version"] = firmware_version

        if updates:
            registry.async_update_device(device.id, **updates)

    @property
    def connected(self) -> bool:
        """Return whether the GATT connection is active."""
        return self.data.connected

    @property
    def status_is_fresh(self) -> bool:
        """Return whether status telemetry can safely drive entities."""
        return self.connected and _is_fresh(
            self.data.status_monotonic,
            self.client.options.stale_timeout,
        )

    @property
    def settings_are_fresh(self) -> bool:
        """Return whether settings can safely be modified."""
        return self.connected and _is_fresh(
            self.data.settings_monotonic,
            self.client.options.settings_stale_timeout,
        )

    @property
    def controls_available(self) -> bool:
        """Return whether output writes are currently safe."""
        return self.status_is_fresh

    @property
    def settings_controls_available(self) -> bool:
        """Return whether settings writes are currently safe."""
        return self.settings_are_fresh


def _is_fresh(timestamp: float | None, timeout: float) -> bool:
    return timestamp is not None and monotonic() - timestamp <= timeout


def _validated_registry_version(value: str | None, raw: int | None) -> str | None:
    """Return a stable registry version only for semantically valid bytes."""
    if not value:
        return None
    if not isinstance(raw, int) or raw == 0:
        return None

    high = raw >> 4
    low = raw & 0x0F
    if high > 9 or low > 9:
        return None

    normalized = value.strip()
    return normalized or None
