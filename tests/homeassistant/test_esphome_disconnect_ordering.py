"""Guard ESPHome disconnect callback ordering with real Home Assistant BLE."""

from __future__ import annotations

import asyncio
from typing import Any, cast

from bleak import BleakClient
import pytest
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client import (
    connection as connection_module,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests.helpers import ADDRESS

from tests.homeassistant._esphome_disconnect.support import (
    _DISCONNECT_CALLER,
    Event,
    EventLog,
    OrderedCallbacks,
    ProxyAPI,
    _emit_advertisement,
    _ordering_violations,
    _register_proxy,
    real_esphome_modules as real_esphome_modules,
)

pytestmark = pytest.mark.homeassistant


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
