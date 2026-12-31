"""Single-proxy ESPHome disconnect and recovery sequence tests."""

from __future__ import annotations

from typing import Any, cast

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
    ReturningProxyAPI,
    _connection_events,
    _emit_advertisement,
    _event_count,
    _frame_with_battery,
    _ordering_violations,
    _register_proxy,
    _wait_for_protected_release_fact,
    real_esphome_modules as real_esphome_modules,
)

pytestmark = pytest.mark.homeassistant


@pytest.mark.parametrize(
    ("sequence", "callback_order"),
    [
        ("timeouts_then_loss", "scanner_first"),
        ("timeouts_then_loss", "client_first"),
        ("loss_then_release_error", "scanner_first"),
        ("loss_then_release_error", "client_first"),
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
    # Keep the 0.05 s backend deadline under the 0.12 s write deadline, matching
    # production's 5 s disconnect deadline within the 10 s write deadline.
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

        if sequence != "loss_then_release_error":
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
            assert list(callbacks) == [unregister]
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
            proxy.set_release_state("silent")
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
        elif sequence == "loss_then_release_error":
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
            proxy.set_release_state("silent")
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
        assert client._runtime_failure_count == 0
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
