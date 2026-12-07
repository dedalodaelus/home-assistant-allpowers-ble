"""Real Home Assistant lifecycle tests for reconfigure."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from homeassistant.const import CONF_ADDRESS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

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


from tests.homeassistant.lifecycle_support import (
    bluetooth_callbacks as _bluetooth_callbacks,  # noqa: F401
    StatefulFakeClient,
    _count_unique_id,
    _keys_for_address,
    _make_entry,
    reset_stateful_client,  # noqa: F401
    strict_reload_listener_contract,  # noqa: F401
)


pytestmark = pytest.mark.homeassistant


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
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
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

    async def request_scan(_hass) -> None:
        pass

    async def probe(_hass, **kwargs) -> None:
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

    def update(entry, **kwargs):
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
    hass,
    enable_custom_integrations,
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

    def find_ble_device(hass, address: str, *, connectable: bool):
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

    async def request_scan(_hass) -> None:
        pass

    async def probe(_hass, **kwargs) -> None:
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


@pytest.mark.asyncio
async def test_setup_reconciles_options_changed_during_initialization(
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Options saved during startup are applied without replacing the BLE client."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    first_wait_started = asyncio.Event()
    allow_first_wait = asyncio.Event()

    async def wait_ready(client, timeout: float) -> None:
        del timeout
        if client is StatefulFakeClient.instances[0]:
            first_wait_started.set()
            await allow_first_wait.wait()

    monkeypatch.setattr(StatefulFakeClient, "async_wait_ready", wait_ready)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)

    setup_task = hass.async_create_task(hass.config_entries.async_setup(entry.entry_id))
    await first_wait_started.wait()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            SECTION_CONNECTION_HEALTH: {"status_interval": 15, "stale_timeout": 31},
            SECTION_ADVANCED_TIMING: {},
            SECTION_EXPERIMENTAL_CONTROLS: {},
        },
    )
    assert result["type"] == "create_entry"
    allow_first_wait.set()

    assert await setup_task
    await hass.async_block_till_done()
    assert len(StatefulFakeClient.instances) == 1
    active_client = StatefulFakeClient.instances[0]
    assert not active_client.stopped
    assert active_client.options.status_interval == 15
    assert active_client.options.stale_timeout == 31
    assert entry.runtime_data.client is active_client
    assert len(bluetooth_callbacks) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_setup_reconciles_reconfigure_when_obsolete_startup_times_out(
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """An obsolete client's timeout must start the new address in the same setup."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.config_flow as flow_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    address = "AA:BB:CC:DD:EE:FF"
    target_address = "11:22:33:44:55:66"
    wait_started = asyncio.Event()
    time_out = asyncio.Event()

    async def wait_ready(client, timeout: float) -> None:
        del timeout
        if client.address == address:
            wait_started.set()
            await time_out.wait()
            raise TimeoutError("Old address never delivered telemetry")

    async def request_scan(_hass) -> None:
        pass

    async def probe(_hass, **kwargs) -> None:
        del kwargs

    monkeypatch.setattr(StatefulFakeClient, "async_wait_ready", wait_ready)
    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [
            SimpleNamespace(
                address=target_address,
                name="ALLPOWERS R600",
                service_uuids=[SERVICE_UUID],
            )
        ],
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)

    entry = _make_entry(address, title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    states = []
    unsubscribe = entry.async_on_state_change(lambda: states.append(entry.state))
    setup_task = hass.async_create_task(hass.config_entries.async_setup(entry.entry_id))
    await wait_started.wait()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_ADDRESS: target_address,
            CONF_DEVICE_NAME: "Latest station",
            CONF_DEVICE_CHANGE: "same_device",
        },
    )
    assert result["type"] == "abort"
    time_out.set()

    assert await setup_task
    await hass.async_block_till_done()
    unsubscribe()
    assert ConfigEntryState.SETUP_RETRY not in states
    assert entry.state is ConfigEntryState.LOADED
    assert [client.address for client in StatefulFakeClient.instances] == [
        address,
        target_address,
    ]
    first_client, active_client = StatefulFakeClient.instances
    assert first_client.stopped
    assert first_client.callback is None
    assert entry.runtime_data.client is active_client
    assert active_client.snapshot().advertised_name == "Latest station"
    assert len(bluetooth_callbacks) == 1
    assert bluetooth_callbacks[0][1]["address"] == target_address
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert bluetooth_callbacks == []


@pytest.mark.asyncio
async def test_no_op_reconfigure_does_not_reload_an_unloaded_entry(
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
) -> None:
    """Without a listener, unchanged data only triggers recovery for failed setup."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.config_flow as flow_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    initial_data = dict(entry.data)

    async def request_scan(_hass) -> None:
        pass

    async def probe(_hass, **kwargs) -> None:
        del kwargs

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [],
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_ADDRESS: entry.data[CONF_ADDRESS], CONF_DEVICE_NAME: "ALLPOWERS R600"},
    )
    assert result["type"] == "abort"
    await hass.async_block_till_done()
    assert entry.data == initial_data
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert len(StatefulFakeClient.instances) == 1
    assert bluetooth_callbacks == []


@pytest.mark.asyncio
@pytest.mark.parametrize("replace_first", [False, True])
async def test_setup_reconciles_config_changed_during_pending_reload(
    hass,
    enable_custom_integrations,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    replace_first: bool,
) -> None:
    """A second reconfigure during reload setup wins before the new client is ready."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.client as client_module
    import custom_components.allpowers_ble.config_flow as flow_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", StatefulFakeClient)
    first_address = "AA:BB:CC:DD:EE:FF"
    pending_address = "11:22:33:44:55:66"
    latest_address = "22:33:44:55:66:77"
    entry = _make_entry(first_address, title="ALLPOWERS R600 EEFF")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    original_device = dr.async_entries_for_config_entry(
        dr.async_get(hass), entry.entry_id
    )[0]
    replacement_started = asyncio.Event()
    allow_replacement = asyncio.Event()

    async def wait_ready(client, timeout: float) -> None:
        del timeout
        if client.address == pending_address:
            replacement_started.set()
            await allow_replacement.wait()

    monkeypatch.setattr(StatefulFakeClient, "async_wait_ready", wait_ready)

    async def request_scan(_hass) -> None:
        pass

    async def probe(_hass, **kwargs) -> None:
        del kwargs

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)
    discovered_address = pending_address
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [
            SimpleNamespace(
                address=discovered_address,
                name="ALLPOWERS R600",
                service_uuids=[SERVICE_UUID],
            )
        ],
    )

    async def reconfigure(address: str, name: str) -> None:
        nonlocal discovered_address
        discovered_address = address
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_ADDRESS: address,
                CONF_DEVICE_NAME: name,
                CONF_DEVICE_CHANGE: (
                    "replacement"
                    if replace_first and address == pending_address
                    else "same_device"
                ),
            },
        )
        assert result["type"] == "abort"

    await reconfigure(pending_address, "Pending station")
    await replacement_started.wait()
    assert entry.state is ConfigEntryState.SETUP_IN_PROGRESS

    await reconfigure(latest_address, "Latest station")
    allow_replacement.set()
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_ADDRESS] == latest_address
    assert entry.data[CONF_DEVICE_NAME] == "Latest station"
    assert entry.runtime_data.client.address == latest_address
    assert [client.address for client in StatefulFakeClient.instances] == [
        first_address,
        pending_address,
        latest_address,
    ]
    assert StatefulFakeClient.instances[0].stopped
    assert StatefulFakeClient.instances[1].stopped
    active_devices = dr.async_entries_for_config_entry(
        dr.async_get(hass), entry.entry_id
    )
    assert len(active_devices) == 1
    assert (active_devices[0].id == original_device.id) is not replace_first
    assert active_devices[0].connections == {("bluetooth", latest_address)}
    assert len(bluetooth_callbacks) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert bluetooth_callbacks == []
