"""Config and options flows for ALLPOWERS BLE."""

from __future__ import annotations

import logging
from typing import Any, cast, override

from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
import voluptuous as vol

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig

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
    CONF_DEVICE_CHANGE,
    CONF_PREVIOUS_REGISTRY_ID,
    DOMAIN,
    INITIAL_CONNECT_TIMEOUT,
    SERVICE_UUID,
)
from .hil.probe import (
    clear_flow,
    consume_probe,
    finish_probe,
    register_flow_candidates,
    skip_probe,
)
from .device_client.model_support import has_specific_model_identity, identify_model
from .device_client.options import ConnectionOptions
from ._config_flow.options import (
    AllpowersOptionsFlow,
    SECTION_ADVANCED_TIMING as SECTION_ADVANCED_TIMING,
    SECTION_CONNECTION_HEALTH as SECTION_CONNECTION_HEALTH,
    SECTION_EXPERIMENTAL_CONTROLS as SECTION_EXPERIMENTAL_CONTROLS,
)
from ._config_flow.reconfigure import (
    build_reconfigure_entry_updates,
    schedule_reconfigure_reload,
)
from .repairs import async_unload_block_reason

_LOGGER = logging.getLogger(__name__)


class AllpowersConfigFlow(ConfigFlow, domain=DOMAIN):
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

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle user-initiated config-entry reconfiguration."""
        reconfigure_entry = self._get_reconfigure_entry()
        original_entry_state = (
            dict(reconfigure_entry.data),
            reconfigure_entry.title,
            reconfigure_entry.unique_id,
        )
        original_data, original_title, _original_unique_id = original_entry_state
        pending_transition = CONF_PREVIOUS_REGISTRY_ID in original_data
        current_address = str(original_data.get(CONF_ADDRESS, "")).upper()
        current_name = str(original_data.get(CONF_DEVICE_NAME, original_title))
        errors: dict[str, str] = {}

        await bluetooth.async_request_active_scan(self.hass)
        if user_input is not None and (
            start_abort_reason := self._reconfigure_start_abort_reason(
                reconfigure_entry,
                original_entry_state,
            )
        ):
            return self.async_abort(reason=start_abort_reason)

        discovered_devices = self._discover_reconfigure_candidates(reconfigure_entry)
        genuinely_discovered_addresses = set(discovered_devices)
        if current_address and current_address not in discovered_devices:
            # Keep the current route selectable when the device is temporarily silent.
            discovered_devices[current_address] = BluetoothServiceInfoBleak(
                name=current_name,
                address=current_address,
                rssi=0,
                service_uuids=[SERVICE_UUID],
                connectable=True,
                manufacturer_data={},
                service_data={},
                source="local",
                device=cast(Any, None),
                advertisement=cast(Any, None),
                time=0,
                tx_power=None,
            )

        schema = vol.Schema(
            {
                vol.Required(CONF_ADDRESS, default=current_address): vol.In(
                    {
                        address: _display_name(info)
                        for address, info in discovered_devices.items()
                    }
                ),
                vol.Required(CONF_DEVICE_NAME, default=current_name): str,
                vol.Optional(CONF_DEVICE_CHANGE): SelectSelector(
                    SelectSelectorConfig(
                        options=["same_device", "replacement"],
                        translation_key="device_change",
                    )
                ),
            }
        )

        if unload_error := async_unload_block_reason(self.hass, reconfigure_entry):
            errors["base"] = unload_error
        elif user_input is not None:
            address = str(user_input[CONF_ADDRESS]).upper()
            device_name = str(user_input[CONF_DEVICE_NAME]).strip() or current_name
            was_discovered = address in genuinely_discovered_addresses

            if self._is_address_in_use(reconfigure_entry, address):
                errors[CONF_ADDRESS] = "already_configured"
            elif (
                address != current_address
                or (pending_transition and CONF_DEVICE_CHANGE in user_input)
            ) and user_input.get(CONF_DEVICE_CHANGE) not in (
                "same_device",
                "replacement",
            ):
                errors[CONF_DEVICE_CHANGE] = "device_change_required"
            else:
                discovery_info = discovered_devices.get(address)
                if discovery_info is None:
                    discovery_info = BluetoothServiceInfoBleak(
                        name=current_name,
                        address=address,
                        rssi=0,
                        service_uuids=[SERVICE_UUID],
                        connectable=True,
                        manufacturer_data={},
                        service_data={},
                        source="local",
                        device=cast(Any, None),
                        advertisement=cast(Any, None),
                        time=0,
                        tx_power=None,
                    )
                abort_reason: str | None = None
                reuse_active_session = self._can_reuse_active_reconfigure_session(
                    reconfigure_entry,
                    address,
                )
                if not reuse_active_session:
                    abort_reason = await self._async_probe_candidate(
                        address=address,
                        advertised_name=discovery_info.name or current_name,
                    )
                else:
                    skip_probe(self.hass, getattr(self, "flow_id", None), address)
                if not self._is_current_reconfigure_entry(reconfigure_entry):
                    return self.async_abort(reason="reconfigure_entry_removed")
                if commit_error := self._post_probe_reconfigure_error(
                    reconfigure_entry,
                    address,
                    original_entry_state,
                    abort_reason,
                ):
                    errors[commit_error[0]] = commit_error[1]
                else:
                    entry_title, data_updates, update_error = (
                        build_reconfigure_entry_updates(
                            self.hass,
                            reconfigure_entry,
                            address=address,
                            current_address=current_address,
                            device_name=device_name,
                            discovery_name=discovery_info.name,
                            was_discovered=was_discovered,
                            pending_transition=pending_transition,
                            user_input=user_input,
                        )
                    )
                    if update_error is not None:
                        errors["base"] = update_error
                    if not errors:
                        changed = (
                            reconfigure_entry.data
                            != reconfigure_entry.data | data_updates
                            or reconfigure_entry.title != entry_title
                            or reconfigure_entry.unique_id != address
                        )
                        result = self.async_update_and_abort(
                            reconfigure_entry,
                            unique_id=address,
                            title=entry_title,
                            data_updates=data_updates,
                        )
                        schedule_reconfigure_reload(
                            self.hass, reconfigure_entry, changed
                        )
                        return result

        register_flow_candidates(
            self.hass,
            getattr(self, "flow_id", None),
            "reconfigure",
            list(discovered_devices),
        )
        return cast(Any, self.async_show_form)(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
        )

    def _can_reuse_active_reconfigure_session(
        self,
        reconfigure_entry: ConfigEntry[Any],
        address: str,
    ) -> bool:
        """Allow same-address reconfigure when runtime telemetry is already fresh."""
        current_address = str(reconfigure_entry.data.get(CONF_ADDRESS, "")).upper()
        if address != current_address:
            return False

        runtime_data = getattr(reconfigure_entry, "runtime_data", None)
        coordinator = getattr(runtime_data, "coordinator", None)
        if coordinator is None:
            return False

        is_fresh = bool(getattr(coordinator, "status_is_fresh", False))
        if not is_fresh:
            return False

        _LOGGER.debug(
            "Skipping reconfigure probe for %s because the existing session is active",
            address,
        )
        return True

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

    @callback
    def _discover_reconfigure_candidates(
        self,
        reconfigure_entry: ConfigEntry[Any],
    ) -> dict[str, BluetoothServiceInfoBleak]:
        discovered: dict[str, BluetoothServiceInfoBleak] = {}
        for discovery_info in bluetooth.async_discovered_service_info(
            self.hass, connectable=True
        ):
            address = discovery_info.address.upper()
            if not _matches_device(discovery_info):
                continue
            if not identify_model(discovery_info.name).supported:
                continue
            discovered[address] = discovery_info
        return discovered

    def _is_address_in_use(
        self,
        reconfigure_entry: ConfigEntry[Any],
        address: str,
    ) -> bool:
        config_entries = getattr(self.hass, "config_entries", None)
        if config_entries is None or not hasattr(config_entries, "async_entries"):
            return False

        normalized_address = address.upper()
        for entry in config_entries.async_entries(DOMAIN):
            if entry.entry_id == reconfigure_entry.entry_id:
                continue
            entry_address = str(entry.data.get(CONF_ADDRESS, "")).upper()
            entry_unique_id = str(entry.unique_id or "").upper()
            if (
                entry_address == normalized_address
                or entry_unique_id == normalized_address
            ):
                return True
        return False

    def _is_current_reconfigure_entry(
        self,
        reconfigure_entry: ConfigEntry[Any],
    ) -> bool:
        """Reject a flow whose entry was removed while its probe was pending."""
        return any(
            entry is reconfigure_entry
            for entry in self.hass.config_entries.async_entries(DOMAIN)
        )

    def _reconfigure_start_abort_reason(
        self,
        reconfigure_entry: ConfigEntry[Any],
        original_entry_state: tuple[dict[str, Any], str, str | None],
    ) -> str | None:
        """Reject submission after its active scan changed or removed the entry."""
        if not self._is_current_reconfigure_entry(reconfigure_entry):
            return "reconfigure_entry_removed"
        if original_entry_state != (
            dict(reconfigure_entry.data),
            reconfigure_entry.title,
            reconfigure_entry.unique_id,
        ):
            return "reconfigure_changed"
        return None

    def _reconfigure_commit_error(
        self,
        reconfigure_entry: ConfigEntry[Any],
        address: str,
        original_entry_state: tuple[dict[str, Any], str, str | None],
    ) -> tuple[str, str] | None:
        """Revalidate entry state and address ownership at the commit boundary."""
        if not self._is_current_reconfigure_entry(reconfigure_entry) or (
            original_entry_state
            != (
                dict(reconfigure_entry.data),
                reconfigure_entry.title,
                reconfigure_entry.unique_id,
            )
        ):
            return "base", "reconfigure_changed"
        if self._is_address_in_use(reconfigure_entry, address):
            return CONF_ADDRESS, "already_configured"
        return None

    def _post_probe_reconfigure_error(
        self,
        reconfigure_entry: ConfigEntry[Any],
        address: str,
        original_entry_state: tuple[dict[str, Any], str, str | None],
        abort_reason: str | None,
    ) -> tuple[str, str] | None:
        """Apply post-probe lifecycle, outcome, and commit-boundary checks."""
        if unload_error := async_unload_block_reason(self.hass, reconfigure_entry):
            return "base", unload_error
        if abort_reason is not None:
            return "base", abort_reason
        if self._probe_error is not None:
            return "base", self._probe_error
        return self._reconfigure_commit_error(
            reconfigure_entry,
            address,
            original_entry_state,
        )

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


def _matches_device(discovery_info: BluetoothServiceInfoBleak) -> bool:
    name = (discovery_info.name or "").upper()
    service_uuids = {uuid.lower() for uuid in discovery_info.service_uuids}
    return (
        name.startswith("R600")
        or name.startswith("VOLIX P1800")
        or name.startswith("AP R")
        or name.startswith("AP S")
        or name.startswith("ALLPOWERS")
        or SERVICE_UUID in service_uuids
    )


def _display_name(discovery_info: BluetoothServiceInfoBleak) -> str:
    name = discovery_info.name or "ALLPOWERS"
    return f"{name} ({discovery_info.address.upper()})"


def _entry_title(discovery_info: BluetoothServiceInfoBleak) -> str:
    name = discovery_info.name or "ALLPOWERS"
    compact = discovery_info.address.replace(":", "").replace("-", "")
    return f"{name} {compact[-4:].upper()}"
