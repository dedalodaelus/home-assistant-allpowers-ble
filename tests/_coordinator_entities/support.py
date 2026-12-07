"""Coordinator and Home Assistant entity adapter tests."""

from __future__ import annotations


import pytest

from homeassistant.exceptions import HomeAssistantError


def assert_command_error(
    error_info: pytest.ExceptionInfo[HomeAssistantError],
    *,
    key: str,
    cause: type[Exception],
) -> None:
    """Assert that a writable entity exposes a translated command error."""
    error = error_info.value
    assert getattr(error, "translation_domain", None) == "allpowers_ble"
    assert getattr(error, "translation_key", None) == key
    assert isinstance(error.__cause__, cause)


class _RegistryDevice:
    """Tiny mutable record emulating Home Assistant device entries."""

    def __init__(
        self, device_id: str, *, hw_version: str | None, sw_version: str | None
    ) -> None:
        self.id = device_id
        self.hw_version = hw_version
        self.sw_version = sw_version


class _RegistryStub:
    """Small device-registry stub supporting the coordinator contract."""

    def __init__(self, devices_by_address: dict[str, _RegistryDevice]) -> None:
        self._devices_by_address = devices_by_address
        self.updates: list[tuple[str, dict[str, str]]] = []

    def async_get_device_by_identifier(
        self,
        identifier: tuple[str, str],
        config_entry_id: str,
    ) -> _RegistryDevice | None:
        del config_entry_id
        _, address = identifier
        return self._devices_by_address.get(address)

    def async_update_device(self, device_id: str, **kwargs: str) -> _RegistryDevice:
        self.updates.append((device_id, dict(kwargs)))
        for device in self._devices_by_address.values():
            if device.id != device_id:
                continue
            if "hw_version" in kwargs:
                device.hw_version = kwargs["hw_version"]
            if "sw_version" in kwargs:
                device.sw_version = kwargs["sw_version"]
            return device
        raise AssertionError(f"Unexpected device_id update: {device_id}")
