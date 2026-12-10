"""Real Home Assistant lifecycle tests: setup."""

from __future__ import annotations
import asyncio
from collections.abc import Callable, Sequence
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.const import CONF_ADDRESS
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
from custom_components.allpowers_ble.client import ProbeStatusTimeoutError
from custom_components.allpowers_ble.const import (
    CONF_DEVICE_IDENTITY,
    CONF_DEVICE_NAME,
    CONF_DEVICE_CHANGE,
    CONF_REGISTRY_ID,
    DOMAIN,
    SERVICE_UUID,
)
from tests.homeassistant._lifecycle.support import (
    StatefulFakeClient,
    LifecycleFakeGattClient,
    _make_entry,
    _keys_for_address,
    _count_unique_id,
)


def _assert_count(actual: int, expected: int) -> None:
    assert actual == expected


def _assert_callback_released(client: StatefulFakeClient) -> None:
    if client.callback is not None:
        raise AssertionError("client update callback remains attached")


def _assert_entry_state(entry: Any, expected: ConfigEntryState) -> None:
    if entry.state is not expected:
        raise AssertionError(f"expected config-entry state {expected}")


def _assert_runtime_failure_recorded(client: Any) -> None:
    if client.runtime_failure_reason is None:
        raise AssertionError("runtime failure state was not recorded")


def _assert_transport_released(client: Any) -> None:
    if client._client is not None:
        raise AssertionError("client transport remains connected after unload")


def _assert_client_stopped(client: StatefulFakeClient) -> None:
    if not client.stopped:
        raise AssertionError("client was not stopped")


def _assert_gatt_disconnected(gatt: LifecycleFakeGattClient) -> None:
    if gatt.is_connected:
        raise AssertionError("GATT transport remains connected")


def _assert_tasks_completed(results: Sequence[Any]) -> None:
    if results != [None, None]:
        raise AssertionError("client tasks did not complete successfully")


pytestmark = pytest.mark.homeassistant


@pytest.mark.asyncio
async def test_setup_options_reload_unload_and_diagnostics(
    hass: HomeAssistant,
    enable_custom_integrations: None,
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
    _assert_client_stopped(first_client)
    _assert_callback_released(first_client)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    _assert_client_stopped(reloaded_client)
    _assert_callback_released(reloaded_client)
    assert bluetooth_callbacks == []
    assert entry.update_listeners == []


@pytest.mark.asyncio
async def test_terminal_failure_before_first_status_requires_explicit_reload(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    """Keep terminal setup failure actionable without HA retrying a fresh client."""
    del enable_custom_integrations
    from datetime import UTC, datetime, timedelta

    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
    from homeassistant.helpers import issue_registry as ir
    from pytest_homeassistant.common import async_fire_time_changed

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
    _assert_count(connection_attempts, 3)
    _assert_entry_state(entry, ConfigEntryState.SETUP_ERROR)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    async_fire_time_changed(hass, datetime.now(UTC) + timedelta(seconds=60))
    await hass.async_block_till_done(wait_background_tasks=True)
    _assert_count(connection_attempts, 3)

    allow_status = True
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    _assert_entry_state(entry, ConfigEntryState.LOADED)
    _assert_count(connection_attempts, 4)
    assert entry.runtime_data.client.snapshot().connected
    assert registry.async_get_issue(DOMAIN, issue_id) is not None
    assert bluetooth_callbacks


@pytest.mark.asyncio
async def test_failed_real_gatt_setup_rollback_blocks_second_transport_acquisition(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    """A failed coordinator rollback blocks another setup after GATT acquisition."""
    del enable_custom_integrations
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

    def create_client(**kwargs: Any) -> Any:
        client = original_client(**kwargs)
        clients.append(client)
        return client

    def create_coordinator(*args: Any, **kwargs: Any) -> Any:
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
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    status_frame: bytes,
    caplog: pytest.LogCaptureFixture,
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
    _assert_tasks_completed(results)
    _assert_runtime_failure_recorded(client)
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
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    status_frame: bytes,
    caplog: pytest.LogCaptureFixture,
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
    _assert_gatt_disconnected(gatt)
    _assert_transport_released(client)
    assert client._update_callback is None
    _assert_count(establish_calls, 1)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    assert "Failed to clear ALLPOWERS BLE Repairs during shutdown" in caplog.text

    assert coordinator._repairs_manager is not None
    coordinator._repairs_manager.clear()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert establish_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "expected_reload"),
    [
        ("address", True),
        ("display_name", True),
        ("model_identity", True),
        ("unchanged", False),
        ("failed", False),
        ("cancelled", False),
    ],
)
async def test_reconfigure_manages_one_lifecycle_update(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    strict_reload_listener_contract: Callable[[], None],
    change: str,
    expected_reload: bool,
) -> None:
    """Drive the real flow manager, listener, reload, platforms, and cleanup."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.config_flow as flow_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    address = "AA:BB:CC:DD:EE:FF"
    target_address = "11:22:33:44:55:66" if change in {"address", "failed"} else address
    entry = _make_entry(address, title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    strict_reload_listener_contract()
    first_client = entry.runtime_data.client
    initial_data = dict(entry.data)
    initial_options = dict(entry.options)
    initial_title = entry.title
    initial_unique_id = entry.unique_id
    initial_keys = _keys_for_address(hass, address)
    initial_entities = tuple(
        er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    )
    initial_devices = tuple(
        dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    )
    name = "AP S300" if change == "model_identity" else "ALLPOWERS R600"
    discovery = SimpleNamespace(
        address=target_address, name=name, service_uuids=[SERVICE_UUID]
    )

    async def request_scan(_hass: HomeAssistant) -> None:
        pass

    async def probe(_hass: HomeAssistant, **kwargs: Any) -> None:
        del kwargs
        if change == "failed":
            raise ProbeStatusTimeoutError("No valid status")

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [discovery],
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)
    scheduled: list[str] = []
    original_schedule = hass.config_entries.async_schedule_reload

    def schedule(entry_id: str) -> None:
        scheduled.append(entry_id)
        original_schedule(entry_id)

    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", schedule)
    updates: list[dict[str, Any]] = []
    original_update = hass.config_entries.async_update_entry

    def update(entry: Any, **kwargs: Any) -> Any:
        updates.append(kwargs)
        return original_update(entry, **kwargs)

    monkeypatch.setattr(hass.config_entries, "async_update_entry", update)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    assert result["type"] == "form"
    if change == "cancelled":
        hass.config_entries.flow.async_abort(result["flow_id"])
    else:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_ADDRESS: target_address,
                CONF_DEVICE_CHANGE: "same_device",
                CONF_DEVICE_NAME: "Patio"
                if change == "display_name"
                else "ALLPOWERS R600",
            },
        )
        if change == "failed":
            assert result["type"] == "form"
            assert result["errors"] == {"base": "timeout"}
            hass.config_entries.flow.async_abort(result["flow_id"])
        else:
            assert result["type"] == "abort"
            assert result["reason"] == "reconfigure_successful"
            assert len(updates) == (2 if change == "address" else 1)
    await hass.async_block_till_done()
    assert scheduled == ([entry.entry_id] if expected_reload else [])
    assert len(StatefulFakeClient.instances) == (2 if expected_reload else 1)
    assert len(bluetooth_callbacks) == 1
    assert len(entry.update_listeners) == 1
    active_client = entry.runtime_data.client
    assert active_client.address == (target_address if expected_reload else address)
    registry_id = entry.data.get(CONF_REGISTRY_ID, active_client.address)
    assert _keys_for_address(hass, registry_id) == initial_keys
    assert all(
        _count_unique_id(hass, f"{registry_id}_{key}", domain="switch") == 1
        for key in ("ac_output", "dc_output", "light")
    )
    if expected_reload:
        assert first_client.stopped
        assert first_client.callback is None
        assert active_client.snapshot().advertised_name == entry.data[CONF_DEVICE_NAME]
        assert (
            active_client.snapshot().model_identity == entry.data[CONF_DEVICE_IDENTITY]
        )
        assert entry.runtime_data.coordinator.name == entry.title
        device = dr.async_get(hass).async_get_device_by_identifier(
            (DOMAIN, registry_id), entry.entry_id
        )
        assert device is not None
        assert device.name == entry.title
        callback, matcher = bluetooth_callbacks[0]
        assert matcher["address"] == target_address
        callback(discovery, object())
        await hass.async_block_till_done()
        assert active_client.advertisements == [discovery]
        assert first_client.advertisements == []
        assert scheduled == [entry.entry_id]
    else:
        assert active_client is first_client
        assert not first_client.stopped
        assert entry.data == initial_data
        assert entry.title == initial_title
        assert entry.unique_id == initial_unique_id
        if change in {"failed", "cancelled"}:
            assert updates == []
            assert (
                tuple(
                    er.async_entries_for_config_entry(
                        er.async_get(hass), entry.entry_id
                    )
                )
                == initial_entities
            )
            assert (
                tuple(
                    dr.async_entries_for_config_entry(
                        dr.async_get(hass), entry.entry_id
                    )
                )
                == initial_devices
            )
    assert entry.options == initial_options
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert bluetooth_callbacks == []
    assert entry.update_listeners == []
    assert active_client.callback is None


@pytest.mark.asyncio
@pytest.mark.parametrize("no_op", [False, True])
@pytest.mark.parametrize(
    ("failure", "expected_state"),
    [
        ("retry", ConfigEntryState.SETUP_RETRY),
        ("error", ConfigEntryState.SETUP_ERROR),
    ],
)
async def test_reconfigure_recovers_setup_without_update_listener(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    failure: str,
    expected_state: ConfigEntryState,
    no_op: bool,
) -> None:
    """A successful reconfigure must restart entries with no setup listener."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.config_flow as flow_module
    from homeassistant.components import bluetooth

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    lookup_failure = True

    def find_ble_device(
        hass: HomeAssistant, address: str, *, connectable: bool
    ) -> object | None:
        del hass, address, connectable
        if lookup_failure:
            if failure == "retry":
                return None
            raise RuntimeError("synthetic setup error")
        return object()

    monkeypatch.setattr(bluetooth, "async_ble_device_from_address", find_ble_device)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is expected_state
    assert entry.update_listeners == []

    lookup_failure = False
    initial_data = dict(entry.data)
    target_address = entry.data[CONF_ADDRESS] if no_op else "11:22:33:44:55:66"
    discovery = SimpleNamespace(
        address=target_address,
        name="ALLPOWERS R600",
        service_uuids=[SERVICE_UUID],
    )

    async def request_scan(_hass: HomeAssistant) -> None:
        pass

    async def probe(_hass: HomeAssistant, **kwargs: Any) -> None:
        del kwargs

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [discovery],
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_ADDRESS: target_address,
            CONF_DEVICE_CHANGE: "same_device",
            CONF_DEVICE_NAME: "ALLPOWERS R600" if no_op else "Recovered station",
        },
    )
    assert result["type"] == "abort"
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_ADDRESS] == target_address
    assert entry.runtime_data.client.address == target_address
    assert entry.update_listeners
    assert len(StatefulFakeClient.instances) == 1
    if no_op:
        assert entry.data == initial_data
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert bluetooth_callbacks == []
