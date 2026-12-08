"""Reconfiguration identity and registry update decisions."""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_ADDRESS

from ..const import (
    CONF_DEVICE_CHANGE,
    CONF_DEVICE_IDENTITY,
    CONF_DEVICE_IDENTITY_CONFLICT,
    CONF_DEVICE_NAME,
    CONF_PREVIOUS_REGISTRY_ID,
    CONF_REGISTRY_ID,
    CONF_REPLACE_DEVICE,
)
from ..device_client.model_support import has_specific_model_identity
from ..registry import (
    async_registry_source_address,
    async_registry_transition_conflicts,
)

_LOGGER = logging.getLogger(__name__)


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
    ):
        model_identity = discovery_name.strip()

    compact = address.replace(":", "").replace("-", "")
    entry_title = f"{device_name} {compact[-4:].upper()}"
    data_updates: dict[str, Any] = {
        CONF_ADDRESS: address,
        CONF_DEVICE_NAME: device_name,
        CONF_DEVICE_IDENTITY: model_identity,
    }
    if address == current_address and not (
        pending_transition and CONF_DEVICE_CHANGE in user_input
    ):
        return entry_title, data_updates, None

    data_updates[CONF_DEVICE_IDENTITY_CONFLICT] = False
    source = str(
        entry.data.get(
            CONF_PREVIOUS_REGISTRY_ID,
            entry.data.get(CONF_REGISTRY_ID, current_address),
        )
    )
    rollback = (
        pending_transition
        and entry.data.get(CONF_REPLACE_DEVICE, False)
        and user_input.get(CONF_DEVICE_CHANGE) == "same_device"
        and address == async_registry_source_address(hass, entry)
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
        return entry_title, data_updates, "registry_conflict"

    data_updates.update(
        {
            CONF_REGISTRY_ID: registry_id,
            CONF_PREVIOUS_REGISTRY_ID: source,
            CONF_REPLACE_DEVICE: replace_device,
        }
    )
    return entry_title, data_updates, None


def schedule_reconfigure_reload(
    hass: Any, entry: ConfigEntry[Any], changed: bool
) -> None:
    """Reload changed entries without listeners or entries in setup error."""
    if not entry.update_listeners and (
        changed
        or entry.state in (ConfigEntryState.SETUP_RETRY, ConfigEntryState.SETUP_ERROR)
    ):
        hass.config_entries.async_schedule_reload(entry.entry_id)
