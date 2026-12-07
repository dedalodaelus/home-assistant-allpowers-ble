"""The device-client runtime can be imported and constructed without HA."""

from __future__ import annotations

import builtins
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
import sys
from types import ModuleType
from typing import Any, cast

from bleak import BleakClient
from bleak.backends.device import BLEDevice

import pytest


@pytest.mark.asyncio
async def test_device_client_core_imports_and_constructs_without_home_assistant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package_dir = Path(__file__).parents[1] / "custom_components" / "allpowers_ble"
    package_name = "isolated_device_client_package"
    package = ModuleType(package_name)
    package.__path__ = [str(package_dir)]
    sys.modules[package_name] = package
    home_assistant_modules_before = {
        name
        for name in sys.modules
        if name == "homeassistant" or name.startswith("homeassistant.")
    }
    original_import = builtins.__import__

    def reject_home_assistant(
        name: str,
        globals: dict[str, Any] | None = None,
        locals: dict[str, Any] | None = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> ModuleType:
        if name == "homeassistant" or name.startswith("homeassistant."):
            raise AssertionError(f"unexpected Home Assistant import: {name}")
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", reject_home_assistant)
    try:
        module = import_module(f"{package_name}.device_client.core")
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


def test_hil_core_imports_without_home_assistant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package_dir = Path(__file__).parents[1] / "custom_components" / "allpowers_ble"
    package_name = "isolated_hil_core_package"
    package = ModuleType(package_name)
    package.__path__ = [str(package_dir)]
    sys.modules[package_name] = package
    original_import = builtins.__import__

    def reject_home_assistant(
        name: str,
        globals: dict[str, Any] | None = None,
        locals: dict[str, Any] | None = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> ModuleType:
        if name == "homeassistant" or name.startswith("homeassistant."):
            raise AssertionError(f"unexpected Home Assistant import: {name}")
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", reject_home_assistant)
    try:
        core = import_module(f"{package_name}.hil.core")
        observer = import_module(f"{package_name}.hil.client")
        assert core.Capture is not None
        assert observer.HilClientTracer is not None
    finally:
        for name in tuple(sys.modules):
            if name == package_name or name.startswith(f"{package_name}."):
                sys.modules.pop(name, None)


@pytest.mark.asyncio
async def test_device_client_core_connects_reads_and_writes_without_home_assistant(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    package_dir = Path(__file__).parents[1] / "custom_components" / "allpowers_ble"
    package_name = "isolated_device_client_runtime_package"
    package = ModuleType(package_name)
    package.__path__ = [str(package_dir)]
    sys.modules[package_name] = package
    home_assistant_modules_before = {
        name
        for name in sys.modules
        if name == "homeassistant" or name.startswith("homeassistant.")
    }
    original_import = builtins.__import__

    def reject_home_assistant(
        name: str,
        globals: dict[str, Any] | None = None,
        locals: dict[str, Any] | None = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> ModuleType:
        if name == "homeassistant" or name.startswith("homeassistant."):
            raise AssertionError(f"unexpected Home Assistant import: {name}")
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", reject_home_assistant)
    try:
        core = import_module(f"{package_name}.device_client.core")
        probe = import_module(f"{package_name}.device_client.probe")
        protocol = import_module(f"{package_name}.protocol")
        constants = import_module(f"{package_name}.device_client.constants")
        assert callable(probe.probe_device)

        class FakeCharacteristic:
            def __init__(self, *properties: str) -> None:
                self.properties = list(properties)

        notify = FakeCharacteristic("notify")
        write = FakeCharacteristic("write")

        class FakeService:
            def get_characteristic(self, uuid: str) -> FakeCharacteristic | None:
                return {
                    constants.NOTIFY_UUID: notify,
                    constants.WRITE_UUID: write,
                }.get(uuid)

        class FakeServices:
            def get_service(self, uuid: str) -> FakeService | None:
                return FakeService() if uuid == constants.SERVICE_UUID else None

        class FakeGATTClient:
            def __init__(self) -> None:
                self.is_connected = True
                self.services = FakeServices()
                self.notification_callback: Callable[..., None] | None = None
                self.writes: list[bytes] = []

            async def start_notify(
                self,
                _characteristic: object,
                callback: Callable[..., None],
            ) -> None:
                self.notification_callback = callback

            async def write_gatt_char(
                self,
                _characteristic: object,
                data: bytes,
                *,
                response: bool,
            ) -> None:
                del response
                self.writes.append(bytes(data))
                if data != protocol.encode_status_request():
                    return
                assert self.notification_callback is not None
                self.notification_callback(notify, bytearray(settings_frame))
                self.notification_callback(notify, bytearray(status_frame))

            async def disconnect(self) -> None:
                self.is_connected = False

        fake = FakeGATTClient()

        async def establish_connection(*_args: Any, **_kwargs: Any) -> BleakClient:
            return cast(BleakClient, fake)

        device = cast(BLEDevice, object())
        client = core.AllpowersDeviceClient(
            address="AA:BB:CC:DD:EE:FF",
            advertised_name="ALLPOWERS R600",
            device_identity="R600",
            options=core.ConnectionOptions(),
            device_provider=lambda _address: device,
            establish_connection_callback=establish_connection,
            bleak_client_factory=lambda: cast(type[BleakClient], FakeGATTClient),
        )

        await client.async_start()
        try:
            await client.async_wait_ready(timeout=1.0)
            snapshot = client.snapshot()
            assert snapshot.connected
            assert snapshot.status is not None
            assert snapshot.status.battery_percent == 73
            assert snapshot.settings is not None
            assert snapshot.settings.hardware_version == "0.3"

            await client.async_set_ac(False)

            assert fake.writes == [
                protocol.encode_status_request(),
                protocol.encode_output_control(dc=True, ac=False, light=True),
            ]
        finally:
            await client.async_stop()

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
