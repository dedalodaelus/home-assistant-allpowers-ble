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
from bleak import BleakClient
import pytest
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.const import NOTIFY_UUID, SERVICE_UUID, WRITE_UUID
from custom_components.allpowers_ble.device_client import (
    connection as connection_module,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests.helpers import ADDRESS

pytestmark = pytest.mark.homeassistant

_DISCONNECT_CALLER: ContextVar[str] = ContextVar("disconnect_caller", default="other")
_PROXY_SOURCES = ("02:00:00:00:00:01", "02:00:00:00:00:02")


class OrderedCallbacks:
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
    kind: str
    proxy: str | None = None
    connected: bool | None = None
    caller: str | None = None
    generation: int | None = None
    error: str | None = None


class EventLog:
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
        while self.release_state == "respond_unconfirmed":
            self.release_state_changed.clear()
            if self.release_state != "respond_unconfirmed":
                break
            await self.release_state_changed.wait()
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


@pytest.mark.parametrize("failure", ["api_error", "api_timeout", "proxy_silent"])
@pytest.mark.parametrize("callback_order", ["scanner_first", "client_first"])
@pytest.mark.parametrize("loss_during_release", [False, True])
@pytest.mark.asyncio
async def test_real_esphome_disconnect_ordering_preserves_transport_release(
    hass: HomeAssistant,
    enable_bluetooth: None,
    real_esphome_modules: Any,
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    failure: str,
    callback_order: str,
    loss_during_release: bool,
) -> None:
    """Real HA/ESPHome teardown must preserve ownership until release is proven."""
    del enable_bluetooth
    events = EventLog()
    primary = ProxyAPI(
        "primary",
        events,
        failure,
        loss_during_release=loss_during_release,
        status_frame=status_frame,
    )
    backup = ProxyAPI(
        "backup", events, "ok", loss_during_release=False, status_frame=status_frame
    )
    callbacks = OrderedCallbacks()
    runtimes = []
    scanners = []
    unregister_primary = None
    unregister_backup = None

    async def traced_disconnect(
        owner: Any, client: BleakClient, timeout: float
    ) -> tuple[bool, BaseException | None]:
        token = _DISCONNECT_CALLER.set("integration")
        try:
            return await original_disconnect(owner, client, timeout)
        finally:
            _DISCONNECT_CALLER.reset(token)

    original_disconnect = connection_module._disconnect_transport
    monkeypatch.setattr(connection_module, "_disconnect_transport", traced_disconnect)
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.12)

    try:
        for name, api in (("primary", primary), ("backup", backup)):
            runtime, unregister, scanner, _info = _register_proxy(
                hass,
                real_esphome_modules,
                api,
                name,
                callbacks if name == "primary" else None,
            )
            runtimes.append(runtime)
            scanners.append(scanner)
            if name == "primary":
                unregister_primary = unregister
            else:
                unregister_backup = unregister
        assert unregister_primary is not None

        await _emit_advertisement(primary, -30)
        await _emit_advertisement(backup, -75)
        await hass.async_block_till_done()

        client = AllpowersBLEClient(
            hass=hass,
            address=ADDRESS,
            advertised_name="ALLPOWERS R600",
            device_identity="ALLPOWERS R600",
            options=ConnectionOptions(reconnect_max_delay=0.1),
        )
        await client.async_start()
        try:
            await client.async_wait_ready(4)
        except TimeoutError as ex:
            connection_task = client._connection_task
            task_error = (
                connection_task.exception()
                if connection_task is not None and connection_task.done()
                else None
            )
            raise AssertionError(
                f"initial connection did not become ready: {events.events!r}; "
                f"last_error={client.snapshot().last_error!r}; "
                f"failure={client._runtime_failure_reason!r}; "
                f"connection_failure={client._connection_failure!r}; "
                f"connection_task={connection_task!r}; task_error={task_error!r}; "
                f"primary_discovery={primary.advertisement_callback is not None}"
            ) from ex
        assert (
            len([event for event in events.events if event.kind == "connection_opened"])
            == 1
        )
        assert events.events[0].proxy == "primary"
        first_wrapper = client._client
        assert first_wrapper is not None
        first_backend = cast(Any, first_wrapper._backend)
        primary_scanner_object = scanners[0]
        assert first_wrapper in primary_scanner_object._clients

        client_callback = first_backend._async_esp_disconnected
        assert client_callback in callbacks
        if callback_order == "scanner_first":
            callbacks.set_order([unregister_primary, client_callback])
        else:
            callbacks.set_order([client_callback, unregister_primary])

        if loss_during_release:
            client._request_disconnect(client._active_session_generation or 0)
            await asyncio.wait_for(primary.first_disconnect_entered.wait(), 2)
            first_request = next(
                event for event in events.events if event.kind == "disconnect_request"
            )
            assert first_request.connected is True

        events.record(Event("proxy_loss", proxy="primary"))
        runtimes[0].async_on_disconnect(hass)
        await hass.async_block_till_done()
        primary.proxy_loss.set()
        await asyncio.wait_for(primary.first_disconnect_entered.wait(), 3)

        first_request = next(
            event for event in events.events if event.kind == "disconnect_request"
        )
        assert first_request.caller == "integration"
        assert first_request.connected is loss_during_release

        if failure != "api_error" or loss_during_release:
            await asyncio.wait_for(primary.retry_disconnect_entered.wait(), 3)
            assert client._client is first_wrapper
            assert (
                len(
                    [
                        event
                        for event in events.events
                        if event.kind == "connection_opened"
                    ]
                )
                == 1
            )
            assert client.diagnostic_summary().recovery.transport_release_pending
            assert client._runtime_failure_reason is None
            assert primary.disconnect_count >= 2
            primary.confirm_release.set()
        elif failure == "api_error":
            assert primary.disconnect_count == 1
            assert not any(
                event.kind == "release_confirmed" and event.proxy == "primary"
                for event in events.events
            )

        await events.wait_until(
            lambda: (
                len(
                    [
                        event
                        for event in events.events
                        if event.kind == "connection_opened"
                    ]
                )
                >= 2
            )
        )
        await client.async_wait_ready(4)
        connections = [
            event for event in events.events if event.kind == "connection_opened"
        ]
        assert len(connections) == 2
        assert connections[1].proxy == "backup"
        assert client._active_session_generation is not None
        assert client._active_session_generation > 1
        assert client.snapshot().status is not None
        assert (
            client.diagnostic_summary().telemetry.status.state
            == "current_session_fresh"
        )
        assert client._runtime_failure_reason is None
        assert _ordering_violations(events.events) == []
    finally:
        primary.confirm_release.set()
        backup.confirm_release.set()
        if "client" in locals():
            await client.async_stop()
        for runtime in runtimes:
            runtime.async_on_disconnect(hass)
        if unregister_backup is not None:
            unregister_backup()
        await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("sequence", "callback_order"),
    [
        ("timeouts_then_loss", "scanner_first"),
        ("timeouts_then_loss", "client_first"),
        ("loss_then_timeouts", "scanner_first"),
        ("loss_then_timeouts", "client_first"),
        ("timeouts_without_loss", "scanner_first"),
    ],
)
@pytest.mark.asyncio
async def test_real_esphome_single_returning_proxy_recovers_release_orderings(
    hass: HomeAssistant,
    enable_bluetooth: None,
    real_esphome_modules: Any,
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    notification_builder: Any,
    sequence: str,
    callback_order: str,
) -> None:
    """Real HA must recover through its sole proxy after uncertain BLE release."""
    del enable_bluetooth
    from bleak_esphome.backend import client as esphome_client_module

    events = EventLog()
    proxy = ReturningProxyAPI(
        "primary",
        events,
        "proxy_silent",
        loss_during_release=False,
        status_frame=status_frame,
    )
    callbacks = OrderedCallbacks()
    runtime, unregister, scanner, info = _register_proxy(
        hass, real_esphome_modules, proxy, "primary", callbacks
    )
    original_disconnect = connection_module._disconnect_transport

    async def traced_disconnect(*args: Any, **kwargs: Any) -> Any:
        token = _DISCONNECT_CALLER.set("integration")
        try:
            result = await original_disconnect(*args, **kwargs)
        finally:
            _DISCONNECT_CALLER.reset(token)
        _cancelled, error = result
        if error is not None:
            events.record(Event("transport_release_error", error=type(error).__name__))
        return result

    monkeypatch.setattr(connection_module, "_disconnect_transport", traced_disconnect)
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.12)
    # Keep backend slot settling below the integration write deadline so the
    # synthetic proxy's unconfirmed response exercises the same ordering.
    monkeypatch.setattr(esphome_client_module, "DISCONNECT_TIMEOUT", 0.05)

    client: AllpowersBLEClient | None = None
    try:
        await _emit_advertisement(proxy, -30)
        await hass.async_block_till_done()
        client = AllpowersBLEClient(
            hass=hass,
            address=ADDRESS,
            advertised_name="ALLPOWERS R600",
            device_identity="ALLPOWERS R600",
            options=ConnectionOptions(reconnect_max_delay=0.1),
        )
        await client.async_start()
        await client.async_wait_ready(4)
        assert _event_count(events, "connection_opened") == 1
        wrapper = client._client
        assert wrapper is not None
        backend = cast(Any, wrapper._backend)
        initial_generation = client._active_session_generation
        connection_task = client._connection_task
        assert initial_generation is not None
        assert connection_task is not None
        client.set_update_callback(events.changed.set)

        backend_disconnect = type(backend).disconnect

        async def traced_backend_disconnect(
            actual_backend: Any, *args: Any, **kwargs: Any
        ) -> Any:
            try:
                return await backend_disconnect(actual_backend, *args, **kwargs)
            except BaseException as ex:
                events.record(
                    Event("esphome_disconnect_error", error=type(ex).__name__)
                )
                raise

        monkeypatch.setattr(type(backend), "disconnect", traced_backend_disconnect)
        ordered = (
            [unregister, backend._async_esp_disconnected]
            if callback_order == "scanner_first"
            else [backend._async_esp_disconnected, unregister]
        )
        callbacks.set_order(ordered)

        if sequence != "loss_then_timeouts":
            client._request_disconnect(initial_generation)

            def observed_timeouts() -> bool:
                return (
                    _event_count(events, "transport_release_error", "TimeoutError") >= 2
                    and _event_count(events, "disconnect_request") >= 3
                )

            await _wait_for_protected_release_fact(
                client, events, wrapper, observed_timeouts
            )
            assert runtime.available is True
            from habluetooth import get_manager

            assert scanner in get_manager().async_current_scanners()

        if sequence == "timeouts_then_loss":
            events.record(Event("proxy_loss", proxy="primary"))
            runtime.async_on_disconnect(hass)
            proxy.set_release_state("disconnected")
            await _wait_for_protected_release_fact(
                client,
                events,
                wrapper,
                lambda: (
                    _event_count(events, "esphome_disconnect_error", "BleakError") >= 1
                ),
            )
            assert _event_count(events, "esphome_disconnect_error", "BleakError") >= 1
            assert _event_count(events, "connection_opened") == 1
            proxy.set_release_state("respond_unconfirmed")
            runtime.async_on_connect(hass, info, proxy.api_version)
            _runtime, _unregister_again, returned_scanner, _info = _register_proxy(
                hass,
                real_esphome_modules,
                proxy,
                "primary",
                runtime=runtime,
                info=info,
            )
            await _emit_advertisement(proxy, -25)
            await hass.async_block_till_done()
            assert returned_scanner is not scanner

            await _wait_for_protected_release_fact(
                client,
                events,
                wrapper,
                lambda: (
                    _event_count(events, "transport_release_error", "TimeoutError") >= 3
                ),
            )
            assert not any(event.kind == "release_confirmed" for event in events.events)
            proxy.set_release_state("confirmed")
            release_evidence = "release_confirmed"
        elif sequence == "loss_then_timeouts":
            proxy.set_release_state("disconnected")
            events.record(Event("proxy_loss", proxy="primary"))
            runtime.async_on_disconnect(hass)
            await events.wait_until(
                lambda: (
                    client._client is None or client._runtime_failure_reason is not None
                )
            )
            assert client._runtime_failure_reason is None
            assert client._client is None
            assert len(_connection_events(events)) == 1
            assert _event_count(events, "esphome_disconnect_error", "BleakError") == 1
            first_request = next(
                event for event in events.events if event.kind == "disconnect_request"
            )
            assert first_request.connected is False
            assert _event_count(events, "release_confirmed") == 0

            proxy.set_release_state("confirmed")
            runtime.async_on_connect(hass, info, proxy.api_version)
            _runtime, _unregister_again, _returned_scanner, _info = _register_proxy(
                hass,
                real_esphome_modules,
                proxy,
                "primary",
                runtime=runtime,
                info=info,
            )
            proxy.status_frame = _frame_with_battery(notification_builder, 41)
            await _emit_advertisement(proxy, -25)
            await hass.async_block_till_done()
            release_evidence = "proxy_loss"
        else:
            assert runtime.available is True
            assert scanner in get_manager().async_current_scanners()
            assert not any(event.kind == "proxy_loss" for event in events.events)
            proxy.set_release_state("respond_unconfirmed")
            proxy.status_frame = _frame_with_battery(notification_builder, 41)
            await _wait_for_protected_release_fact(
                client,
                events,
                wrapper,
                lambda: (
                    _event_count(events, "transport_release_error", "TimeoutError") >= 3
                ),
            )
            assert runtime.available is True
            assert scanner in get_manager().async_current_scanners()
            assert not any(event.kind == "proxy_loss" for event in events.events)
            assert _event_count(events, "release_confirmed") == 0
            proxy.set_release_state("confirmed")
            release_evidence = "release_confirmed"

        if sequence == "timeouts_then_loss":
            proxy.status_frame = _frame_with_battery(notification_builder, 41)
        await events.wait_until(
            lambda: (
                len(_connection_events(events)) >= 2
                or client._runtime_failure_reason is not None
            )
        )
        assert client._runtime_failure_reason is None
        await client.async_wait_ready(4)
        connections = _connection_events(events)
        assert len(connections) == 2
        assert [event.proxy for event in connections] == ["primary", "primary"]
        assert client._client is not None
        assert client._client is not wrapper
        assert client._connection_task is connection_task
        assert not connection_task.done()
        assert client._active_session_generation is not None
        assert client._active_session_generation > initial_generation
        assert (
            client.diagnostic_summary().telemetry.status.state
            == "current_session_fresh"
        )
        current_status = client.snapshot().status
        assert current_status is not None
        assert current_status.battery_percent == 41
        assert client._runtime_failure_reason is None
        assert _ordering_violations(events.events) == []
        second_connection_index = next(
            index
            for index, event in enumerate(events.events)
            if event is connections[1]
        )
        assert any(
            event.kind == release_evidence
            for event in events.events[:second_connection_index]
        )
    finally:
        proxy.set_release_state("confirmed")
        proxy.confirm_release.set()
        if client is not None:
            await client.async_stop()
        runtime.async_on_disconnect(hass)
        await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_detector_reports_manager_disconnect_and_early_reconnect(
    hass: HomeAssistant,
    enable_bluetooth: None,
    real_esphome_modules: Any,
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    """Negative control removes only ESPHome's client callback after connect."""
    del enable_bluetooth
    events = EventLog()
    primary = ProxyAPI(
        "primary",
        events,
        "api_error",
        loss_during_release=False,
        negative_control=True,
        status_frame=status_frame,
    )
    backup = ProxyAPI(
        "backup", events, "ok", loss_during_release=False, status_frame=status_frame
    )
    callbacks = OrderedCallbacks()
    runtimes = []
    unregister_backup = None

    async def traced_disconnect(
        owner: Any, client: BleakClient, timeout: float
    ) -> tuple[bool, BaseException | None]:
        token = _DISCONNECT_CALLER.set("integration")
        try:
            return await original_disconnect(owner, client, timeout)
        finally:
            _DISCONNECT_CALLER.reset(token)

    original_disconnect = connection_module._disconnect_transport
    monkeypatch.setattr(connection_module, "_disconnect_transport", traced_disconnect)
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.12)
    try:
        for index, (name, api) in enumerate((("primary", primary), ("backup", backup))):
            runtime, unregister, _scanner, _info = _register_proxy(
                hass,
                real_esphome_modules,
                api,
                name,
                callbacks if index == 0 else None,
            )
            runtimes.append(runtime)
            if name == "backup":
                unregister_backup = unregister

        await _emit_advertisement(primary, -30)
        await _emit_advertisement(backup, -75)
        await hass.async_block_till_done()
        client = AllpowersBLEClient(
            hass=hass,
            address=ADDRESS,
            advertised_name="ALLPOWERS R600",
            device_identity="ALLPOWERS R600",
            options=ConnectionOptions(reconnect_max_delay=0.1),
        )
        await client.async_start()
        await client.async_wait_ready(4)
        backend = (
            cast(Any, client._client._backend) if client._client is not None else None
        )
        assert backend is not None
        callbacks.discard(backend._async_esp_disconnected)
        events.record(Event("proxy_loss", proxy="primary"))
        runtimes[0].async_on_disconnect(hass)
        await events.wait_until(
            lambda: (
                len(
                    [
                        event
                        for event in events.events
                        if event.kind == "connection_opened"
                    ]
                )
                >= 2
            )
        )
        await client.async_wait_ready(4)
        connections = [
            event for event in events.events if event.kind == "connection_opened"
        ]
        assert len(connections) == 2
        assert connections[1].proxy == "backup"
        assert events.events[0].kind == "connection_opened"
        assert events.events[1].kind == "proxy_loss"
        violations = _ordering_violations(events.events)
        assert violations == [
            "foreign disconnect request",
            "second connection opened before release proof",
        ]
        first_request = next(
            event for event in events.events if event.kind == "disconnect_request"
        )
        assert first_request.connected is True
        assert first_request.caller == "other"
        assert not primary.confirm_release.is_set()
    finally:
        primary.confirm_release.set()
        backup.confirm_release.set()
        if "client" in locals():
            await client.async_stop()
        for runtime in runtimes:
            runtime.async_on_disconnect(hass)
        if unregister_backup is not None:
            unregister_backup()
        await hass.async_block_till_done()
