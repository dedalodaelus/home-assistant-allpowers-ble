"""Real Home Assistant lifecycle tests: entities."""

from __future__ import annotations
import asyncio
from dataclasses import replace
from collections.abc import Callable
from time import monotonic
from typing import Any, cast

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from custom_components.allpowers_ble.const import DOMAIN
from tests.helpers import settings, snapshot, status
from tests.ha_stubs import FakeCharacteristic
from tests.ha_stubs import FakeClient
from custom_components.allpowers_ble.client import AllpowersBLEClient
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests.homeassistant._lifecycle.support import (
    StatefulFakeClient,
    _make_entry,
    _keys_for_address,
    _count_unique_id,
)

pytestmark = pytest.mark.homeassistant


@pytest.mark.asyncio
async def test_command_errors_surface_via_real_service_call(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Writable entity commands should raise translated Home Assistant errors."""
    del enable_custom_integrations
    del bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)

    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 AABB")
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    client = StatefulFakeClient.instances[-1]
    client.errors["set_ac"] = TimeoutError("synthetic timeout")

    entity_id = er.async_get(hass).async_get_entity_id(
        "switch",
        DOMAIN,
        "AA:BB:CC:DD:EE:FF_ac_output",
    )
    assert entity_id is not None

    with pytest.raises(HomeAssistantError) as error:
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": entity_id},
            blocking=True,
        )

    assert getattr(error.value, "translation_domain", None) == DOMAIN
    assert getattr(error.value, "translation_key", None) == "command_timeout"


@pytest.mark.asyncio
async def test_real_setup_waits_for_current_session_readiness(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    status_frame: bytes,
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    """Setup rechecks live GATT readiness after cleanup of an A disconnect."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.device_client.supervision as supervision

    real_client_type = client_module.AllpowersBLEClient
    clients: list[AllpowersBLEClient] = []
    recovery_tasks: list[asyncio.Task[None]] = []
    readiness_wait_started = asyncio.Event()
    first_waiter_started = asyncio.Event()
    second_waiter_started = asyncio.Event()
    cleanup_started = asyncio.Event()
    release_cleanup = asyncio.Event()
    release_session_b = asyncio.Event()
    original_wait = asyncio.wait
    original_gather = asyncio.gather
    waiter_calls = 0

    async def observed_wait(*args: Any, **kwargs: Any) -> Any:
        nonlocal waiter_calls
        waiters = args[0]
        if {task.get_name() for task in waiters} == {
            "allpowers-readiness-change",
            "allpowers-readiness-terminal",
            "allpowers-readiness-stop",
        }:
            waiter_calls += 1
            if waiter_calls == 1:
                first_waiter_started.set()
            elif waiter_calls == 2:
                second_waiter_started.set()
        return await original_wait(*args, **kwargs)

    async def gated_gather(
        *tasks: asyncio.Future[Any], return_exceptions: bool = False
    ) -> list[Any]:
        if {cast(asyncio.Task[Any], task).get_name() for task in tasks} == {
            "allpowers-readiness-change",
            "allpowers-readiness-terminal",
            "allpowers-readiness-stop",
        }:
            cleanup_started.set()
            await release_cleanup.wait()
        return await original_gather(*tasks, return_exceptions=return_exceptions)

    monkeypatch.setattr(supervision.asyncio, "wait", observed_wait)
    monkeypatch.setattr(supervision.asyncio, "gather", gated_gather)

    def create_client(**kwargs: Any) -> AllpowersBLEClient:
        client = real_client_type(**kwargs)
        transport_a = FakeClient()
        transport_b = FakeClient()

        async def start_with_gatt_session_a() -> None:
            client._loop = asyncio.get_running_loop()
            generation_a = client._activate_session_generation()
            client._client = cast(BleakClient, transport_a)
            client._connected = True
            client._disconnect_event.clear()
            notify_a = client._make_notification_handler(
                generation_a, cast(BleakClient, transport_a)
            )

            async def deliver_a_and_disconnect_during_cleanup() -> None:
                await readiness_wait_started.wait()
                notify_a(
                    cast(BleakGATTCharacteristic, FakeCharacteristic()),
                    bytearray(status_frame),
                )
                await cleanup_started.wait()
                disconnect_a = client._make_disconnected_callback(generation_a)
                disconnect_a(cast(BleakClient, transport_a))
                await asyncio.sleep(0)
                release_cleanup.set()
                await second_waiter_started.wait()
                await release_session_b.wait()

                generation_b = client._activate_session_generation()
                client._disconnect_event.clear()
                client._client = cast(BleakClient, transport_b)
                client._connected = True
                notify_b = client._make_notification_handler(
                    generation_b, cast(BleakClient, transport_b)
                )
                notify_b(
                    cast(BleakGATTCharacteristic, FakeCharacteristic()),
                    bytearray(
                        notification_builder(
                            0x01,
                            bytes((0x13, 62, 0x01, 0x2C, 0, 0x96, 0, 0x78)),
                        )
                    ),
                )

            recovery_tasks.append(
                asyncio.create_task(
                    deliver_a_and_disconnect_during_cleanup(),
                    name="test-session-readiness-recovery",
                )
            )

        original_wait_ready = client.async_wait_ready

        async def observed_wait_ready(timeout: float) -> None:
            readiness_wait_started.set()
            await original_wait_ready(timeout)

        monkeypatch.setattr(client, "async_start", start_with_gatt_session_a)
        monkeypatch.setattr(client, "async_wait_ready", observed_wait_ready)
        clients.append(client)
        return client

    monkeypatch.setattr(client_module, "AllpowersBLEClient", create_client)
    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(address, title="ALLPOWERS R600 AABB")
    entry.add_to_hass(hass)
    setup_task = hass.async_create_background_task(
        hass.config_entries.async_setup(entry.entry_id),
        "wait for current ALLPOWERS session readiness",
    )
    try:
        await asyncio.wait_for(first_waiter_started.wait(), timeout=0.5)
        await asyncio.wait_for(cleanup_started.wait(), timeout=0.5)
        await asyncio.wait_for(second_waiter_started.wait(), timeout=0.5)
        assert not setup_task.done()
        assert clients[0]._active_session_generation == 1
        assert clients[0]._ready_event.is_set()
        assert clients[0]._disconnect_event.is_set()
        entity_id = er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"{address}_battery"
        )
        assert entity_id is None

        release_session_b.set()
        assert await asyncio.wait_for(setup_task, timeout=2.0)
        await hass.async_block_till_done()

        client = entry.runtime_data.client
        assert client._active_session_generation == 2
        assert client._connected
        assert client._ready_event.is_set()
        entity_id = er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"{address}_battery"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None and state.state == "62"
    finally:
        release_session_b.set()
        release_cleanup.set()
        second_waiter_started.set()
        if recovery_tasks:
            await asyncio.wait_for(
                asyncio.gather(*recovery_tasks, return_exceptions=True), timeout=1.0
            )
        if not setup_task.done():
            setup_task.cancel()
            await asyncio.gather(setup_task, return_exceptions=True)
        if getattr(entry, "runtime_data", None) is not None:
            await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()
        assert bluetooth_callbacks == []


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings", "keepalive"])
async def test_pending_transaction_blocks_real_service_until_notification(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    notification_builder: Callable[[int, bytes], bytes],
    group: str,
) -> None:
    """Use the production transaction client under HA with only BLE replaced."""
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module
    from custom_components.allpowers_ble.protocol import WorkMode
    from tests.ha_stubs import FakeClient

    real_client_type = client_module.AllpowersBLEClient
    clients: list[AllpowersBLEClient] = []
    transports: list[FakeClient] = []

    def create_client(**kwargs: Any) -> AllpowersBLEClient:
        client = real_client_type(**kwargs)
        transport = FakeClient()

        async def start() -> None:
            now = monotonic()
            # BLE is fully replaced here; these objects only drive client state
            # and notification callbacks in this service transaction test.
            client._client = cast(BleakClient, transport)
            client._write_characteristic = cast(
                BleakGATTCharacteristic, FakeCharacteristic()
            )
            client._activate_session_generation()
            client._connected = True
            client._status = status(dc_enabled=False, raw_flags=0x10)
            client._status_monotonic = now
            client._settings = settings(
                eco_enabled=False, work_mode=WorkMode.MUTE, raw_flags=0xA0
            )
            client._settings_monotonic = now
            client._ready_event.set()
            client._emit_update()

        monkeypatch.setattr(client, "async_start", start)
        monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
        clients.append(client)
        transports.append(transport)
        return client

    monkeypatch.setattr(client_module, "AllpowersBLEClient", create_client)
    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(address, title="ALLPOWERS R600 AABB")
    entry.add_to_hass(hass)
    if group == "keepalive":
        er.async_get(hass).async_get_or_create(
            "button", DOMAIN, f"{address}_settings_keepalive", config_entry=entry
        )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = clients[0]
    transport = transports[0]
    registry = er.async_get(hass)
    first_key = "ac_output" if group == "output" else "eco_mode"
    first_id = registry.async_get_entity_id("switch", DOMAIN, f"{address}_{first_key}")
    assert first_id is not None
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": first_id}, blocking=True
    )
    assert len(transport.writes) == 1

    current_snapshot = client.snapshot()
    assert current_snapshot.status is not None
    assert current_snapshot.settings is not None
    assert current_snapshot.status.ac_enabled is False
    assert current_snapshot.settings.eco_enabled is False

    second_domain = "button" if group == "keepalive" else "switch"
    second_key = (
        "dc_output"
        if group == "output"
        else "settings_keepalive"
        if group == "keepalive"
        else "eco_mode"
    )
    second_service = (
        "press"
        if group == "keepalive"
        else "turn_off"
        if group == "settings"
        else "turn_on"
    )
    second_id = registry.async_get_entity_id(
        second_domain, DOMAIN, f"{address}_{second_key}"
    )
    assert second_id is not None
    try:
        with pytest.raises(HomeAssistantError) as error:
            await hass.services.async_call(
                second_domain, second_service, {"entity_id": second_id}, blocking=True
            )
    finally:
        assert len(transport.writes) == 1, (
            "pending transaction allowed a dependent GATT write: "
            f"writes={transport.writes!r}"
        )
    assert error.value.translation_domain == DOMAIN
    assert error.value.translation_key == "command_unconfirmed"
    assert len(transport.writes) == 1
    if group == "output":
        # AC has been submitted but is unconfirmed: the dependent DC service
        # call must produce no second output_control frame.
        assert transport.writes[0][7] == 0x22

    contradictory = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x10, 73, 0, 44, 0, 150, 0, 120))
        if group == "output"
        else bytes((0xA0, 2, 0, 0, 0x03, 0x11)),
    )
    client._notification_handler(
        cast(BleakGATTCharacteristic, FakeCharacteristic()), bytearray(contradictory)
    )
    await hass.async_block_till_done()
    try:
        with pytest.raises(HomeAssistantError) as error:
            await hass.services.async_call(
                second_domain, second_service, {"entity_id": second_id}, blocking=True
            )
    finally:
        assert len(transport.writes) == 1, (
            "contradictory telemetry allowed a dependent GATT write: "
            f"writes={transport.writes!r}"
        )
    assert error.value.translation_key == "command_unconfirmed"
    assert len(transport.writes) == 1

    notification = notification_builder(
        0x01 if group == "output" else 0x03,
        bytes((0x12, 73, 1, 44, 0, 150, 0, 120))
        if group == "output"
        else bytes((0xA1, 4, 0, 0, 0x03, 0x34)),
    )
    client._notification_handler(
        cast(BleakGATTCharacteristic, FakeCharacteristic()), bytearray(notification)
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        second_domain, second_service, {"entity_id": second_id}, blocking=True
    )
    assert len(transport.writes) == 2
    if group == "output":
        # After matching fresh telemetry confirms AC, DC may be added while
        # preserving the already confirmed AC bit in the combined bitmap.
        assert transport.writes[1][7] == 0x23
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert client._pending_output_transaction is None
    assert client._pending_settings_transaction is None


@pytest.mark.asyncio
@pytest.mark.parametrize("poll_delay", [0.0, 1.5], ids=["immediate", "delayed"])
async def test_real_entities_publish_status_expiry_after_silent_maintenance_poll(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    poll_delay: float,
) -> None:
    """A completed silent poll cannot hide status expiry from real entities."""
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.coordinator as coordinator_module
    from custom_components.allpowers_ble.protocol import StateUnavailableError

    clock = {"now": 100.0}
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: clock["now"])
    real_client_type = client_module.AllpowersBLEClient
    clients: list[AllpowersBLEClient] = []
    transports: list[FakeClient] = []

    def create_client(**kwargs: Any) -> AllpowersBLEClient:
        client = real_client_type(**kwargs)
        transport = FakeClient()
        monkeypatch.setattr(client, "_loop_time", lambda: clock["now"])

        async def start() -> None:
            client._client = cast(BleakClient, transport)
            client._write_characteristic = cast(
                BleakGATTCharacteristic, FakeCharacteristic()
            )
            client._active_session_generation = 1
            client._connected = True
            client._connected_monotonic = clock["now"]
            client._last_packet_monotonic = clock["now"]
            client._last_status_request_monotonic = clock["now"]
            client._status = status(dc_enabled=False, raw_flags=0x10)
            client._status_monotonic = clock["now"]
            client._settings = settings(eco_enabled=False, raw_flags=0xA0)
            client._settings_monotonic = clock["now"]
            client._ready_event.set()
            client._emit_update()

        async def wait_ready(_timeout: float) -> None:
            return None

        monkeypatch.setattr(client, "async_start", start)
        monkeypatch.setattr(client, "async_wait_ready", wait_ready)
        clients.append(client)
        transports.append(transport)
        return client

    monkeypatch.setattr(client_module, "AllpowersBLEClient", create_client)
    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(address, title="ALLPOWERS R600 AABB")
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry,
        options=ConnectionOptions(
            status_interval=14,
            stale_timeout=15,
            watchdog_timeout=45,
            settings_keepalive=False,
        ).as_dict(),
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    client = clients[0]
    transport = transports[0]
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("switch", DOMAIN, f"{address}_ac_output")
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None and state.state == "off"
    clock["now"] = 114.0
    original_write = transport.write_gatt_char

    async def delayed_write(
        characteristic: object, data: bytes, *, response: bool
    ) -> None:
        clock["now"] += poll_delay
        await original_write(characteristic, data, response=response)

    monkeypatch.setattr(transport, "write_gatt_char", delayed_write)

    async def stop_at_116(timeout: float | None) -> None:
        assert timeout is not None
        clock["now"] = min(116.0, clock["now"] + timeout)
        if clock["now"] >= 116.0:
            client._stop_event.set()

    monkeypatch.setattr(client, "_wait_for_maintenance_wakeup", stop_at_116)
    await client._maintenance_loop()
    await hass.async_block_till_done()

    assert clock["now"] == 116.0
    assert len(transport.writes) == 1
    assert not client._freshness(clock["now"])[0]
    assert not entry.runtime_data.coordinator.status_is_fresh
    state = hass.states.get(entity_id)
    assert state is not None and state.state == "unavailable"
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    assert len(transport.writes) == 1
    with pytest.raises(StateUnavailableError):
        await client.async_set_ac(True)
    assert len(transport.writes) == 1

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_status_before_settings_adds_controls_once_without_reload(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Control platforms should be added exactly once when verified settings arrive."""
    del enable_custom_integrations
    del bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    StatefulFakeClient.default_state = replace(
        snapshot(),
        settings=None,
        settings_monotonic=None,
    )

    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(address, title="ALLPOWERS R600 AABB")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id("sensor", DOMAIN, f"{address}_battery") is not None
    )
    assert (
        registry.async_get_entity_id("switch", DOMAIN, f"{address}_ac_output") is None
    )
    assert (
        registry.async_get_entity_id("select", DOMAIN, f"{address}_work_mode") is None
    )
    assert (
        registry.async_get_entity_id("button", DOMAIN, f"{address}_settings_keepalive")
        is None
    )

    client = StatefulFakeClient.instances[-1]
    client.set_snapshot(
        replace(
            client.snapshot(),
            settings=settings(),
            settings_monotonic=monotonic(),
        )
    )
    await hass.async_block_till_done()

    assert (
        registry.async_get_entity_id("switch", DOMAIN, f"{address}_ac_output")
        is not None
    )
    assert (
        registry.async_get_entity_id("switch", DOMAIN, f"{address}_eco_mode")
        is not None
    )
    assert (
        registry.async_get_entity_id("select", DOMAIN, f"{address}_work_mode")
        is not None
    )
    assert (
        registry.async_get_entity_id("button", DOMAIN, f"{address}_settings_keepalive")
        is not None
    )

    client.set_snapshot(replace(client.snapshot(), rssi=-48))
    client.set_snapshot(replace(client.snapshot(), connected=False))
    client.set_snapshot(
        replace(
            client.snapshot(),
            connected=True,
            settings=settings(firmware_version="3.5", raw_firmware_version=0x35),
            settings_monotonic=monotonic(),
        )
    )
    await hass.async_block_till_done()

    assert _count_unique_id(hass, f"{address}_ac_output", domain="switch") == 1
    assert _count_unique_id(hass, f"{address}_work_mode", domain="select") == 1
    assert (
        _count_unique_id(
            hass,
            f"{address}_settings_keepalive",
            domain="button",
        )
        == 1
    )


@pytest.mark.asyncio
async def test_settings_before_status_and_status_before_settings_converge_to_same_entities(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Entity lifecycle should converge regardless of settings timing."""
    del enable_custom_integrations
    del bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)

    delayed_address = "AA:BB:CC:DD:EE:FF"
    delayed_entry = _make_entry(delayed_address, title="ALLPOWERS R600 AABB")
    delayed_entry.add_to_hass(hass)
    StatefulFakeClient.default_state = replace(
        snapshot(),
        settings=None,
        settings_monotonic=None,
    )

    assert await hass.config_entries.async_setup(delayed_entry.entry_id)
    await hass.async_block_till_done()

    delayed_client = StatefulFakeClient.instances[-1]
    delayed_client.set_snapshot(
        replace(
            delayed_client.snapshot(),
            settings=settings(),
            settings_monotonic=monotonic(),
        )
    )
    await hass.async_block_till_done()

    immediate_address = "11:22:33:44:55:66"
    immediate_entry = _make_entry(immediate_address, title="ALLPOWERS R600 5566")
    immediate_entry.add_to_hass(hass)
    StatefulFakeClient.default_state = snapshot()

    assert await hass.config_entries.async_setup(immediate_entry.entry_id)
    await hass.async_block_till_done()

    assert _keys_for_address(hass, delayed_address) == _keys_for_address(
        hass, immediate_address
    )


@pytest.mark.asyncio
async def test_settings_never_arrive_keeps_controls_uncreated(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Unverified sessions should keep writable entities absent."""
    del enable_custom_integrations
    del bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    StatefulFakeClient.default_state = replace(
        snapshot(),
        settings=None,
        settings_monotonic=None,
    )

    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(address, title="ALLPOWERS R600 AABB")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    client = StatefulFakeClient.instances[-1]
    client.set_snapshot(replace(client.snapshot(), rssi=-49))
    client.set_snapshot(replace(client.snapshot(), rssi=-52))
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id("switch", DOMAIN, f"{address}_ac_output") is None
    )
    assert (
        registry.async_get_entity_id("select", DOMAIN, f"{address}_work_mode") is None
    )
    assert (
        registry.async_get_entity_id("button", DOMAIN, f"{address}_settings_keepalive")
        is None
    )


@pytest.mark.asyncio
async def test_capability_downgrade_marks_existing_controls_unavailable(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Created controls must remain registered but become unavailable after downgrade."""
    del enable_custom_integrations
    del bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)

    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(address, title="ALLPOWERS R600 AABB")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    ac_entity_id = registry.async_get_entity_id(
        "switch", DOMAIN, f"{address}_ac_output"
    )
    mode_entity_id = registry.async_get_entity_id(
        "select", DOMAIN, f"{address}_work_mode"
    )
    assert ac_entity_id is not None
    assert mode_entity_id is not None

    client = StatefulFakeClient.instances[-1]
    client.set_snapshot(
        replace(
            client.snapshot(),
            settings=settings(
                hardware_version="9.9",
                raw_hardware_version=0x99,
            ),
            settings_monotonic=monotonic(),
        )
    )
    await hass.async_block_till_done()

    ac_state = hass.states.get(ac_entity_id)
    mode_state = hass.states.get(mode_entity_id)
    assert ac_state is not None
    assert mode_state is not None
    assert ac_state.state == "unavailable"
    assert mode_state.state == "unavailable"
    assert _count_unique_id(hass, f"{address}_ac_output", domain="switch") == 1
    assert _count_unique_id(hass, f"{address}_work_mode", domain="select") == 1
