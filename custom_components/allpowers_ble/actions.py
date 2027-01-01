"""Home Assistant entity actions that await observed command outcomes."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import service

from .const import DOMAIN


def async_register(hass: HomeAssistant) -> None:
    """Register the opt-in switch and select confirmation actions."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        "set_switch_and_confirm",
        entity_domain="switch",
        func="async_set_and_confirm",
        schema={vol.Required("enabled"): cv.boolean},
        supports_response=SupportsResponse.OPTIONAL,
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        "select_option_and_confirm",
        entity_domain="select",
        func="async_select_and_confirm",
        schema={vol.Required("option"): cv.string},
        supports_response=SupportsResponse.OPTIONAL,
    )
