"""Shared fake GATT clients for probe-related runtime tests."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.allpowers_ble import client as client_module
from tests.ha_stubs import FakeCharacteristic, FakeClient, FakeDevice
from tests.helpers import FakeHass


class Services:
    """GATT collection with service-owned characteristics."""

    def __init__(
        self,
        *,
        service: bool = True,
        characteristics: bool = True,
        notify_properties: tuple[str, ...] = ("notify",),
        write_properties: tuple[str, ...] = ("write-without-response",),
    ) -> None:
        self.notify = FakeCharacteristic(notify_properties)
        self.write = FakeCharacteristic(write_properties)
        self.service = service
        self.characteristics = characteristics
        self.required_service = SimpleNamespace(
            get_characteristic=self._get_characteristic
        )

    def _get_characteristic(self, uuid: str) -> object | None:
        if not self.characteristics:
            return None
        return {
            client_module.NOTIFY_UUID: self.notify,
            client_module.WRITE_UUID: self.write,
        }.get(uuid)

    def get_service(self, uuid: str) -> object | None:
        if self.service and uuid == client_module.SERVICE_UUID:
            return self.required_service
        return None

    def get_characteristic(self, uuid: str) -> object | None:
        return self._get_characteristic(uuid)


class ProbeClient(FakeClient):
    """Fake client that can emit notifications in response to a status request."""

    def __init__(
        self,
        frames: list[bytes],
        *,
        disconnect_error: Exception | None = None,
    ) -> None:
        super().__init__()
        self.services = Services()
        self.frames = frames
        self.disconnect_error = disconnect_error

    async def write_gatt_char(
        self,
        characteristic: object,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        await super().write_gatt_char(characteristic, data, response=response)
        assert self.notification_callback is not None
        for frame in self.frames:
            self.notification_callback(FakeCharacteristic(), bytearray(frame))

    async def disconnect(self) -> None:
        if self.disconnect_error is not None:
            raise self.disconnect_error
        await super().disconnect()


class ProbeClientWithStopNotify(ProbeClient):
    """Probe client variant that records stop_notify cleanup calls."""

    def __init__(self, frames: list[bytes]) -> None:
        super().__init__(frames)
        self.stop_notify_calls = 0

    async def stop_notify(self, characteristic: object) -> None:
        del characteristic
        self.stop_notify_calls += 1


async def _probe_for_cleanup_test(
    monkeypatch: pytest.MonkeyPatch,
    fake: ProbeClient,
    *,
    timeout: float,
    hass: FakeHass | None = None,
) -> client_module.ProbeResult:
    """Run a real probe against a controlled temporary BLE client."""

    async def establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    return await client_module.async_probe_device(
        hass or FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        timeout=timeout,
    )
