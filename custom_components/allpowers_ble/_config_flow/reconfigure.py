"""Reconfiguration identity and registry update decisions."""

from __future__ import annotations

import logging
from typing import Any, cast

import voluptuous as vol

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from uuid import uuid4

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig

from ..const import (
    DOMAIN,
    SERVICE_UUID,
    CONF_DEVICE_CHANGE,
    CONF_DEVICE_IDENTITY,
    CONF_DEVICE_IDENTITY_CONFLICT,
    CONF_DEVICE_NAME,
    CONF_PASSIVE_ADDRESS,
    CONF_PREVIOUS_REGISTRY_ID,
    CONF_REGISTRY_ID,
    CONF_REPLACE_DEVICE,
)
from ..device_client.model_support import (
    canonical_model_identity,
    has_specific_model_identity,
    identify_model,
)
from ..hil.probe import register_flow_candidates, skip_probe
from ..repairs import async_unload_block_reason
from .discovery import _candidate_probe_name, _display_name, _matches_device
from ..registry import (
    async_registry_source_address,
    async_registry_transition_conflicts,
)

_LOGGER = logging.getLogger(__name__)


def _is_passive_identity(identity: str | None) -> bool:
    canonical = canonical_model_identity(identity)
    return bool(canonical and identify_model(canonical).passive_telemetry)


def is_reconfigure_rollback(
    hass: Any,
    entry: ConfigEntry[Any],
    *,
    address: str,
    pending_transition: bool,
    user_input: dict[str, Any],
) -> bool:
    """Return whether a pending replacement is reverting to its source device."""
    return (
        pending_transition
        and entry.data.get(CONF_REPLACE_DEVICE, False)
        and user_input.get(CONF_DEVICE_CHANGE) == "same_device"
        and address == async_registry_source_address(hass, entry)
    )


def candidate_is_known_passive(
    *,
    address: str,
    current_address: str,
    discovery_name: str | None,
    was_discovered: bool,
    stored_identity: str | None,
    passive_address: str | None,
    same_device: bool,
    rollback: bool,
) -> bool:
    """Apply ordered live, identity, and address-bound passive evidence."""
    live_identity = canonical_model_identity(discovery_name) if was_discovered else None
    live_support = identify_model(live_identity) if live_identity else None
    if live_support and live_support.passive_telemetry:
        return True
    if address == current_address and _is_passive_identity(stored_identity):
        return True
    if live_support and live_support.supported:
        return False
    current_passive = _is_passive_identity(stored_identity) or bool(
        passive_address and passive_address.upper() == current_address.upper()
    )
    return bool(
        passive_address
        and passive_address.upper() == address.upper()
        or address != current_address
        and same_device
        and not rollback
        and current_passive
    )


def updated_passive_address(
    *,
    existing: str | None,
    current_address: str,
    candidate_address: str,
    candidate_passive: bool,
    current_passive: bool,
    same_address: bool,
    preserve_current: bool = False,
) -> str | None:
    """Apply address-scoped passive-hint persistence rules after reconfigure."""
    if same_address:
        return (
            None
            if not candidate_passive
            and existing
            and existing.upper() == candidate_address.upper()
            else existing
        )
    if preserve_current and current_passive:
        return current_address.upper()
    if candidate_passive:
        return candidate_address.upper()
    if current_passive:
        return current_address.upper()
    if existing and existing.upper() == candidate_address.upper():
        return None
    return existing


def build_reconfigure_entry_updates(
    hass: Any,
    entry: ConfigEntry[Any],
    *,
    address: str,
    current_address: str,
    device_name: str,
    discovery_name: str | None,
    was_discovered: bool,
    pending_transition: bool,
    user_input: dict[str, Any],
    candidate_passive: bool,
) -> tuple[str, dict[str, Any], str | None]:
    """Build entry and registry updates after a candidate probe succeeds."""
    stored_identity = entry.data.get(CONF_DEVICE_IDENTITY, "")
    model_identity = (
        stored_identity
        if isinstance(stored_identity, str)
        and has_specific_model_identity(stored_identity)
        else ""
    )
    if address != current_address:
        model_identity = ""
    if (
        was_discovered
        and discovery_name is not None
        and has_specific_model_identity(discovery_name)
        and (
            address != current_address
            or not _is_passive_identity(stored_identity)
            or _is_passive_identity(discovery_name)
        )
    ):
        model_identity = discovery_name.strip()

    compact = address.replace(":", "").replace("-", "")
    entry_title = f"{device_name} {compact[-4:].upper()}"
    data_updates: dict[str, Any] = {
        CONF_ADDRESS: address,
        CONF_DEVICE_NAME: device_name,
        CONF_DEVICE_IDENTITY: model_identity,
    }
    existing_hint_value = entry.data.get(CONF_PASSIVE_ADDRESS)
    existing_hint = (
        existing_hint_value if isinstance(existing_hint_value, str) else None
    )
    current_passive = _is_passive_identity(stored_identity) or bool(
        existing_hint and existing_hint.upper() == current_address.upper()
    )
    passive_address = updated_passive_address(
        existing=existing_hint,
        current_address=current_address,
        candidate_address=address,
        candidate_passive=candidate_passive,
        current_passive=current_passive,
        same_address=address == current_address,
        preserve_current=(
            user_input.get(CONF_DEVICE_CHANGE) == "replacement"
            and (not candidate_passive or _is_passive_identity(model_identity))
        ),
    )
    next_data = dict(entry.data) | data_updates
    if passive_address is None:
        next_data.pop(CONF_PASSIVE_ADDRESS, None)
    else:
        next_data[CONF_PASSIVE_ADDRESS] = passive_address.upper()
    if address == current_address and not (
        pending_transition and CONF_DEVICE_CHANGE in user_input
    ):
        return entry_title, next_data, None

    next_data[CONF_DEVICE_IDENTITY_CONFLICT] = False
    source = str(
        entry.data.get(
            CONF_PREVIOUS_REGISTRY_ID,
            entry.data.get(CONF_REGISTRY_ID, current_address),
        )
    )
    rollback = is_reconfigure_rollback(
        hass,
        entry,
        address=address,
        pending_transition=pending_transition,
        user_input=user_input,
    )
    replace_device = not rollback and (
        user_input[CONF_DEVICE_CHANGE] == "replacement"
        or entry.data.get(CONF_REPLACE_DEVICE, False)
    )
    registry_id = (
        source
        if rollback
        else uuid4().hex
        if replace_device
        else str(entry.data.get(CONF_REGISTRY_ID, uuid4().hex))
    )
    if not replace_device and async_registry_transition_conflicts(
        hass, entry, registry_id, address
    ):
        _LOGGER.error("Registry identity collision for config entry %s", entry.entry_id)
        return entry_title, next_data, "registry_conflict"

    next_data.update(
        {
            CONF_REGISTRY_ID: registry_id,
            CONF_PREVIOUS_REGISTRY_ID: source,
            CONF_REPLACE_DEVICE: replace_device,
        }
    )
    return entry_title, next_data, None


def schedule_reconfigure_reload(
    hass: Any, entry: ConfigEntry[Any], changed: bool
) -> None:
    """Reload changed entries without listeners or entries in setup error."""
    if not entry.update_listeners and (
        changed
        or entry.state in (ConfigEntryState.SETUP_RETRY, ConfigEntryState.SETUP_ERROR)
    ):
        hass.config_entries.async_schedule_reload(entry.entry_id)


class ReconfigureFlow(ConfigFlow):
    """Base flow for config-entry reconfiguration policy."""

    _probe_error: str | None

    async def _async_probe_candidate(
        self, *, address: str, advertised_name: str, known_passive: bool = False
    ) -> str | None:
        """Probe a candidate; concrete setup flow provides transport behavior."""
        raise NotImplementedError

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
                rollback = is_reconfigure_rollback(
                    self.hass,
                    reconfigure_entry,
                    address=address,
                    pending_transition=pending_transition,
                    user_input=user_input,
                )
                known_passive = candidate_is_known_passive(
                    address=address,
                    current_address=current_address,
                    discovery_name=discovery_info.name,
                    was_discovered=was_discovered,
                    stored_identity=original_data.get(CONF_DEVICE_IDENTITY),
                    passive_address=original_data.get(CONF_PASSIVE_ADDRESS),
                    same_device=user_input.get(CONF_DEVICE_CHANGE) == "same_device",
                    rollback=rollback,
                )
                reuse_active_session = self._can_reuse_active_reconfigure_session(
                    reconfigure_entry,
                    address,
                )
                if not reuse_active_session:
                    abort_reason = await self._async_probe_candidate(
                        address=address,
                        advertised_name=_candidate_probe_name(
                            discovery_info.name,
                            address=address,
                            current_address=current_address,
                            user_input=user_input,
                            current_name=current_name,
                            stored_identity=str(
                                original_data.get(CONF_DEVICE_IDENTITY, "")
                            ),
                            rollback=rollback,
                        ),
                        known_passive=known_passive,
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
                            candidate_passive=known_passive,
                        )
                    )
                    if update_error is not None:
                        errors["base"] = update_error
                    if not errors:
                        changed = (
                            reconfigure_entry.data != data_updates
                            or reconfigure_entry.title != entry_title
                            or reconfigure_entry.unique_id != address
                        )
                        result = self.async_update_and_abort(
                            reconfigure_entry,
                            unique_id=address,
                            title=entry_title,
                            data=data_updates,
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
