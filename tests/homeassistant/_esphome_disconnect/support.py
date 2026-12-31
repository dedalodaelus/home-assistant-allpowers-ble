"""Guard ESPHome's synchronous disconnect callback ordering with real HA BLE."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass
import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from typing import Any, cast

from aioesphomeapi import (
    APIVersion,
    APIConnectionError,
    BluetoothGATTCharacteristic,
    BluetoothGATTService,
    BluetoothGATTServices,
    BluetoothLEAdvertisement,
    BluetoothProxyFeature,
    DeviceInfo,
)
from aioesphomeapi.core import TimeoutAPIError
import pytest
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble.const import NOTIFY_UUID, SERVICE_UUID, WRITE_UUID
from custom_components.allpowers_ble.client import AllpowersBLEClient
from tests.helpers import ADDRESS

_DISCONNECT_CALLER: ContextVar[str] = ContextVar("disconnect_caller", default="other")
_PROXY_SOURCES = ("02:00:00:00:00:01", "02:00:00:00:00:02")


class OrderedCallbacks:
    """Set-like callback collection whose snapshot order is an explicit input."""

    def __init__(self) -> None:
        self._callbacks: list[Any] = []

    def __iter__(self) -> Any:
        return iter(self._callbacks)

    def add(self, callback: Any) -> None:
        if callback not in self._callbacks:
            self._callbacks.append(callback)

    def discard(self, callback: Any) -> None:
        if callback in self._callbacks:
            self._callbacks.remove(callback)

    def clear(self) -> None:
        self._callbacks.clear()

    def copy(self) -> list[Any]:
        return list(self._callbacks)

    def set_order(self, callbacks: list[Any]) -> None:
        assert set(callbacks) == set(self._callbacks)
        self._callbacks = callbacks


@dataclass
class Event:
    """One lifecycle fact observed at a real production boundary."""

    kind: str
    proxy: str | None = None
    connected: bool | None = None
    caller: str | None = None
    generation: int | None = None
    error: str | None = None


class EventLog:
    """Ordered event log with a condition signal for bounded asynchronous waits."""

    def __init__(self) -> None:
        self.events: list[Event] = []
        self.changed = asyncio.Event()

    def record(self, event: Event) -> None:
        self.events.append(event)
        self.changed.set()

    async def wait_until(self, predicate: Any, timeout: float = 4) -> None:
        async with asyncio.timeout(timeout):
            while not predicate():
                self.changed.clear()
                if predicate():
                    return
                await self.changed.wait()


def _ordering_violations(events: list[Event]) -> list[str]:
    """Find foreign disconnect requests and unproven second connections."""
    violations = [
        "foreign disconnect request"
        for event in events
        if event.kind == "disconnect_request" and event.caller != "integration"
    ]
    connections = [event for event in events if event.kind == "connection_opened"]
    if len(connections) > 1:
        first_request = next(
            (event for event in events if event.kind == "disconnect_request"), None
        )
        second_connection_index = next(
            index for index, event in enumerate(events) if event is connections[1]
        )
        release_was_confirmed = any(
            event.kind == "release_confirmed"
            for event in events[:second_connection_index]
        )
        link_was_already_down = (
            first_request is not None and not first_request.connected
        )
        if not release_was_confirmed and not link_was_already_down:
            violations.append("second connection opened before release proof")
    return violations


class ProxyAPI:
    """Fake ESPHome API; scanner, clients, wrapper, and manager stay real."""

    def __init__(
        self,
        name: str,
        events: EventLog,
        failure: str,
        *,
        loss_during_release: bool,
        negative_control: bool = False,
        status_frame: bytes,
    ) -> None:
        self.name = name
        self.events = events
        self.failure = failure
        self.loss_during_release = loss_during_release
        self.negative_control = negative_control
        self.status_frame = status_frame
        self.api_version = APIVersion(1, 9)
        self.advertisement_callback: Any = None
        self.connection_state_callback: Any = None
        self.notification_callbacks: dict[int, Any] = {}
        self.disconnect_count = 0
        self.first_disconnect_entered = asyncio.Event()
        self.retry_disconnect_entered = asyncio.Event()
        self.proxy_loss = asyncio.Event()
        self.confirm_release = asyncio.Event()

    def subscribe_bluetooth_le_advertisements(self, callback: Any) -> Any:
        self.advertisement_callback = callback
        return lambda: None

    def subscribe_bluetooth_connections_free(self, callback: Any) -> Any:
        callback(1, 1, [])
        return lambda: None

    async def bluetooth_device_connect(
        self, address: int, callback: Any, **kwargs: Any
    ) -> Any:
        del address, kwargs
        self.connection_state_callback = callback
        self.events.record(Event("connection_opened", proxy=self.name))
        callback(True, 23, 0)
        return lambda: None

    async def bluetooth_gatt_get_services(self, address: int) -> BluetoothGATTServices:
        return cast(Any, BluetoothGATTServices)(
            address=address,
            services=[
                cast(Any, BluetoothGATTService)(
                    uuid=SERVICE_UUID,
                    handle=1,
                    characteristics=[
                        cast(Any, BluetoothGATTCharacteristic)(
                            uuid=NOTIFY_UUID, handle=2, properties=0x10
                        ),
                        cast(Any, BluetoothGATTCharacteristic)(
                            uuid=WRITE_UUID, handle=3, properties=0x08
                        ),
                    ],
                )
            ],
        )

    async def bluetooth_gatt_start_notify(
        self, address: int, handle: int, callback: Any, timeout: float
    ) -> tuple[Any, Any]:
        del address, timeout
        self.notification_callbacks[handle] = callback

        async def async_cancel() -> None:
            return None

        return async_cancel, lambda: self.notification_callbacks.pop(handle, None)

    def bluetooth_gatt_stop_notify(self, address: int, handle: int) -> None:
        del address
        self.notification_callbacks.pop(handle, None)

    async def bluetooth_gatt_write(
        self, address: int, handle: int, data: bytes, response: bool
    ) -> None:
        del address, handle, data, response
        for callback in tuple(self.notification_callbacks.values()):
            callback(2, self.status_frame)

    async def bluetooth_device_disconnect(self, address: int, **kwargs: Any) -> None:
        del address, kwargs
        number, _connected = self._record_disconnect_request()
        if self.loss_during_release and number == 1:
            await self.proxy_loss.wait()
        if self.failure == "api_error" and (
            self.negative_control or number == 1 or not self.confirm_release.is_set()
        ):
            raise APIConnectionError("synthetic proxy API failure")
        if self.failure == "api_timeout" and number == 1:
            raise TimeoutAPIError("synthetic proxy API timeout")
        if self.failure == "proxy_silent" and number == 1:
            await asyncio.Event().wait()
        if number > 1 and self.failure != "api_error":
            await self.confirm_release.wait()
        self.events.record(Event("release_confirmed", proxy=self.name))

    def _record_disconnect_request(self) -> tuple[int, bool]:
        self.disconnect_count += 1
        number = self.disconnect_count
        state_callback = getattr(
            self.connection_state_callback, "func", self.connection_state_callback
        )
        backend = getattr(state_callback, "__self__", None)
        connected = bool(backend and backend.is_connected)
        self.events.record(
            Event(
                "disconnect_request",
                proxy=self.name,
                connected=connected,
                caller=_DISCONNECT_CALLER.get(),
            )
        )
        if number == 1:
            self.first_disconnect_entered.set()
        else:
            self.retry_disconnect_entered.set()
        return number, connected


class ReturningProxyAPI(ProxyAPI):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.release_state = "silent"
        self.release_state_changed = asyncio.Event()

    def set_release_state(self, state: str) -> None:
        self.release_state = state
        self.release_state_changed.set()

    async def bluetooth_device_disconnect(self, address: int, **kwargs: Any) -> None:
        del address, kwargs
        self._record_disconnect_request()
        while self.release_state == "silent":
            self.release_state_changed.clear()
            if self.release_state != "silent":
                break
            await self.release_state_changed.wait()
        if self.release_state == "disconnected":
            raise APIConnectionError("synthetic returning proxy is offline")
        if self.release_state == "confirmed":
            self.events.record(Event("release_confirmed", proxy=self.name))
        else:
            raise AssertionError(
                f"unexpected proxy release state: {self.release_state}"
            )


@pytest.fixture
def real_esphome_modules() -> Any:
    """Import only real ESPHome lifecycle modules, with voice imports isolated."""
    import homeassistant.components

    package_name = "homeassistant.components.esphome"
    submodule_prefix = f"{package_name}."
    voice_names = (
        "homeassistant.components.assist_satellite",
        "homeassistant.components.assist_pipeline",
    )
    tracked_names = (package_name, *voice_names)
    old_modules = {name: sys.modules.get(name) for name in tracked_names}
    old_attrs = {
        name.rsplit(".", 1)[-1]: getattr(
            homeassistant.components, name.rsplit(".", 1)[-1], None
        )
        for name in tracked_names
    }

    components_path = Path(next(iter(homeassistant.components.__path__)))
    package = ModuleType(package_name)
    package.__path__ = [str(components_path / "esphome")]
    satellite = ModuleType(voice_names[0])
    vars(satellite)["AssistSatelliteConfiguration"] = type(
        "AssistSatelliteConfiguration", (), {}
    )
    pipeline = ModuleType(voice_names[1])
    vars(pipeline)["indexed_select_key"] = lambda name, index: f"{name}_{index}"

    sys.modules[package_name] = package
    sys.modules[voice_names[0]] = satellite
    sys.modules[voice_names[1]] = pipeline
    vars(homeassistant.components)["esphome"] = package
    vars(homeassistant.components)["assist_satellite"] = satellite
    vars(homeassistant.components)["assist_pipeline"] = pipeline
    try:
        entry_data = importlib.import_module(f"{package_name}.entry_data")
        bluetooth = importlib.import_module(f"{package_name}.bluetooth")
        yield SimpleNamespace(entry_data=entry_data, bluetooth=bluetooth)
    finally:
        for name in tuple(sys.modules):
            if name == package_name or name.startswith(submodule_prefix):
                sys.modules.pop(name, None)
        for name, old_module in old_modules.items():
            if old_module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old_module
        for attr_name, old_attr in old_attrs.items():
            if old_attr is None:
                vars(homeassistant.components).pop(attr_name, None)
            else:
                vars(homeassistant.components)[attr_name] = old_attr


async def _emit_advertisement(proxy: ProxyAPI, rssi: int) -> None:
    assert proxy.advertisement_callback is not None
    from bluetooth_data_tools import mac_to_int

    proxy.advertisement_callback(
        cast(Any, BluetoothLEAdvertisement)(
            address=mac_to_int(ADDRESS),
            rssi=rssi,
            address_type=0,
            name="ALLPOWERS R600",
            service_uuids=[],
            service_data={},
            manufacturer_data={},
        )
    )


def _register_proxy(
    hass: HomeAssistant,
    modules: Any,
    api: ProxyAPI,
    name: str,
    callbacks: OrderedCallbacks | None = None,
    runtime: Any | None = None,
    info: Any | None = None,
) -> tuple[Any, Any, Any, Any]:
    from habluetooth import get_manager

    source = _PROXY_SOURCES[0 if name == "primary" else 1]
    if info is None:
        info = cast(Any, DeviceInfo)(
            name=f"{name} proxy",
            mac_address=source,
            bluetooth_mac_address=source,
            model="test proxy",
            bluetooth_proxy_feature_flags=int(
                BluetoothProxyFeature.PASSIVE_SCAN
                | BluetoothProxyFeature.ACTIVE_CONNECTIONS
            ),
        )
    if runtime is None:
        runtime = modules.entry_data.RuntimeEntryData(
            entry_id=f"esphome-{name}",
            title=f"{name} proxy",
            client=cast(Any, api),
            store=cast(Any, None),
            disconnect_callbacks=callbacks or OrderedCallbacks(),
        )
    runtime.available = True
    unregister = modules.bluetooth.async_connect_scanner(
        hass,
        cast(Any, SimpleNamespace(options={})),
        runtime,
        cast(Any, api),
        info,
        f"device-{name}",
    )
    runtime.disconnect_callbacks.add(unregister)
    scanner = next(
        scanner_obj
        for scanner_obj in get_manager().async_current_scanners()
        if scanner_obj.source == source
    )
    return runtime, unregister, scanner, info


def _connection_events(events: EventLog) -> list[Event]:
    return [event for event in events.events if event.kind == "connection_opened"]


def _event_count(events: EventLog, kind: str, error: str | None = None) -> int:
    return sum(
        event.kind == kind and (error is None or event.error == error)
        for event in events.events
    )


async def _wait_for_protected_release_fact(
    client: AllpowersBLEClient,
    events: EventLog,
    wrapper: Any,
    predicate: Any,
) -> None:
    await events.wait_until(
        lambda: (
            predicate()
            or client._runtime_failure_reason is not None
            or len(_connection_events(events)) > 1
            or client._client is not wrapper
        )
    )
    assert client._runtime_failure_reason is None
    assert len(_connection_events(events)) == 1
    assert client._client is wrapper


def _frame_with_battery(builder: Any, battery_percent: int) -> bytes:
    return builder(
        0x01,
        bytes((0x13, battery_percent, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
    )
