"""Small Home Assistant action API stubs kept separate from core HA stubs."""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable, Mapping
from enum import StrEnum
from types import ModuleType
from typing import Any


class SupportsResponse(StrEnum):
    """Response modes accepted by Home Assistant service registration."""

    NONE = "none"
    OPTIONAL = "optional"
    ONLY = "only"


def _boolean(value: Any) -> bool:
    """Minimal boolean schema callable with the Home Assistant signature."""
    return bool(value)


def _string(value: Any) -> str:
    """Minimal string schema callable with the Home Assistant signature."""
    if not isinstance(value, str):
        raise ValueError("expected a string")
    return value


def async_register_platform_entity_service(
    hass: Any,
    service_domain: str,
    service_name: str,
    *,
    admin_only: bool = False,
    description_placeholders: Mapping[str, str] | None = None,
    entity_device_classes: Iterable[str | None] | None = None,
    entity_domain: str,
    func: str | Callable[..., Any],
    required_features: Iterable[int] | None = None,
    schema: Any,
    supports_response: SupportsResponse = SupportsResponse.NONE,
) -> None:
    """Record entity service registrations for tests without a HA runtime."""
    del admin_only, description_placeholders, entity_device_classes
    del required_features, schema
    registrations = getattr(hass, "service_registrations", None)
    if registrations is None:
        registrations = []
        hass.service_registrations = registrations
    registrations.append(
        (service_domain, service_name, entity_domain, func, supports_response)
    )


def install(modules: dict[str, ModuleType] | None = None) -> None:
    """Install action symbols into current stub modules or a contract map."""
    target = sys.modules if modules is None else modules
    core = target["homeassistant.core"]
    vars(core)["SupportsResponse"] = SupportsResponse
    config_validation = target["homeassistant.helpers.config_validation"]
    vars(config_validation)["boolean"] = _boolean
    vars(config_validation)["string"] = _string
    service = ModuleType("homeassistant.helpers.service")
    vars(service)["async_register_platform_entity_service"] = (
        async_register_platform_entity_service
    )
    helpers = target["homeassistant.helpers"]
    vars(helpers)["service"] = service
    target["homeassistant.helpers.service"] = service
