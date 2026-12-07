"""The device-client runtime can be imported and constructed without HA."""

from __future__ import annotations

import builtins
from importlib import import_module
from pathlib import Path
import sys
from types import ModuleType

import pytest


@pytest.mark.asyncio
async def test_device_client_core_imports_and_constructs_without_home_assistant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package_dir = Path(__file__).parents[1] / "custom_components" / "allpowers_ble"
    package_name = "isolated_device_client_package"
    package = ModuleType(package_name)
    package.__path__ = [str(package_dir)]  # type: ignore[attr-defined]
    sys.modules[package_name] = package
    home_assistant_modules_before = {
        name
        for name in sys.modules
        if name == "homeassistant" or name.startswith("homeassistant.")
    }
    original_import = builtins.__import__

    def reject_home_assistant(name: str, *args: object, **kwargs: object) -> object:
        if name == "homeassistant" or name.startswith("homeassistant."):
            raise AssertionError(f"unexpected Home Assistant import: {name}")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_home_assistant)
    try:
        module = import_module(f"{package_name}.device_client")
        client = module.AllpowersDeviceClient(
            address="aa:bb:cc:dd:ee:ff",
            advertised_name="ALLPOWERS R600",
            options=module.ConnectionOptions(),
            device_provider=lambda _address: None,
        )

        assert client.address == "AA:BB:CC:DD:EE:FF"
        assert client.is_connected is False
        assert client.observed_route == "unverified"
        assert client._route_provider(object()).evidence == "no_ha_wrapper"
        protocol = import_module(f"{package_name}.protocol")
        with pytest.raises(protocol.StateUnavailableError, match="preflight failed"):
            await client.async_hil_set_output(
                module.ModelFeature.AC_OUTPUT,
                False,
                expected_generation=0,
                semantic_validator=lambda _profile, _status: True,
                expected_model="R600",
                expected_hardware="0.3",
                expected_firmware=None,
            )
        home_assistant_modules_after = {
            name
            for name in sys.modules
            if name == "homeassistant" or name.startswith("homeassistant.")
        }
        assert home_assistant_modules_after == home_assistant_modules_before
    finally:
        for name in tuple(sys.modules):
            if name == package_name or name.startswith(f"{package_name}."):
                sys.modules.pop(name, None)
