"""Real Home Assistant lifecycle tests: client recovery."""

from __future__ import annotations
from collections.abc import Callable
import asyncio
from dataclasses import replace
from time import monotonic
from types import SimpleNamespace
from typing import Any, cast
import pytest
from pytest_homeassistant.common import MockConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from custom_components.allpowers_ble import diagnostics
from custom_components.allpowers_ble.config_flow import AllpowersConfigFlow
from custom_components.allpowers_ble.const import (
    CONF_DEVICE_IDENTITY,
    CONF_DEVICE_IDENTITY_CONFLICT,
    DOMAIN,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests.helpers import settings, snapshot, status
from tests.homeassistant._lifecycle.support import (
    StatefulFakeClient,
    _make_entry,
    _count_unique_id,
)

pytestmark = pytest.mark.homeassistant


def _output_controls_enabled(client: Any) -> bool:
    return client._runtime_model_support().capabilities.write_output_controls


def _identity_is_conflicted(client: Any) -> bool:
    return client.snapshot().identity_conflicted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure_phase",
    ["start", "ready", "options", "forward", "partial_forward", "cancel"],
)
async def test_failed_setup_stops_real_client_tasks_and_connection(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    failure_phase: str,
) -> None:
    """Inject failures around real client startup and require complete cleanup."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    from homeassistant.const import Platform

    clients: list[TaskClient] = []
    transports: list[Transport] = []
    owned_tasks: list[asyncio.Task[Any] | None] = []
    failure_active = True

    async def hold_refresh_task() -> None:
        await asyncio.Event().wait()

    class Transport:
        is_connected = True
        notification_callback = object()

        async def disconnect(self) -> None:
            self.is_connected = False
            self.notification_callback = None

    class TaskClient(client_module.AllpowersBLEClient):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            clients.append(self)

        def snapshot(self) -> Any:
            return replace(snapshot(), model_identity="ALLPOWERS R600")

        async def _connection_loop(self) -> None:
            transport = Transport()
            transports.append(transport)
            self._activate_session_generation()
            self._client = cast(Any, transport)
            self._connected = True
            self._status = status()
            self._status_monotonic = monotonic()
            self._ready_event.set()
            await asyncio.Event().wait()

        async def _maintenance_loop(self) -> None:
            await asyncio.Event().wait()

        async def async_start(self) -> None:
            await super().async_start()
            self._refresh_task = asyncio.create_task(hold_refresh_task())
            owned_tasks.extend(
                [self._connection_task, self._maintenance_task, self._refresh_task]
            )
            await self._ready_event.wait()
            if failure_active and failure_phase == "start":
                raise HomeAssistantError("Injected start failure after tasks exist")

        async def async_wait_ready(self, timeout: float) -> None:
            await super().async_wait_ready(timeout)
            if failure_active and failure_phase == "ready":
                raise HomeAssistantError("Injected readiness failure")
            if failure_active and failure_phase == "options":
                hass.config_entries.async_update_entry(
                    entry,
                    options=ConnectionOptions(
                        status_interval=15, stale_timeout=31
                    ).as_dict(),
                )

        async def async_apply_options(self, options: ConnectionOptions) -> None:
            if failure_active:
                raise HomeAssistantError("Injected startup option failure")
            await super().async_apply_options(options)

    monkeypatch.setattr(client_module, "AllpowersBLEClient", TaskClient)
    forward = hass.config_entries.async_forward_entry_setups
    forward_started = asyncio.Event()

    async def fail_forward(config_entry: Any, platforms: Any) -> None:
        del platforms
        if failure_phase == "partial_forward":
            await forward(config_entry, [Platform.SENSOR])
        forward_started.set()
        if failure_phase == "cancel":
            await asyncio.Event().wait()
        raise HomeAssistantError("Injected platform initialization failure")

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", fail_forward)
    import custom_components.allpowers_ble as integration

    setup = integration.async_setup_entry
    cleanup_observed: list[bool] = []

    async def observe_failed_setup(hass: HomeAssistant, entry: Any) -> bool:
        try:
            return await setup(hass, entry)
        except Exception, asyncio.CancelledError:
            assert len(owned_tasks) == 3
            assert len(transports) == 1
            assert all(task is not None and task.done() for task in owned_tasks)
            assert all(not transport.is_connected for transport in transports)
            assert clients[0]._update_callback is None
            assert bluetooth_callbacks == []
            assert not hasattr(entry, "runtime_data")
            cleanup_observed.append(True)
            raise

    monkeypatch.setattr(integration, "async_setup_entry", observe_failed_setup)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    try:
        if failure_phase == "cancel":
            setup_task = hass.async_create_background_task(
                hass.config_entries.async_setup(entry.entry_id), "cancel failed setup"
            )
            await forward_started.wait()
            setup_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await setup_task
        else:
            assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert cleanup_observed == [True]
        assert all(task is not None and task.done() for task in owned_tasks)
        assert all(not transport.is_connected for transport in transports)
        assert all(transport.notification_callback is None for transport in transports)
        client = clients[0]
        assert client._connection_task is None
        assert client._maintenance_task is None
        assert client._refresh_task is None
        assert client._client is None
        assert client._update_callback is None
        assert bluetooth_callbacks == []
        assert entry.update_listeners == []
        assert not hasattr(entry, "runtime_data")
        if failure_phase == "partial_forward":
            for record in er.async_entries_for_config_entry(
                er.async_get(hass), entry.entry_id
            ):
                state = hass.states.get(record.entity_id)
                assert state is None or state.state == "unavailable"
        failure_active = False
        monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", forward)
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert len(clients) == 2
        assert entry.runtime_data.client is clients[1]
        assert clients[0]._connection_task is None
        assert len(bluetooth_callbacks) == 1
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert bluetooth_callbacks == []
    finally:
        for client in clients:
            await client.async_stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup_result", ["false", "exception"])
@pytest.mark.parametrize("setup_failure", ["error", "retry"])
async def test_failed_partial_cleanup_blocks_core_recovery(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    cleanup_result: str,
    setup_failure: str,
) -> None:
    """Recoverable Core states must not restart incompletely unloaded platforms."""
    del enable_custom_integrations
    from datetime import UTC, datetime, timedelta
    from pytest_homeassistant.common import async_fire_time_changed

    import custom_components.allpowers_ble.client as client_module
    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, Platform
    from homeassistant.exceptions import ConfigEntryNotReady
    from homeassistant.helpers import issue_registry as ir
    from homeassistant.helpers import entity_platform

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    forward = hass.config_entries.async_forward_entry_setups
    unload = hass.config_entries.async_unload_platforms
    forward_calls: list[str] = []

    async def fail_forward(entry: Any, platforms: Any) -> None:
        del platforms
        forward_calls.append(entry.entry_id)
        await forward(entry, [Platform.SENSOR])
        if setup_failure == "retry":
            raise ConfigEntryNotReady("Injected platform setup retry")
        raise HomeAssistantError("Injected platform setup failure")

    async def fail_unload(entry: Any, platforms: Any) -> bool:
        del entry, platforms
        if cleanup_result == "exception":
            raise HomeAssistantError("Injected partial cleanup failure")
        return False

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", fail_forward)
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", fail_unload)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    expected_state = (
        ConfigEntryState.SETUP_RETRY
        if setup_failure == "retry" and cleanup_result == "false"
        else ConfigEntryState.SETUP_ERROR
    )
    assert entry.state is expected_state
    registry_records = {
        record.entity_id
        for record in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }
    assert registry_records
    platform_resources = [
        (platform, dict(platform.entities))
        for platform in entity_platform.async_get_platforms(hass, DOMAIN)
    ]
    assert any(entities for _, entities in platform_resources)
    assert len(StatefulFakeClient.instances) == 1
    assert StatefulFakeClient.instances[0].stopped
    assert bluetooth_callbacks == []
    issue_id = f"{entry.entry_id}_failed_unload"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", forward)
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", unload)
    try:
        if expected_state is ConfigEntryState.SETUP_RETRY:
            hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
            async_fire_time_changed(hass, datetime.now(UTC) + timedelta(seconds=60))
            await hass.async_block_till_done(wait_background_tasks=True)
            assert entry.state is ConfigEntryState.SETUP_ERROR
            assert len(StatefulFakeClient.instances) == 1
        for _ in range(2):
            assert not await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert len(StatefulFakeClient.instances) == 1
            assert forward_calls == [entry.entry_id]
            assert not hasattr(entry, "runtime_data")
            assert bluetooth_callbacks == []
            assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
            assert {
                record.entity_id
                for record in er.async_entries_for_config_entry(
                    er.async_get(hass), entry.entry_id
                )
            } == registry_records
            assert [
                (platform, dict(platform.entities))
                for platform in entity_platform.async_get_platforms(hass, DOMAIN)
            ] == platform_resources
    finally:
        # The injected unload deliberately retained real sensor platform resources.
        assert await unload(entry, [Platform.SENSOR])
    assert await hass.config_entries.async_remove(entry.entry_id) == {
        "require_restart": False
    }
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.asyncio
async def test_strict_contract_rejects_old_reloading_helper(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    strict_reload_listener_contract: Callable[[], None],
) -> None:
    """Negative control: the real Core report path rejects the previous helper."""
    del enable_custom_integrations, bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    flow = AllpowersConfigFlow()
    flow.hass = hass
    flow.handler = DOMAIN
    flow.context = {"source": "reconfigure", "entry_id": entry.entry_id}
    strict_reload_listener_contract()
    with pytest.raises(RuntimeError, match="has an update listener"):
        flow.async_update_reload_and_abort(entry)


@pytest.mark.parametrize("r600_name", ["AP R600 V2.0", "AP R600 V2.0 CE3A"])
@pytest.mark.asyncio
async def test_production_client_identity_survives_proxy_advertisements_and_reload(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    notification_builder: Any,
    r600_name: str,
) -> None:
    """Use the production client for identity, entity, and reload behavior."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.coordinator as coordinator_module

    async def start_with_telemetry(client: Any) -> None:
        client._activate_session_generation()
        client._connected = True
        client._settings = settings()
        client._status = status()
        client._settings_monotonic = monotonic()
        client._status_monotonic = monotonic()
        client._ready_event.set()
        client._emit_update()

    async def wait_ready(client: Any, timeout: float) -> None:
        del client, timeout

    async def stop(client: Any) -> None:
        client._connected = False

    monkeypatch.setattr(
        client_module.AllpowersBLEClient, "async_start", start_with_telemetry
    )
    monkeypatch.setattr(
        client_module.AllpowersBLEClient, "async_wait_ready", wait_ready
    )
    monkeypatch.setattr(client_module.AllpowersBLEClient, "async_stop", stop)

    address = "AA:BB:CC:DD:EE:FF"
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=address,
        version=1,
        minor_version=2,
        title="Cabin Power",
        data={
            CONF_ADDRESS: address,
            "device_name": r600_name,
        },
        options=ConnectionOptions().as_dict(),
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    first_client = entry.runtime_data.client
    first_callback, _ = bluetooth_callbacks[0]
    first_client._rssi = -50
    entry_updates: list[dict[str, Any]] = []
    original_update_entry = hass.config_entries.async_update_entry

    def track_update_entry(config_entry: Any, **kwargs: Any) -> None:
        if "device_identity" in kwargs.get("data", {}):
            entry_updates.append(dict(kwargs["data"]))
        original_update_entry(config_entry, **kwargs)

    monkeypatch.setattr(hass.config_entries, "async_update_entry", track_update_entry)
    first_callback(SimpleNamespace(name=None, rssi=-50), object())
    assert first_client.snapshot().model_identity == ""
    assert not first_client._runtime_model_support().capabilities.write_output_controls
    first_callback(SimpleNamespace(name=r600_name, rssi=-50), object())
    await hass.async_block_till_done()
    assert entry.runtime_data.client is first_client
    assert first_client.snapshot().advertised_name == r600_name
    assert first_client.snapshot().model_identity == "R600"
    assert entry.data["device_identity"] == "R600"
    first_callback(SimpleNamespace(name=r600_name, rssi=-50), object())
    assert len(entry_updates) == 1
    assert first_client._runtime_model_support().capabilities.write_output_controls

    first_callback(SimpleNamespace(name=address, rssi=-50), object())
    assert first_client.snapshot().advertised_name == address
    assert first_client.snapshot().model_identity == "R600"
    stale_conflict_callback = first_client._identity_conflict_callback
    assert stale_conflict_callback is not None

    registry = er.async_get(hass)
    entity_ids = {
        key: registry.async_get_entity_id("switch", DOMAIN, f"{address}_{key}")
        for key in ("ac_output", "dc_output", "light")
    }
    settings_entity_ids = {
        "eco_mode": registry.async_get_entity_id(
            "switch", DOMAIN, f"{address}_eco_mode"
        ),
        "work_mode": registry.async_get_entity_id(
            "select", DOMAIN, f"{address}_work_mode"
        ),
    }
    assert all(entity_id is not None for entity_id in entity_ids.values())
    assert all(entity_id is not None for entity_id in settings_entity_ids.values())
    for entity_id in entity_ids.values():
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None and state.state != "unavailable"

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    reloaded_client = entry.runtime_data.client
    reload_callback, _ = bluetooth_callbacks[0]
    reload_callback(SimpleNamespace(name=address, rssi=-49), object())
    stale_conflict_callback(True)
    await hass.async_block_till_done()
    assert reloaded_client.snapshot().model_identity == "R600"
    assert reloaded_client._runtime_model_support().capabilities.write_output_controls
    assert entry.data.get("device_identity_conflict", False) is False
    assert all(
        _count_unique_id(hass, f"{address}_{key}", domain="switch") == 1
        for key in ("ac_output", "dc_output", "light")
    )

    reload_callback(SimpleNamespace(name="AP S300", rssi=-49), object())
    await hass.async_block_till_done()
    assert entry.runtime_data.client is reloaded_client
    assert reloaded_client.snapshot().model_identity == "R600"
    assert entry.data["device_identity"] == "R600"
    assert entry.data["device_identity_conflict"] is True
    assert reloaded_client.snapshot().identity_conflicted
    assert (
        not reloaded_client._runtime_model_support().capabilities.write_output_controls
    )
    conflict_diagnostics = await diagnostics.async_get_config_entry_diagnostics(
        hass, entry
    )
    assert conflict_diagnostics["model_support"]["classification"] == (
        "identity_conflict"
    )
    await hass.async_block_till_done()
    for entity_id in (*entity_ids.values(), *settings_entity_ids.values()):
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None and state.state == "unavailable"

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    contradictory_client = entry.runtime_data.client
    contradictory_callback, _ = bluetooth_callbacks[0]
    contradictory_callback(SimpleNamespace(name=address, rssi=-48), object())
    assert contradictory_client.snapshot().model_identity == "R600"
    assert contradictory_client._identity_conflicted
    assert not contradictory_client._runtime_model_support().capabilities.write_output_controls

    contradictory_client._settings_monotonic = monotonic() - 1000
    contradictory_client._status_monotonic = monotonic() - 1000
    contradictory_client._emit_update()
    await hass.async_block_till_done()
    for entity_id in entity_ids.values():
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None and state.state == "unavailable"

    contradictory_client._settings = None
    contradictory_client._status = None
    contradictory_client._settings_monotonic = None
    contradictory_client._status_monotonic = None
    contradictory_client._emit_update()
    await hass.async_block_till_done()
    ac_output_id = entity_ids["ac_output"]
    assert ac_output_id is not None
    ac_output_state = hass.states.get(ac_output_id)
    assert ac_output_state is not None and ac_output_state.state == "unavailable"

    contradictory_client._settings = settings()
    contradictory_client._status = status()
    contradictory_client._settings_monotonic = monotonic()
    contradictory_client._status_monotonic = monotonic()
    contradictory_callback(SimpleNamespace(name=r600_name, rssi=-48), object())
    await hass.async_block_till_done()
    assert not _identity_is_conflicted(contradictory_client)
    assert _output_controls_enabled(contradictory_client)
    await hass.async_block_till_done()
    for entity_id in (*entity_ids.values(), *settings_entity_ids.values()):
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None and state.state != "unavailable"

    clock = {"now": monotonic()}
    contradictory_client._loop_time = lambda: clock["now"]
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: clock["now"])
    settings_frame = notification_builder(0x03, bytes((0xA1, 2, 0, 0, 0x03, 0x11)))
    status_frame = notification_builder(0x01, bytes((0x10, 50, 0, 100, 0, 25, 0, 90)))
    contradictory_client._notification_handler(object(), bytearray(settings_frame))
    contradictory_client._notification_handler(object(), bytearray(status_frame))
    for _ in range(61):
        clock["now"] += 20
        contradictory_client._notification_handler(object(), bytearray(status_frame))
    await hass.async_block_till_done()

    assert clock["now"] - contradictory_client.snapshot().settings_monotonic > 20 * 60
    assert not contradictory_client._settings_are_fresh()
    assert (
        contradictory_client._runtime_model_support().capabilities.write_output_controls
    )
    assert contradictory_client._safe_output_snapshot() == (False, False, True)
    for entity_id in entity_ids.values():
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None and state.state != "unavailable"
    for entity_id in settings_entity_ids.values():
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None and state.state == "unavailable"


@pytest.mark.asyncio
async def test_entry_title_and_hardware_revision_do_not_establish_identity(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """A title plus verified revision cannot authorize model-specific writes."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module

    async def start_with_telemetry(client: Any) -> None:
        client._activate_session_generation()
        client._connected = True
        client._settings = settings()
        client._status = status()
        client._settings_monotonic = monotonic()
        client._status_monotonic = monotonic()

    async def wait_ready(client: Any, timeout: float) -> None:
        del client, timeout

    async def stop(client: Any) -> None:
        client._connected = False

    monkeypatch.setattr(
        client_module.AllpowersBLEClient, "async_start", start_with_telemetry
    )
    monkeypatch.setattr(
        client_module.AllpowersBLEClient, "async_wait_ready", wait_ready
    )
    monkeypatch.setattr(client_module.AllpowersBLEClient, "async_stop", stop)

    address = "AA:BB:CC:DD:EE:FF"
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=address,
        version=1,
        minor_version=2,
        title="AP R600 V2.0",
        data={CONF_ADDRESS: address, "device_name": "AP R600 V2.0"},
        options=ConnectionOptions().as_dict(),
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = entry.runtime_data.client
    assert not client.snapshot().model_identity
    assert not client._runtime_model_support().capabilities.write_output_controls
    output_keys = ("ac_output", "dc_output", "light")
    assert all(
        _count_unique_id(hass, f"{address}_{key}", domain="switch") == 0
        for key in output_keys
    )
    callback, _ = bluetooth_callbacks[0]
    client._settings = replace(
        settings(), hardware_version="0.4", raw_hardware_version=0x04
    )
    callback(SimpleNamespace(name="AP R600 V2.0", rssi=-50), object())
    await hass.async_block_till_done()
    assert not client._runtime_model_support().capabilities.write_output_controls
    assert all(
        _count_unique_id(hass, f"{address}_{key}", domain="switch") == 0
        for key in output_keys
    )

    client._settings = settings()
    client._emit_update()
    await hass.async_block_till_done()
    assert client._runtime_model_support().capabilities.write_output_controls
    registry = er.async_get(hass)
    for key in output_keys:
        assert _count_unique_id(hass, f"{address}_{key}", domain="switch") == 1
        entity_id = registry.async_get_entity_id("switch", DOMAIN, f"{address}_{key}")
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None and state.state != "unavailable"


@pytest.mark.asyncio
async def test_first_rejected_identity_restarts_read_only_and_recovers(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """An initial S500/S700 label must not persist a reconnect-blocking identity."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module

    async def start_with_telemetry(client: Any) -> None:
        client._activate_session_generation()
        client._connected = True
        client._settings = settings()
        client._status = status()
        client._settings_monotonic = monotonic()
        client._status_monotonic = monotonic()
        client._ready_event.set()
        client._emit_update()

    async def wait_ready(client: Any, timeout: float) -> None:
        del client, timeout

    async def stop(client: Any) -> None:
        client._connected = False

    monkeypatch.setattr(
        client_module.AllpowersBLEClient, "async_start", start_with_telemetry
    )
    monkeypatch.setattr(
        client_module.AllpowersBLEClient, "async_wait_ready", wait_ready
    )
    monkeypatch.setattr(client_module.AllpowersBLEClient, "async_stop", stop)

    address = "AA:BB:CC:DD:EE:FF"
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=address,
        version=1,
        minor_version=2,
        title="Power station",
        data={CONF_ADDRESS: address, "device_name": "ALLPOWERS power station"},
        options=ConnectionOptions().as_dict(),
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    first_client = entry.runtime_data.client
    callback, _ = bluetooth_callbacks[0]
    callback(SimpleNamespace(name="AP S500", rssi=-50), object())
    await hass.async_block_till_done()

    assert entry.data.get(CONF_DEVICE_IDENTITY, "") == ""
    assert entry.data[CONF_DEVICE_IDENTITY_CONFLICT] is True
    assert first_client.snapshot().identity_conflicted
    assert not first_client._runtime_model_support().capabilities.write_output_controls

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    restarted_client = entry.runtime_data.client
    callback, _ = bluetooth_callbacks[0]
    callback(SimpleNamespace(name=address, rssi=-49), object())
    assert restarted_client.snapshot().model_identity == ""
    assert restarted_client.snapshot().identity_conflicted
    assert (
        not restarted_client._runtime_model_support().capabilities.write_output_controls
    )

    callback(SimpleNamespace(name="AP R600 V2.0", rssi=-49), object())
    await hass.async_block_till_done()
    assert entry.data[CONF_DEVICE_IDENTITY] == "R600"
    assert not _identity_is_conflicted(restarted_client)

    registry = er.async_get(hass)
    for key in ("ac_output", "dc_output", "light"):
        entity_id = registry.async_get_entity_id("switch", DOMAIN, f"{address}_{key}")
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None and state.state != "unavailable"
        assert _count_unique_id(hass, f"{address}_{key}", domain="switch") == 1


@pytest.mark.asyncio
async def test_multiple_entries_are_isolated(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Each config entry should retain an isolated client and callback route."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)

    entry_a = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 AABB")
    entry_b = _make_entry("11:22:33:44:55:66", title="ALLPOWERS S300 5566")
    entry_a.add_to_hass(hass)
    entry_b.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry_a.entry_id)
    if entry_b.state is ConfigEntryState.NOT_LOADED:
        assert await hass.config_entries.async_setup(entry_b.entry_id)
    await hass.async_block_till_done()

    clients_by_address = {
        client.address: client for client in StatefulFakeClient.instances
    }
    client_a = clients_by_address["AA:BB:CC:DD:EE:FF"]
    client_b = clients_by_address["11:22:33:44:55:66"]

    for callback, matcher in list(bluetooth_callbacks):
        address = str(
            getattr(matcher, "get", lambda _key, default=None: default)("address", "")
        ).upper()
        service_info = SimpleNamespace(name=f"notify-{address}", rssi=-60)
        callback(service_info, object())

    assert len(client_a.advertisements) == 1
    assert len(client_b.advertisements) == 1

    assert await hass.config_entries.async_unload(entry_a.entry_id)
    assert await hass.config_entries.async_unload(entry_b.entry_id)
    await hass.async_block_till_done()
    assert client_a.stopped
    assert client_b.stopped
