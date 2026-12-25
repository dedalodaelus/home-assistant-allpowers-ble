"""Connection-loop, maintenance, probing, and lifecycle tests."""

from __future__ import annotations

import asyncio
from time import monotonic
from types import SimpleNamespace
from collections.abc import Callable, Sequence
from typing import Any, cast

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import (
    AllpowersBLEClient,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.hil.write import GrantStore

from tests.ha_stubs import (
    FakeCharacteristic,
    FakeClient,
    FakeDevice,
)
from tests.helpers import FakeHass, settings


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


class IterationStop:
    """Event-like object that permits a fixed number of maintenance iterations."""

    def __init__(self, iterations: int = 1) -> None:
        self.iterations = iterations
        self.count = 0

    def is_set(self) -> bool:
        return self.count >= self.iterations

    async def wait(self) -> None:
        self.count += 1
        raise TimeoutError

    def set(self) -> None:
        self.count = self.iterations

    def clear(self) -> None:
        self.count = 0


def make_client(
    options: ConnectionOptions | None = None,
    *,
    name: str = "ALLPOWERS R600",
) -> AllpowersBLEClient:
    client = AllpowersBLEClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="aa:bb:cc:dd:ee:ff",
        advertised_name=name,
        device_identity=name,
        options=options or ConnectionOptions(),
    )
    client._settings = settings()
    return client


def connect_fake(
    client: AllpowersBLEClient, fake: FakeClient | None = None
) -> FakeClient:
    fake = fake or FakeClient()
    client._client = cast(BleakClient, fake)
    client._write_characteristic = cast(BleakGATTCharacteristic, FakeCharacteristic())
    client._connected = True
    client._active_session_generation = 1
    client._disconnect_event.clear()
    client._settings = settings()
    client._connected_monotonic = monotonic()
    return fake


def _emit_fake_notification(client: AllpowersBLEClient, payload: bytes) -> None:
    client._notification_handler(
        cast(BleakGATTCharacteristic, FakeCharacteristic()), bytearray(payload)
    )


def _fake_transport_is_connected(transport: FakeClient) -> bool:
    return bool(transport.is_connected)


def _runtime_is_connected(client: AllpowersBLEClient) -> bool:
    return bool(client.snapshot().connected)


def _runtime_failure_is_present(client: AllpowersBLEClient) -> bool:
    return client.runtime_failure_reason is not None


def _runtime_failure_reason(client: AllpowersBLEClient) -> str | None:
    return client.runtime_failure_reason


def _runtime_owned_tasks_are_clear(client: AllpowersBLEClient) -> bool:
    return all(
        task is None
        for task in (
            client._connection_task,
            client._maintenance_task,
            client._refresh_task,
        )
    )


def _runtime_owns_transport(client: AllpowersBLEClient, transport: FakeClient) -> bool:
    return client._client is transport


def _pending_output_transaction_is_clear(client: AllpowersBLEClient) -> bool:
    return client._pending_output_transaction is None


def _pending_settings_transaction_is_clear(client: AllpowersBLEClient) -> bool:
    return client._pending_settings_transaction is None


def _pending_settings_transaction_is_present(client: AllpowersBLEClient) -> bool:
    return client._pending_settings_transaction is not None


def _settings_blocked_version_is_clear(client: AllpowersBLEClient) -> bool:
    return client._settings_blocked_until_version is None


def _settings_timestamp_is_missing(client: AllpowersBLEClient) -> bool:
    return client._settings_monotonic is None


def _runtime_status_battery_percentage(client: AllpowersBLEClient) -> int | None:
    current_status = client._status
    return None if current_status is None else current_status.battery_percent


def _runtime_status_is_present(client: AllpowersBLEClient) -> bool:
    return client._status is not None


def _runtime_ready_is_set(client: AllpowersBLEClient) -> bool:
    return client._ready_event.is_set()


def _last_wait_is_positive(waits: Sequence[float | None]) -> bool:
    last_wait = waits[-1]
    return last_wait is not None and last_wait > 0


def _fresh_device_matches(client: AllpowersBLEClient, device: object) -> bool:
    return client._fresh_ble_device() is device


def _keepalive_is_pending(client: AllpowersBLEClient) -> bool:
    return bool(client._initial_settings_keepalive_pending)


def _keepalive_retry_deadline_is_clear(client: AllpowersBLEClient) -> bool:
    return client._settings_keepalive_retry_not_before_monotonic is None


def _status_poll_retry_deadline_is_clear(client: AllpowersBLEClient) -> bool:
    return client._status_poll_retry_not_before_monotonic is None


def _session_notification_count(client: AllpowersBLEClient) -> int | None:
    return client.session_status_notification_count


def _grant_is_present(grants: GrantStore, token: str) -> bool:
    return token in grants.grants


def _set_client_transport(client: AllpowersBLEClient, transport: FakeClient) -> None:
    client._client = cast(BleakClient, transport)


def _set_device_identity(client: AllpowersBLEClient, identity: str | None) -> None:
    client.__dict__["_device_identity"] = identity


def _make_fake_notification_handler(
    client: AllpowersBLEClient, generation: int, transport: FakeClient
) -> Callable[[BleakGATTCharacteristic, bytearray], None]:
    return client._make_notification_handler(generation, cast(BleakClient, transport))


def _make_fake_disconnected_callback(
    client: AllpowersBLEClient, generation: int
) -> Callable[[FakeClient], None]:
    callback = client._make_disconnected_callback(generation)
    return lambda transport: callback(cast(BleakClient, transport))


def _emit_fake_disconnect(client: AllpowersBLEClient, transport: FakeClient) -> None:
    client._disconnected_callback(cast(BleakClient, transport))


def _encode_current_settings_control(client: AllpowersBLEClient) -> bytes:
    current_settings = client._settings
    if current_settings is None:
        raise AssertionError("current session settings are unavailable")
    return client_module.encode_settings_control(current_settings)


def _disconnect_fake_transport(client: AllpowersBLEClient) -> None:
    transport = cast(FakeClient | None, client._client)
    if transport is not None:
        transport.is_connected = False


def fake_notification_characteristic() -> BleakGATTCharacteristic:
    """Cast a fake characteristic at the notification injection boundary."""
    return cast(BleakGATTCharacteristic, FakeCharacteristic())


def _emit_fake_callback(transport: Any, payload: bytes) -> None:
    callback = transport.notification_callback
    if callback is None:
        raise AssertionError("fake notification callback was not registered")
    callback(FakeCharacteristic(), bytearray(payload))


async def connect_client_with_fake_transport(
    client: AllpowersBLEClient,
    fake: FakeClient,
    monkeypatch: pytest.MonkeyPatch,
    clock: list[float],
) -> None:
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client, "_loop_time", lambda: clock[0])
    await client._connect_once()
    assert fake.notification_callback is not None


class AutoStatusClient(FakeClient):
    """GATT fake that emits status only after an observed status request."""

    def __init__(
        self,
        status_frame: bytes,
        *,
        fail_maintenance_requests: int = 0,
        maintenance_failure: type[Exception] = RuntimeError,
        disconnect_failures: int = 0,
    ) -> None:
        super().__init__()
        self.services = Services()
        self.status_frame = status_frame
        self.fail_maintenance_requests = fail_maintenance_requests
        self.maintenance_failure = maintenance_failure
        self.disconnect_failures = disconnect_failures
        self.status_requests = 0
        self.write_attempts: list[bytes] = []
        self.notify_started = asyncio.Event()
        self.maintenance_failed = asyncio.Event()
        self.maintenance_status_received = asyncio.Event()

    async def start_notify(
        self,
        characteristic: object,
        callback: Any,
    ) -> None:
        await super().start_notify(characteristic, callback)
        self.notify_started.set()

    async def write_gatt_char(
        self,
        characteristic: object,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        self.write_attempts.append(bytes(data))
        await super().write_gatt_char(
            characteristic,
            data,
            response=response,
        )
        if data != client_module.encode_status_request():
            return
        self.status_requests += 1
        if self.status_requests >= 2 and self.fail_maintenance_requests:
            self.fail_maintenance_requests -= 1
            self.maintenance_failed.set()
            raise self.maintenance_failure("injected maintenance transport failure")
        if self.status_requests >= 2:
            self.maintenance_status_received.set()
        assert self.notification_callback is not None
        self.notification_callback(
            FakeCharacteristic(),
            bytearray(self.status_frame),
        )

    async def disconnect(self) -> None:
        if self.disconnect_failures:
            self.disconnect_failures -= 1
            self.disconnect_calls += 1
            raise RuntimeError("injected disconnect failure")
        await super().disconnect()
