"""Config and options flows for ALLPOWERS BLE."""

from __future__ import annotations

import logging
from typing import Any, cast, override

from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
import voluptuous as vol

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback

from .client import (
    DeviceNotFoundError,
    ProbeConnectionTimeoutError,
    ProbeGattValidationError,
    ProbeNotificationSetupError,
    ProbeStatusTimeoutError,
    ProbeTransportOwnershipError,
    UnsupportedDeviceError,
    async_probe_device,
)
from .const import (
    CONFIG_ENTRY_MINOR_VERSION,
    CONFIG_ENTRY_VERSION,
    CONF_DEVICE_IDENTITY,
    CONF_DEVICE_NAME,
    DOMAIN,
    INITIAL_CONNECT_TIMEOUT,
)
from .hil.probe import (
    clear_flow,
    consume_probe,
    finish_probe,
    register_flow_candidates,
)
from .device_client.model_support import has_specific_model_identity, identify_model
from .device_client.options import ConnectionOptions
from ._config_flow.options import (
    AllpowersOptionsFlow,
    SECTION_ADVANCED_TIMING as SECTION_ADVANCED_TIMING,
    SECTION_CONNECTION_HEALTH as SECTION_CONNECTION_HEALTH,
    SECTION_EXPERIMENTAL_CONTROLS as SECTION_EXPERIMENTAL_CONTROLS,
)
from ._config_flow.discovery import _display_name, _entry_title, _matches_device
from ._config_flow.reconfigure import ReconfigureFlow


_LOGGER = logging.getLogger(__name__)


class AllpowersConfigFlow(ReconfigureFlow, domain=DOMAIN):
    """Handle discovery and setup of one ALLPOWERS BLE device."""

    VERSION = CONFIG_ENTRY_VERSION
    MINOR_VERSION = CONFIG_ENTRY_MINOR_VERSION

    def __init__(self) -> None:
        self._discovery_info: BluetoothServiceInfoBleak | None = None
        self._discovered_devices: dict[str, BluetoothServiceInfoBleak] = {}
        self._probe_error: str | None = None

    @callback
    def async_remove(self) -> None:
        """Scrub candidate and unsubmitted capture state when HA removes flow."""
        clear_flow(self.hass, getattr(self, "flow_id", None))

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: ConfigEntry[Any],
    ) -> AllpowersOptionsFlow:
        """Return the options flow handler."""
        del config_entry
        return AllpowersOptionsFlow()

    @override
    async def async_step_bluetooth(
        self,
        discovery_info: BluetoothServiceInfoBleak,
    ) -> ConfigFlowResult:
        """Handle manifest-driven Bluetooth discovery."""
        if not discovery_info.connectable:
            return self.async_abort(reason="not_connectable")

        support = identify_model(discovery_info.name)
        if not support.supported:
            return self.async_abort(reason="not_supported")

        address = discovery_info.address.upper()
        await self.async_set_unique_id(address)
        self._abort_if_unique_id_configured(reload_on_update=False)
        self._discovery_info = discovery_info
        self.context["title_placeholders"] = {
            "name": _display_name(discovery_info),
        }
        return await self.async_step_confirm()

    async def async_step_confirm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Confirm and actively validate a discovered device."""
        assert self._discovery_info is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            result = await self._async_probe_and_create(self._discovery_info)
            if result is not None:
                return result
            errors["base"] = self._probe_error or "unknown"

        self._set_confirm_only()
        register_flow_candidates(
            self.hass,
            getattr(self, "flow_id", None),
            "confirm",
            [self._discovery_info.address],
        )
        return cast(Any, self.async_show_form)(
            step_id="confirm",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"name": _display_name(self._discovery_info)},
        )

    @override
    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Allow manual setup by selecting a currently discovered device."""
        errors: dict[str, str] = {}
        if user_input is not None:
            discovery_info = self._discovered_devices[user_input[CONF_ADDRESS]]
            address = discovery_info.address.upper()
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured(reload_on_update=False)
            result = await self._async_probe_and_create(discovery_info)
            if result is not None:
                return result
            errors["base"] = self._probe_error or "unknown"

        await bluetooth.async_request_active_scan(self.hass)
        self._discover_candidates()
        if not self._discovered_devices:
            return self.async_abort(reason="no_devices_found")

        register_flow_candidates(
            self.hass,
            getattr(self, "flow_id", None),
            "user",
            list(self._discovered_devices),
        )
        return cast(Any, self.async_show_form)(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): vol.In(
                        {
                            address: _display_name(info)
                            for address, info in self._discovered_devices.items()
                        }
                    )
                }
            ),
            errors=errors,
        )

    @callback
    def _discover_candidates(self) -> None:
        current_ids = {
            str(unique_id).upper()
            for unique_id in self._async_current_ids(include_ignore=False)
        }
        for discovery_info in bluetooth.async_discovered_service_info(
            self.hass, connectable=True
        ):
            address = discovery_info.address.upper()
            if address in current_ids or address in self._discovered_devices:
                continue
            if not _matches_device(discovery_info):
                continue
            if not identify_model(discovery_info.name).supported:
                continue
            self._discovered_devices[address] = discovery_info

    async def _async_probe_and_create(
        self,
        discovery_info: BluetoothServiceInfoBleak,
    ) -> ConfigFlowResult | None:
        address = discovery_info.address.upper()
        name = discovery_info.name or "ALLPOWERS"
        abort_reason = await self._async_probe_candidate(
            address=address,
            advertised_name=name,
        )
        if abort_reason is not None:
            return self.async_abort(reason=abort_reason)
        if self._probe_error is not None:
            return None

        await self.async_set_unique_id(address, raise_on_progress=False)
        self._abort_if_unique_id_configured(reload_on_update=False)
        title = _entry_title(discovery_info)
        return self.async_create_entry(
            title=title,
            data={
                CONF_ADDRESS: address,
                CONF_DEVICE_NAME: name,
                CONF_DEVICE_IDENTITY: (
                    name.strip() if has_specific_model_identity(name) else ""
                ),
            },
            options=ConnectionOptions().as_dict(),
        )

    async def _async_probe_candidate(
        self,
        *,
        address: str,
        advertised_name: str,
        known_passive: bool = False,
    ) -> str | None:
        """Probe the selected candidate and seal any exact, authorized arm."""
        self._probe_error = None
        tracer = consume_probe(self.hass, getattr(self, "flow_id", None), address)
        outcome = "cancelled"
        reason: str | None = None
        try:
            try:
                await async_probe_device(
                    self.hass,
                    address=address,
                    advertised_name=advertised_name,
                    known_passive=known_passive,
                    timeout=INITIAL_CONNECT_TIMEOUT,
                    observer=tracer,
                )
            except UnsupportedDeviceError:
                outcome = "failure"
                reason = "not_supported"
                return "not_supported"
            except DeviceNotFoundError as ex:
                _LOGGER.debug("No connectable path during setup: %s", ex)
                self._probe_error = "cannot_connect"
            except ProbeConnectionTimeoutError as ex:
                _LOGGER.debug("Probe connection timeout: %s", ex, exc_info=True)
                self._probe_error = "connect_timeout"
            except ProbeGattValidationError as ex:
                _LOGGER.debug("Probe GATT validation failed: %s", ex, exc_info=True)
                self._probe_error = "gatt_unavailable"
            except ProbeNotificationSetupError as ex:
                _LOGGER.debug("Probe notification setup failed: %s", ex, exc_info=True)
                self._probe_error = "notify_failed"
            except (ProbeStatusTimeoutError, ProbeTransportOwnershipError) as ex:
                self._probe_error = ex.failure_reason
            except BLEAK_RETRY_EXCEPTIONS as ex:
                _LOGGER.debug("Bluetooth probe failed: %s", ex, exc_info=True)
                self._probe_error = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error while probing ALLPOWERS BLE")
                self._probe_error = "unknown"
            outcome = "failure" if self._probe_error is not None else "success"
            reason = self._probe_error
            return None
        finally:
            finish_probe(tracer, outcome, reason=reason)
