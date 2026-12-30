"""Real Home Assistant assertions for revocation during transport cleanup."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from custom_components.allpowers_ble import client as client_module, diagnostics
from custom_components.allpowers_ble.config_flow import AllpowersConfigFlow
from custom_components.allpowers_ble.const import CONF_DEVICE_NAME, DOMAIN
from tests._client_runtime.support import AutoStatusClient, _emit_fake_callback
from tests.helpers import ADDRESS
from tests.homeassistant._lifecycle.support import _make_entry

pytestmark = pytest.mark.homeassistant


def _entity_state(hass: HomeAssistant, entity_id: str) -> State:
    state = hass.states.get(entity_id)
    assert state is not None
    return state


@pytest.mark.asyncio
async def test_real_setup_expiration_revokes_second_session_before_cleanup(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    hass_ws_client: Any,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    """The second session's setup deadline revokes before its BLE release ends."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.device_client.setup as setup_module

    monkeypatch.setattr(setup_module, "RUNTIME_GATT_SETUP_TIMEOUT", 1.0)
    initial_write_started = asyncio.Event()
    release_initial_write = asyncio.Event()
    settings_received = asyncio.Event()
    session_invalidated = asyncio.Event()
    cleanup_started = asyncio.Event()
    release_cleanup = asyncio.Event()

    class StalledSetupClient(AutoStatusClient):
        async def start_notify(self, characteristic: object, callback: Any) -> None:
            await super().start_notify(characteristic, callback)
            _emit_fake_callback(self, settings_frame)
            settings_received.set()

        async def write_gatt_char(
            self, characteristic: object, data: bytes, *, response: bool
        ) -> None:
            await super().write_gatt_char(characteristic, data, response=response)
            if (
                data == client_module.encode_status_request()
                and self.status_requests == 1
            ):
                initial_write_started.set()
                await release_initial_write.wait()

        async def disconnect(self) -> None:
            cleanup_started.set()
            await release_cleanup.wait()
            await super().disconnect()

    initial = AutoStatusClient(status_frame)
    stalled = StalledSetupClient(status_frame)
    recovered = AutoStatusClient(status_frame)
    transports = iter((initial, stalled, recovered))

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        del args, kwargs
        return next(transports)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    entry = _make_entry(ADDRESS, title="R600")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = entry.runtime_data.client
    invalidated_revisions: list[str | None] = []
    emit_update = client._emit_update

    def observe_session_invalidation() -> None:
        if settings_received.is_set() and client.active_session_generation is None:
            invalidated_revisions.append(client.snapshot().session_hardware_version)
            session_invalidated.set()
        emit_update()

    monkeypatch.setattr(client, "_emit_update", observe_session_invalidation)
    ws = await hass_ws_client()
    request = {
        "type": "allpowers_ble/hil/capabilities",
        "entry_id": entry.entry_id,
    }
    registry = er.async_get(hass)
    connected_id = registry.async_get_entity_id(
        "binary_sensor", DOMAIN, f"{ADDRESS}_connected"
    )
    reconnect_task: asyncio.Task[Any] | None = None

    try:
        await hass.async_block_till_done()
        _emit_fake_callback(initial, settings_frame)
        (advertisement_callback, _) = bluetooth_callbacks[0]
        advertisement_callback(
            SimpleNamespace(name="ALLPOWERS R600", rssi=-50), object()
        )
        await hass.async_block_till_done()
        ac_id = registry.async_get_entity_id("switch", DOMAIN, f"{ADDRESS}_ac_output")
        eco_id = registry.async_get_entity_id("switch", DOMAIN, f"{ADDRESS}_eco_mode")
        assert connected_id is not None and ac_id is not None and eco_id is not None
        assert _entity_state(hass, connected_id).state == "on"
        assert _entity_state(hass, ac_id).state != "unavailable"
        assert _entity_state(hass, eco_id).state != "unavailable"
        reconnect_task = hass.async_create_task(
            client.async_reconnect("Test setup expiration")
        )
        await asyncio.wait_for(settings_received.wait(), timeout=3)
        await asyncio.wait_for(initial_write_started.wait(), timeout=3)
        assert client.snapshot().session_hardware_version == "0.3"
        await asyncio.wait_for(session_invalidated.wait(), timeout=3)
        assert invalidated_revisions == [None]
        await asyncio.wait_for(cleanup_started.wait(), timeout=3)
        assert client.active_session_generation is None
        assert client.snapshot().session_hardware_version is None
        assert _entity_state(hass, connected_id).state == "off"
        assert _entity_state(hass, ac_id).state == "unavailable"
        assert _entity_state(hass, eco_id).state == "unavailable"
        await ws.send_json_auto_id(request)
        expired = (await ws.receive_json())["result"]
        assert expired["connected"] is False
        assert expired["session_generation"] is None
        assert expired["hardware_revision"] is None
        assert expired["output_states"] == {
            "ac_output": None,
            "dc_output": None,
            "light_output": None,
        }
        assert all(
            not feature["runtime_ready"] for feature in expired["features"].values()
        )
        summary = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
        assert summary["runtime"]["telemetry"]["status"]["state"] == "historical"
        assert summary["runtime"]["telemetry"]["settings"]["state"] == "historical"
        assert summary["runtime"]["recovery"]["transport_retained"] is True

        release_initial_write.set()
        release_cleanup.set()
        await asyncio.wait_for(recovered.notify_started.wait(), timeout=3)
        await asyncio.wait_for(client._ready_event.wait(), timeout=3)
        _emit_fake_callback(recovered, settings_frame)
        await hass.async_block_till_done()
        assert _entity_state(hass, connected_id).state == "on"
        assert _entity_state(hass, ac_id).state != "unavailable"
        assert _entity_state(hass, eco_id).state != "unavailable"
        await ws.send_json_auto_id(request)
        restored = (await ws.receive_json())["result"]
        assert restored["connected"] is True
        assert restored["session_generation"] == 3
        assert restored["features"]["ac_output"]["runtime_ready"] is True
        summary = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
        assert (
            summary["runtime"]["telemetry"]["status"]["state"]
            == "current_session_fresh"
        )
        assert (
            summary["runtime"]["telemetry"]["settings"]["state"]
            == "current_session_fresh"
        )
        assert summary["runtime"]["recovery"]["transport_retained"] is False
    finally:
        release_initial_write.set()
        release_cleanup.set()
        if reconnect_task is not None:
            await reconnect_task
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.parametrize("trigger", ("unsolicited", "manual", "watchdog"))
async def test_real_entities_and_capabilities_revoke_while_release_is_blocked(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    hass_ws_client: Any,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    status_frame: bytes,
    settings_frame: bytes,
    trigger: str,
) -> None:
    """All HA runtime surfaces revoke before a blocked old GATT release ends."""
    del enable_custom_integrations
    cleanup_started = asyncio.Event()
    release_cleanup = asyncio.Event()
    manual_task: asyncio.Task[Any] | None = None
    establish_calls = 0

    class BlockedCleanupClient(AutoStatusClient):
        async def disconnect(self) -> None:
            cleanup_started.set()
            await release_cleanup.wait()
            await super().disconnect()

    first = BlockedCleanupClient(status_frame)
    replacement = AutoStatusClient(status_frame)
    transports = iter((first, replacement))
    disconnected_callbacks: list[Any] = []

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        nonlocal establish_calls
        del args
        establish_calls += 1
        callback = kwargs.get("disconnected_callback")
        if callback is not None:
            disconnected_callbacks.append(callback)
        return next(transports)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    entry = _make_entry(ADDRESS, title="R600")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = entry.runtime_data.client
    ws = await hass_ws_client()
    request = {
        "type": "allpowers_ble/hil/capabilities",
        "entry_id": entry.entry_id,
    }
    entity_registry = er.async_get(hass)

    try:
        await hass.async_block_till_done()
        _emit_fake_callback(first, settings_frame)
        (advertisement_callback, _) = bluetooth_callbacks[0]
        advertisement_callback(
            SimpleNamespace(name="ALLPOWERS R600", rssi=-50), object()
        )
        await hass.async_block_till_done()
        connected_id = entity_registry.async_get_entity_id(
            "binary_sensor", DOMAIN, f"{ADDRESS}_connected"
        )
        ac_id = entity_registry.async_get_entity_id(
            "switch", DOMAIN, f"{ADDRESS}_ac_output"
        )
        eco_id = entity_registry.async_get_entity_id(
            "switch", DOMAIN, f"{ADDRESS}_eco_mode"
        )
        assert connected_id is not None and ac_id is not None and eco_id is not None
        assert _entity_state(hass, connected_id).state == "on"
        assert _entity_state(hass, ac_id).state == "on"
        assert _entity_state(hass, eco_id).state in {"on", "off"}
        await ws.send_json_auto_id(request)
        active = (await ws.receive_json())["result"]
        assert active["connected"] is True
        assert active["session_generation"] == 1
        assert active["features"]["ac_output"]["runtime_ready"] is True
        active_summary = await diagnostics.async_get_config_entry_diagnostics(
            hass, entry
        )
        assert active_summary["runtime"]["session"]["generation"] == 1
        assert (
            active_summary["runtime"]["telemetry"]["status"]["state"]
            == "current_session_fresh"
        )
        assert (
            active_summary["runtime"]["telemetry"]["settings"]["state"]
            == "current_session_fresh"
        )
        assert active_summary["runtime"]["recovery"]["transport_retained"] is False
        assert AllpowersConfigFlow._can_reuse_active_reconfigure_session(
            cast(AllpowersConfigFlow, None),
            entry,
            ADDRESS,
        )

        if trigger == "unsolicited":
            _emit_fake_callback(first, status_frame)
            first.is_connected = False
            assert disconnected_callbacks
            disconnected_callbacks[0](first)
        elif trigger == "manual":
            reconnect_id = entity_registry.async_get_entity_id(
                "button", DOMAIN, f"{ADDRESS}_reconnect"
            )
            assert reconnect_id is not None
            manual_task = hass.async_create_task(
                hass.services.async_call(
                    "button", "press", {"entity_id": reconnect_id}, blocking=True
                )
            )
            await asyncio.wait_for(cleanup_started.wait(), timeout=3)
            assert not manual_task.done()
        else:
            client._last_packet_monotonic = client._loop_time() - 10_000
            client._wake_maintenance_loop()

        await asyncio.wait_for(cleanup_started.wait(), timeout=3)
        if trigger != "manual":
            await hass.async_block_till_done()
        await ws.send_json_auto_id(request)
        revoked = (await ws.receive_json())["result"]
        assert _entity_state(hass, connected_id).state == "off"
        assert _entity_state(hass, ac_id).state == "unavailable"
        assert _entity_state(hass, eco_id).state == "unavailable"
        assert revoked["connected"] is False
        assert revoked["status_fresh"] is False
        assert revoked["settings_fresh"] is False
        assert revoked["session_generation"] is None
        assert revoked["hardware_revision"] is None
        assert revoked["output_states"] == {
            "ac_output": None,
            "dc_output": None,
            "light_output": None,
        }
        assert all(
            not feature["runtime_ready"] for feature in revoked["features"].values()
        )
        snapshot = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
        assert snapshot["runtime"]["telemetry"]["status"]["state"] == "historical"
        assert snapshot["runtime"]["telemetry"]["settings"]["state"] == "historical"
        assert snapshot["runtime"]["recovery"]["transport_retained"] is True
        assert not AllpowersConfigFlow._can_reuse_active_reconfigure_session(
            cast(AllpowersConfigFlow, None),
            entry,
            ADDRESS,
        )
        if trigger == "unsolicited":
            import custom_components.allpowers_ble.config_flow as flow_module

            async def no_scan(_hass: HomeAssistant) -> None:
                return None

            monkeypatch.setattr(
                flow_module.bluetooth, "async_request_active_scan", no_scan
            )
            monkeypatch.setattr(
                flow_module.bluetooth,
                "async_discovered_service_info",
                lambda _hass, connectable: [],
            )
            flow = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
            )
            flow = await hass.config_entries.flow.async_configure(
                flow["flow_id"],
                {CONF_ADDRESS: ADDRESS, CONF_DEVICE_NAME: "R600"},
            )
            assert flow["type"] == "form"
            assert flow["errors"] is not None
            assert flow["errors"]["base"] == "cannot_connect"
            assert establish_calls == 1
            assert entry.data[CONF_ADDRESS] == ADDRESS
            assert entry.title == "R600"
        assert first.disconnect_calls == 0
        assert replacement.notify_started.is_set() is False

        release_cleanup.set()
        await asyncio.wait_for(replacement.notify_started.wait(), timeout=3)
        await asyncio.wait_for(client._ready_event.wait(), timeout=3)
        _emit_fake_callback(replacement, status_frame)
        _emit_fake_callback(replacement, settings_frame)
        await hass.async_block_till_done()
        assert _entity_state(hass, connected_id).state == "on"
        assert _entity_state(hass, ac_id).state != "unavailable"
        assert _entity_state(hass, eco_id).state != "unavailable"
        assert AllpowersConfigFlow._can_reuse_active_reconfigure_session(
            cast(AllpowersConfigFlow, None), entry, ADDRESS
        )
        await ws.send_json_auto_id(request)
        recovered = (await ws.receive_json())["result"]
        assert recovered["connected"] is True
        assert recovered["session_generation"] == 2
        assert recovered["features"]["ac_output"]["runtime_ready"] is True
        snapshot = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
        assert snapshot["runtime"]["session"]["generation"] == 2
        assert (
            snapshot["runtime"]["telemetry"]["status"]["state"]
            == "current_session_fresh"
        )
        assert (
            snapshot["runtime"]["telemetry"]["settings"]["state"]
            == "current_session_fresh"
        )
        assert snapshot["runtime"]["recovery"]["transport_retained"] is False
    finally:
        release_cleanup.set()
        if manual_task is not None:
            await manual_task
        if client.is_connected:
            await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_real_capabilities_keep_one_session_view_after_status_expires(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    hass_ws_client: Any,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    """Real HA WebSocket reports stale values as unknown for the same session."""
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.coordinator as coordinator_module

    clock = {"now": 100.0}
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: clock["now"])
    transport = AutoStatusClient(status_frame)

    async def establish(*args: Any, **kwargs: Any) -> AutoStatusClient:
        del args, kwargs
        return transport

    monkeypatch.setattr(client_module, "establish_connection", establish)
    entry = _make_entry(ADDRESS, title="R600")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = entry.runtime_data.client
    ws = await hass_ws_client()
    request = {
        "type": "allpowers_ble/hil/capabilities",
        "entry_id": entry.entry_id,
    }

    try:
        await hass.async_block_till_done()
        monkeypatch.setattr(client, "_loop_time", lambda: clock["now"])
        _emit_fake_callback(transport, status_frame)
        _emit_fake_callback(transport, settings_frame)
        await hass.async_block_till_done()

        await ws.send_json_auto_id(request)
        fresh = (await ws.receive_json())["result"]
        assert fresh["connected"] is True
        assert fresh["status_fresh"] is True
        assert fresh["features"]["ac_output"]["runtime_ready"] is True
        generation = fresh["session_generation"]

        clock["now"] += client.options.stale_timeout + 1
        assert clock["now"] < 100.0 + client.options.watchdog_timeout
        await ws.send_json_auto_id(request)
        stale = (await ws.receive_json())["result"]
        assert stale["connected"] is True
        assert stale["session_generation"] == generation
        assert stale["status_fresh"] is False
        assert stale["output_states"] == {
            "ac_output": None,
            "dc_output": None,
            "light_output": None,
        }
        assert stale["features"]["ac_output"]["runtime_ready"] is False
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
