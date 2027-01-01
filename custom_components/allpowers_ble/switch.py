"""Switch entities for ALLPOWERS BLE."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import callback
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AllpowersConfigEntry
from .entity import (
    AllpowersOutputControlEntity,
    AllpowersSettingsControlEntity,
    raise_command_error,
    feature_is_production_authorized,
    output_control_is_authorized,
    model_feature_for_entity_key,
)


@dataclass(frozen=True, kw_only=True)
class AllpowersSwitchDescription(SwitchEntityDescription):
    """Describe an ALLPOWERS switch."""

    value_fn: Callable[[AllpowersConfigEntry], bool | None]
    command_fn: Callable[[AllpowersConfigEntry, bool], Awaitable[None]]
    settings_control: bool = False


def _switch_description(**kwargs: Any) -> AllpowersSwitchDescription:
    """Build switch descriptions in a pylint-friendly way."""
    return AllpowersSwitchDescription(**kwargs)


SWITCH_DESCRIPTIONS: tuple[AllpowersSwitchDescription, ...] = (
    _switch_description(
        key="ac_output",
        translation_key="ac_output",
        icon="mdi:power-socket",
        value_fn=lambda entry: (
            entry.runtime_data.coordinator.data.status.ac_enabled
            if entry.runtime_data.coordinator.data.status
            else None
        ),
        command_fn=lambda entry, enabled: entry.runtime_data.client.async_set_ac(
            enabled
        ),
    ),
    _switch_description(
        key="dc_output",
        translation_key="dc_output",
        icon="mdi:current-dc",
        value_fn=lambda entry: (
            entry.runtime_data.coordinator.data.status.dc_enabled
            if entry.runtime_data.coordinator.data.status
            else None
        ),
        command_fn=lambda entry, enabled: entry.runtime_data.client.async_set_dc(
            enabled
        ),
    ),
    _switch_description(
        key="light",
        translation_key="light",
        icon="mdi:lightbulb",
        value_fn=lambda entry: (
            entry.runtime_data.coordinator.data.status.light_enabled
            if entry.runtime_data.coordinator.data.status
            else None
        ),
        command_fn=lambda entry, enabled: entry.runtime_data.client.async_set_light(
            enabled
        ),
    ),
    _switch_description(
        key="eco_mode",
        translation_key="eco_mode",
        icon="mdi:leaf",
        settings_control=True,
        value_fn=lambda entry: (
            entry.runtime_data.coordinator.data.settings.eco_enabled
            if entry.runtime_data.coordinator.data.settings
            else None
        ),
        command_fn=lambda entry, enabled: entry.runtime_data.client.async_set_eco(
            enabled
        ),
    ),
    _switch_description(
        key="car_charger",
        translation_key="car_charger",
        icon="mdi:car-battery",
        settings_control=True,
        entity_registry_enabled_default=False,
        value_fn=lambda entry: (
            entry.runtime_data.coordinator.data.settings.car_charger_enabled
            if entry.runtime_data.coordinator.data.settings
            else None
        ),
        command_fn=lambda entry, enabled: (
            entry.runtime_data.client.async_set_car_charger(enabled)
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AllpowersConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up ALLPOWERS BLE switches."""
    del hass
    coordinator = entry.runtime_data.coordinator
    added_keys: set[str] = set()

    @callback
    def _async_add_supported_switches() -> None:
        new_descriptions = tuple(
            description
            for description in SWITCH_DESCRIPTIONS
            if description.key not in added_keys
            and (
                output_control_is_authorized(coordinator, description.key)
                if not description.settings_control
                else feature_is_production_authorized(coordinator, description.key)
            )
        )
        if not new_descriptions:
            return

        added_keys.update(description.key for description in new_descriptions)
        async_add_entities(
            AllpowersSettingsSwitch(entry, description)
            if description.settings_control
            else AllpowersOutputSwitch(entry, description)
            for description in new_descriptions
        )

    _async_add_supported_switches()
    add_listener = getattr(coordinator, "async_add_listener", None)
    if callable(add_listener):
        entry.async_on_unload(add_listener(_async_add_supported_switches))


class _AllpowersSwitchMixin:
    """Shared switch implementation."""

    entity_description: Any
    _entry: AllpowersConfigEntry

    @property
    def is_on(self) -> bool | None:
        """Return the current switch state."""
        return self.entity_description.value_fn(self._entry)

    async def async_turn_on(self, **kwargs: object) -> None:
        """Turn on the feature."""
        del kwargs
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: object) -> None:
        """Turn off the feature."""
        del kwargs
        await self._async_set(False)

    async def _async_set(self, enabled: bool) -> None:
        try:
            await self.entity_description.command_fn(self._entry, enabled)
        except Exception as ex:
            raise_command_error(ex)

    async def async_set_and_confirm(self, enabled: bool) -> dict[str, str]:
        """Set this output and wait for validated current-session telemetry."""
        feature = model_feature_for_entity_key(self.entity_description.key)
        if feature is None:
            raise ValueError("This switch does not expose a confirmed control")
        try:
            outcome = await self._entry.runtime_data.client.async_execute_confirmed(
                feature, enabled
            )
            return {"outcome": outcome.value}
        except Exception as ex:
            raise_command_error(ex)


class AllpowersOutputSwitch(
    AllpowersOutputControlEntity,
    _AllpowersSwitchMixin,
    SwitchEntity,
):
    """AC, DC, or light output switch."""

    def __init__(
        self,
        entry: AllpowersConfigEntry,
        description: AllpowersSwitchDescription,
    ) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description
        self._entry = entry


class AllpowersSettingsSwitch(
    AllpowersSettingsControlEntity,
    _AllpowersSwitchMixin,
    SwitchEntity,
):
    """Settings-backed switch preserving unknown protocol bits."""

    def __init__(
        self,
        entry: AllpowersConfigEntry,
        description: AllpowersSwitchDescription,
    ) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description
        self._entry = entry

    @property
    def available(self) -> bool:
        """Require a fresh settings snapshot and explicit opt-in when experimental."""
        if not super().available:
            return False
        if (
            self.entity_description.key == "car_charger"
            and not self.coordinator.client.options.enable_car_charger
        ):
            return False
        return True
