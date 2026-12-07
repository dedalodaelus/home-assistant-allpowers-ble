"""Real Home Assistant lifecycle tests for setup."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.allpowers_ble import diagnostics
from custom_components.allpowers_ble.config_flow import (
    SECTION_ADVANCED_TIMING,
    SECTION_CONNECTION_HEALTH,
    SECTION_EXPERIMENTAL_CONTROLS,
)
from custom_components.allpowers_ble.const import (
    DOMAIN,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions

from tests.helpers import snapshot

from tests.homeassistant.lifecycle_support import (
    bluetooth_callbacks as _bluetooth_callbacks,  # noqa: F401
    LifecycleFakeGattClient,
    StatefulFakeClient,
    _make_entry,
    reset_stateful_client,  # noqa: F401
    strict_reload_listener_contract,  # noqa: F401
)


pytestmark = pytest.mark.homeassistant


@pytest.mark.asyncio
async def test_setup_options_reload_unload_and_diagnostics(
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Exercise setup lifecycle and verify no leaked client callbacks."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)

    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 AABB")
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    first_client = StatefulFakeClient.instances[-1]
    assert first_client.started
    assert any(call[0] == "wait_ready" for call in first_client.calls)

    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert devices
    assert devices[0].hw_version == "0.3"
    assert devices[0].sw_version == "3.4"

    callback, _ = bluetooth_callbacks[0]
    callback(SimpleNamespace(name="ALLPOWERS R600 Updated", rssi=-48), object())
    assert first_client.advertisements

    options_result = await hass.config_entries.options.async_init(entry.entry_id)
    assert options_result["type"] == "form"
    options_result = await hass.config_entries.options.async_configure(
        options_result["flow_id"],
        {
            SECTION_CONNECTION_HEALTH: {"status_interval": 15, "stale_timeout": 31},
            SECTION_ADVANCED_TIMING: {},
            SECTION_EXPERIMENTAL_CONTROLS: {},
        },
    )
    assert options_result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert any(call[0] == "apply_options" for call in first_client.calls)
    assert first_client.options.status_interval == 15
    assert first_client.options.stale_timeout == 31
    assert StatefulFakeClient.instances == [first_client]
    assert not first_client.stopped
    assert len(bluetooth_callbacks) == 1
    assert len(entry.update_listeners) == 1

    payload = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert payload["entry"]["data"]["address"] == "**REDACTED**"

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    reloaded_client = StatefulFakeClient.instances[-1]
    assert reloaded_client is not first_client
    assert first_client.stopped
    assert first_client.callback is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert reloaded_client.stopped
    assert reloaded_client.callback is None
    assert bluetooth_callbacks == []
    assert entry.update_listeners == []


@pytest.mark.asyncio
async def test_terminal_failure_before_first_status_requires_explicit_reload(
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    notification_builder,
) -> None:
    """Keep terminal setup failure actionable without HA retrying a fresh client."""
    del enable_custom_integrations
    from datetime import UTC, datetime, timedelta

    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
    from homeassistant.helpers import issue_registry as ir
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    import custom_components.allpowers_ble.client as client_module

    ready_frame = notification_builder(
        0x01,
        bytes((0x10, 50, 0, 100, 0, 25, 0, 90)),
    )
    allow_status = False
    connection_attempts = 0
    fake_clients: list[LifecycleFakeGattClient] = []

    async def establish(*args: Any, **kwargs: Any) -> LifecycleFakeGattClient:
        nonlocal connection_attempts
        del args, kwargs
        connection_attempts += 1
        fake = LifecycleFakeGattClient(
            ready_frame,
            fail_status_writes=0 if allow_status else 1,
        )
        fake_clients.append(fake)
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.AllpowersBLEClient,
        "_unexpected_task_recovery_delay",
        staticmethod(lambda failure_count: 0.0),
    )

    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    issue_id = f"{entry.entry_id}_unexpected_runtime_task_failure"
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, issue_id) is not None
    assert connection_attempts == 3
    assert entry.state is ConfigEntryState.SETUP_ERROR

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    async_fire_time_changed(hass, datetime.now(UTC) + timedelta(seconds=60))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert connection_attempts == 3

    allow_status = True
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert connection_attempts == 4
    assert entry.runtime_data.client.snapshot().connected
    assert registry.async_get_issue(DOMAIN, issue_id) is not None
    assert bluetooth_callbacks


@pytest.mark.asyncio
async def test_failed_real_gatt_setup_rollback_blocks_second_transport_acquisition(
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    notification_builder,
) -> None:
    """A failed coordinator rollback blocks another setup after GATT acquisition."""
    del enable_custom_integrations
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers import issue_registry as ir

    import custom_components.allpowers_ble as integration
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.coordinator as coordinator_module

    status_frame = notification_builder(
        0x01,
        bytes((0x10, 50, 0, 100, 0, 25, 0, 90)),
    )
    gatt = LifecycleFakeGattClient(status_frame)
    original_client = client_module.AllpowersBLEClient
    original_coordinator = coordinator_module.AllpowersCoordinator
    original_shutdown = original_coordinator.async_shutdown
    clients = []
    coordinators = []
    establish_calls = 0
    rollback_patch = pytest.MonkeyPatch()

    def create_client(**kwargs: Any):
        client = original_client(**kwargs)
        clients.append(client)
        return client

    def create_coordinator(*args: Any, **kwargs: Any):
        coordinator = original_coordinator(*args, **kwargs)
        coordinators.append(coordinator)
        return coordinator

    async def establish(*args: Any, **kwargs: Any) -> LifecycleFakeGattClient:
        nonlocal establish_calls
        del args, kwargs
        establish_calls += 1
        return gatt

    async def fail_forward(entry: Any, platforms: Any) -> None:
        del entry, platforms
        rollback_patch.setattr(
            coordinators[0],
            "async_shutdown",
            fail_coordinator_shutdown,
        )
        raise RuntimeError("injected platform setup failure")

    async def unload_platforms(entry: Any, platforms: Any) -> bool:
        del entry, platforms
        return True

    async def fail_coordinator_shutdown() -> None:
        raise RuntimeError("injected coordinator rollback failure")

    monkeypatch.setattr(client_module, "AllpowersBLEClient", create_client)
    monkeypatch.setattr(
        coordinator_module,
        "AllpowersCoordinator",
        create_coordinator,
    )
    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        hass.config_entries,
        "async_forward_entry_setups",
        fail_forward,
    )
    monkeypatch.setattr(
        hass.config_entries,
        "async_unload_platforms",
        unload_platforms,
    )
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    rollback_patch.undo()

    assert establish_calls == 1
    assert len(clients) == 1
    issue_id = f"{entry.entry_id}_failed_unload"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    with pytest.raises(HomeAssistantError, match="previous platform cleanup"):
        await integration.async_setup_entry(hass, entry)

    assert establish_calls == 1
    assert len(clients) == 1
    await original_shutdown(coordinators[0])


@pytest.mark.asyncio
async def test_registry_metadata_failure_cannot_bypass_terminal_repair_or_cleanup(
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    status_frame: bytes,
    caplog,
) -> None:
    """Keep terminal recovery safe when HA metadata publication repeatedly fails."""
    del enable_custom_integrations
    from homeassistant.helpers import issue_registry as ir

    import custom_components.allpowers_ble.client as client_module

    gatt = LifecycleFakeGattClient(status_frame)
    establish_calls = 0

    async def establish(*args: Any, **kwargs: Any) -> LifecycleFakeGattClient:
        nonlocal establish_calls
        del args, kwargs
        establish_calls += 1
        return gatt

    monkeypatch.setattr(client_module, "establish_connection", establish)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    client = entry.runtime_data.client
    connection_task = client._connection_task
    maintenance_task = client._maintenance_task
    assert connection_task is not None
    assert maintenance_task is not None

    coordinator = entry.runtime_data.coordinator
    metadata_refresh_calls = 0

    def fail_metadata_refresh() -> None:
        nonlocal metadata_refresh_calls
        metadata_refresh_calls += 1
        raise RuntimeError("injected device-registry metadata failure")

    monkeypatch.setattr(
        coordinator,
        "_async_refresh_device_registry_metadata",
        fail_metadata_refresh,
    )

    gatt.disconnect_failures = 100
    await client._recover_unexpected_task_failure(
        "maintenance",
        RuntimeError("injected maintenance failure"),
    )
    results = await asyncio.wait_for(
        asyncio.gather(
            connection_task,
            maintenance_task,
            return_exceptions=True,
        ),
        timeout=1,
    )

    assert metadata_refresh_calls >= 2
    assert "Failed to refresh ALLPOWERS BLE device registry metadata" in caplog.text
    assert results == [None, None]
    assert client.runtime_failure_reason is not None
    assert client._client is gatt
    assert gatt.is_connected
    assert establish_calls == 1

    issue_id = f"{entry.entry_id}_unexpected_runtime_task_failure"
    issue_registry = ir.async_get(hass)
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert not issue.is_fixable

    gatt.disconnect_failures = 0
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    assert await hass.config_entries.async_remove(entry.entry_id) == {
        "require_restart": False
    }
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.asyncio
async def test_repair_registry_delete_failure_does_not_skip_ble_shutdown(
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    status_frame: bytes,
    caplog,
) -> None:
    """Best-effort Repair deletion cannot prevent production client shutdown."""
    del enable_custom_integrations
    from homeassistant.helpers import issue_registry as ir

    import custom_components.allpowers_ble.client as client_module

    gatt = LifecycleFakeGattClient(status_frame)
    establish_calls = 0

    async def establish(*args: Any, **kwargs: Any) -> LifecycleFakeGattClient:
        nonlocal establish_calls
        del args, kwargs
        establish_calls += 1
        return gatt

    monkeypatch.setattr(client_module, "establish_connection", establish)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    client = entry.runtime_data.client
    coordinator = entry.runtime_data.coordinator
    connection_task = client._connection_task
    maintenance_task = client._maintenance_task
    assert connection_task is not None and not connection_task.done()
    assert maintenance_task is not None and not maintenance_task.done()
    assert client.snapshot().connected
    assert gatt.is_connected

    client._statistics = replace(
        client.snapshot().statistics,
        watchdog_resets=client.snapshot().statistics.watchdog_resets + 3,
    )
    client._status_monotonic = None
    client._emit_update()

    issue_registry = ir.async_get(hass)
    issue_id = f"{entry.entry_id}_repeated_watchdog_resets"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    delete_issue = ir.async_delete_issue

    def fail_repair_delete(
        registry_hass: Any,
        issue_domain: str,
        repair_id: str,
    ) -> None:
        if issue_domain == DOMAIN and repair_id == issue_id:
            raise RuntimeError("injected issue-registry deletion failure")
        delete_issue(registry_hass, issue_domain, repair_id)

    monkeypatch.setattr(ir, "async_delete_issue", fail_repair_delete)

    try:
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        if not client._stop_event.is_set():
            await client.async_stop()
        monkeypatch.setattr(ir, "async_delete_issue", delete_issue)
    await hass.async_block_till_done()

    assert connection_task.done()
    assert maintenance_task.done()
    assert gatt.disconnect_calls == 1
    assert not gatt.is_connected
    assert client._client is None
    assert client._update_callback is None
    assert establish_calls == 1
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    assert "Failed to clear ALLPOWERS BLE Repairs during shutdown" in caplog.text

    assert coordinator._repairs_manager is not None
    coordinator._repairs_manager.clear()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert establish_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure_phase",
    ["start", "ready", "options", "forward", "partial_forward", "cancel"],
)
async def test_failed_setup_stops_real_client_tasks_and_connection(
    hass,
    enable_custom_integrations,
    monkeypatch,
    bluetooth_callbacks,
    failure_phase,
) -> None:
    """Inject failures around real client startup and require complete cleanup."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    from homeassistant.const import Platform

    clients = []
    transports = []
    owned_tasks = []
    failure_active = True

    class Transport:
        is_connected = True
        notification_callback = object()

        async def disconnect(self):
            self.is_connected = False
            self.notification_callback = None

    class TaskClient(client_module.AllpowersBLEClient):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            clients.append(self)

        def snapshot(self):
            return replace(snapshot(), model_identity="ALLPOWERS R600")

        async def _connection_loop(self):
            transport = Transport()
            transports.append(transport)
            self._client = transport
            self._connected = True
            self._ready_event.set()
            await asyncio.Event().wait()

        async def _maintenance_loop(self):
            await asyncio.Event().wait()

        async def async_start(self):
            await super().async_start()
            self._refresh_task = asyncio.create_task(asyncio.Event().wait())
            owned_tasks.extend(
                [self._connection_task, self._maintenance_task, self._refresh_task]
            )
            await self._ready_event.wait()
            if failure_active and failure_phase == "start":
                raise HomeAssistantError("Injected start failure after tasks exist")

        async def async_wait_ready(self, timeout):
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

        async def async_apply_options(self, options):
            if failure_active:
                raise HomeAssistantError("Injected startup option failure")
            await super().async_apply_options(options)

    monkeypatch.setattr(client_module, "AllpowersBLEClient", TaskClient)
    forward = hass.config_entries.async_forward_entry_setups
    forward_started = asyncio.Event()

    async def fail_forward(config_entry, platforms):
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
    cleanup_observed = []

    async def observe_failed_setup(hass, entry):
        try:
            return await setup(hass, entry)
        except Exception, asyncio.CancelledError:
            assert len(owned_tasks) == 3
            assert len(transports) == 1
            assert all(task.done() for task in owned_tasks)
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
        assert all(task.done() for task in owned_tasks)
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
