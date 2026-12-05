"""Runtime GATT initialization timeout and readiness regressions."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.client_observer import ClientObserver
from custom_components.allpowers_ble.options import ConnectionOptions

from tests.ha_stubs import FakeCharacteristic, FakeClient, FakeDevice
from tests.helpers import FakeHass, settings


class Services:
    """Minimal service-owned GATT characteristics for runtime setup tests."""

    def __init__(self) -> None:
        self.notify = FakeCharacteristic(("notify",))
        self.write = FakeCharacteristic(("write-without-response",))
        self.required_service = SimpleNamespace(
            get_characteristic=self._get_characteristic
        )

    def _get_characteristic(self, uuid: str) -> object | None:
        return {
            client_module.NOTIFY_UUID: self.notify,
            client_module.WRITE_UUID: self.write,
        }.get(uuid)

    def get_service(self, uuid: str) -> object | None:
        if uuid == client_module.SERVICE_UUID:
            return self.required_service
        return None


def make_client() -> AllpowersBLEClient:
    """Build a production client with the fast Home Assistant test stubs."""
    client = AllpowersBLEClient(
        hass=FakeHass(),  # type: ignore[arg-type]
        address="00:11:22:33:44:55",
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    client._settings = settings()
    return client


@pytest.mark.asyncio
async def test_runtime_setup_deadline_cleans_up_stalled_notification_subscription(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A blocked StartNotify is timed out and its published client is released."""
    client = make_client()
    observer = Mock(spec=ClientObserver)
    client.attach_observer(observer)
    notify_entered = asyncio.Event()

    class StalledNotifyClient(FakeClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            del characteristic, callback
            notify_entered.set()
            await asyncio.Event().wait()

    fake = StalledNotifyClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> StalledNotifyClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client_module, "RUNTIME_GATT_SETUP_TIMEOUT", 0.01)

    with pytest.raises(TimeoutError):
        await client._connect_once()

    assert notify_entered.is_set()
    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    assert fake.writes == []
    assert client._client is None
    assert client._active_session_generation is None
    assert not client.snapshot().connected
    observer.connection.assert_any_call(
        "connect_failed",
        1,
        stage="notification_subscription",
        error_type="TimeoutError",
    )


@pytest.mark.asyncio
async def test_runtime_setup_deadline_bounds_operation_lock_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connection obtained while teardown owns the lock is not published late."""
    client = make_client()
    observer = Mock(spec=ClientObserver)
    client.attach_observer(observer)
    established = asyncio.Event()
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        established.set()
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client_module, "RUNTIME_GATT_SETUP_TIMEOUT", 0.01)

    async with client._operation_lock:
        setup = asyncio.create_task(client._connect_once())
        await established.wait()
        with pytest.raises(TimeoutError):
            await setup

    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    assert fake.writes == []
    assert client._client is None
    assert client._active_session_generation is None
    assert client.snapshot().last_error == "TimeoutError: operation_lock"
    observer.connection.assert_any_call(
        "connect_failed",
        1,
        stage="operation_lock",
        error_type="TimeoutError",
    )


@pytest.mark.asyncio
async def test_runtime_initial_status_write_timeout_reports_its_stage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The existing write bound cleans up a blocked initial status request."""
    client = make_client()
    observer = Mock(spec=ClientObserver)
    client.attach_observer(observer)
    write_entered = asyncio.Event()

    class StalledWriteClient(FakeClient):
        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            del characteristic, data, response
            write_entered.set()
            await asyncio.Event().wait()

    fake = StalledWriteClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> StalledWriteClient:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)

    with pytest.raises(TimeoutError):
        await client._connect_once()

    assert write_entered.is_set()
    assert fake.disconnect_calls == 1
    assert not fake.is_connected
    assert client._active_session_generation is None
    assert not client.snapshot().connected
    observer.connection.assert_any_call(
        "connect_failed",
        1,
        stage="initial_status_request",
        error_type="TimeoutError",
    )


@pytest.mark.asyncio
async def test_runtime_waits_for_current_session_status_only_within_readiness_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A subscribed session without valid status stays unready and times out."""
    client = make_client()
    observer = Mock(spec=ClientObserver)
    client.attach_observer(observer)
    connected = asyncio.Event()
    fake = FakeClient()
    fake.services = Services()

    async def establish(*args: Any, **kwargs: Any) -> FakeClient:
        del args, kwargs
        return fake

    def on_update() -> None:
        if client.snapshot().connected:
            connected.set()

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(client, "_fresh_ble_device", lambda: FakeDevice())
    client.set_update_callback(on_update)

    await client.async_start()
    await connected.wait()
    with pytest.raises(TimeoutError):
        await client.async_wait_ready(0.01)

    assert not client._ready_event.is_set()
    assert client._status_monotonic is None
    assert fake.writes == [client_module.encode_status_request()]
    observer.connection.assert_any_call(
        "connect_failed",
        1,
        stage="first_telemetry",
        error_type="TimeoutError",
    )
    await client.async_stop()
    assert fake.disconnect_calls == 1
    assert not fake.is_connected
