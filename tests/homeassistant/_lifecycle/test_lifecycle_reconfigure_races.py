"""Real Home Assistant regressions for concurrent reconfiguration flows."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.data_entry_flow import UnknownFlow
from homeassistant.const import CONF_ADDRESS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble.const import (
    CONFIG_ENTRY_MINOR_VERSION,
    CONF_DEVICE_CHANGE,
    CONF_DEVICE_NAME,
    CONF_PREVIOUS_REGISTRY_ID,
    CONF_REGISTRY_ID,
    CONF_REPLACE_DEVICE,
    DOMAIN,
    SERVICE_UUID,
)
from custom_components.allpowers_ble.protocol import (
    encode_status_request,
)
from tests.homeassistant._lifecycle.support import (
    LifecycleFakeGattClient,
    _make_entry,
)

pytestmark = pytest.mark.homeassistant
FLOW_WAIT_TIMEOUT = 30


class _RecordingLifecycleFakeGattClient(LifecycleFakeGattClient):
    """Record GATT payloads so probes can be separated from controls."""

    def __init__(self, status_frame: bytes) -> None:
        super().__init__(status_frame)
        self.payloads: list[bytes] = []

    async def write_gatt_char(
        self,
        characteristic: Any,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        self.payloads.append(bytes(data))
        await super().write_gatt_char(characteristic, data, response=response)


async def _wait_for_probe(event: asyncio.Event, task: asyncio.Task[Any]) -> None:
    """Wait a bounded time for a held probe or surface an early flow result."""
    event_task = asyncio.create_task(event.wait())
    try:
        done, _ = await asyncio.wait(
            (event_task, task),
            timeout=FLOW_WAIT_TIMEOUT,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not done:
            raise TimeoutError("flow did not reach its held probe")
        if task in done:
            await task
            raise AssertionError("flow completed without entering its probe")
        await event_task
    finally:
        if not event_task.done():
            event_task.cancel()
        await asyncio.gather(event_task, return_exceptions=True)


async def _release_and_await_tasks(
    releases: list[asyncio.Event], tasks: list[asyncio.Task[Any]]
) -> None:
    """Release probe barriers and bound cleanup of every task created by a test."""
    for release in releases:
        release.set()
    if not tasks:
        return
    _, pending = await asyncio.wait(tasks, timeout=FLOW_WAIT_TIMEOUT)
    for task in pending:
        task.cancel()
    await asyncio.wait_for(
        asyncio.gather(*tasks, return_exceptions=True), FLOW_WAIT_TIMEOUT
    )


async def _drain_ha_tasks(tasks: list[asyncio.Task[Any]]) -> None:
    """Drain tasks scheduled by a flow, with a bound for unexpected reloads."""
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks), FLOW_WAIT_TIMEOUT)
    else:
        await asyncio.wait_for(asyncio.sleep(0), FLOW_WAIT_TIMEOUT)


async def _wait_for_runtime_address(entry: Any, address: str) -> None:
    """Wait until HA has finished reloading the entry onto its new address."""
    changed = asyncio.Event()

    def state_changed() -> None:
        runtime_data = getattr(entry, "runtime_data", None)
        client = getattr(runtime_data, "client", None)
        if entry.state is ConfigEntryState.LOADED and client is not None:
            if client.address == address:
                changed.set()

    unsubscribe = entry.async_on_state_change(state_changed)
    try:
        state_changed()
        await asyncio.wait_for(changed.wait(), FLOW_WAIT_TIMEOUT)
    finally:
        unsubscribe()


def _abort_if_running(hass: HomeAssistant, flow_id: str) -> None:
    """Clean up a test flow when its result did not already finish it."""
    try:
        hass.config_entries.flow.async_abort(flow_id)
    except UnknownFlow:
        pass


@pytest.mark.asyncio
async def test_competing_reconfigurations_only_commit_one_target_address(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A losing pending-transition entry retains its registry markers."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.config_flow as flow_module

    target = "11:22:33:44:55:66"
    entries = [
        _make_entry("AA:BB:CC:DD:EE:FF", title="Station One"),
        _make_entry("22:33:44:55:66:77", title="Station Two"),
    ]
    for entry in entries:
        entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entries[1],
        data={
            **entries[1].data,
            CONF_REGISTRY_ID: "pending-target",
            CONF_PREVIOUS_REGISTRY_ID: "stable-source",
            CONF_REPLACE_DEVICE: True,
        },
    )
    second_before = (dict(entries[1].data), entries[1].title, entries[1].unique_id)
    scans = [asyncio.Event(), asyncio.Event()]
    releases = [asyncio.Event(), asyncio.Event()]
    probe_index = 0
    probe_addresses: list[str] = []
    scheduled: list[str] = []

    async def request_scan(_hass: HomeAssistant) -> None:
        return None

    async def probe(_hass: HomeAssistant, **kwargs: Any) -> None:
        nonlocal probe_index
        assert kwargs["address"] == target
        probe_addresses.append(kwargs["address"])
        index = probe_index
        probe_index += 1
        scans[index].set()
        await releases[index].wait()

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda _hass, connectable: [
            SimpleNamespace(
                address=target,
                name="ALLPOWERS R600",
                service_uuids=[SERVICE_UUID],
            )
        ],
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)
    monkeypatch.setattr(
        hass.config_entries,
        "async_schedule_reload",
        lambda entry_id: scheduled.append(entry_id),
    )

    flow_ids = []
    for entry in entries:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "reconfigure", "entry_id": entry.entry_id},
        )
        assert result["type"] == "form"
        flow_ids.append(result["flow_id"])

    submitted = {
        CONF_ADDRESS: target,
        CONF_DEVICE_NAME: "Shared target",
        CONF_DEVICE_CHANGE: "same_device",
    }
    tasks: list[asyncio.Task[Any]] = []
    try:
        first_task = hass.async_create_task(
            hass.config_entries.flow.async_configure(flow_ids[0], submitted)
        )
        tasks.append(first_task)
        await _wait_for_probe(scans[0], first_task)
        second_task = hass.async_create_task(
            hass.config_entries.flow.async_configure(flow_ids[1], submitted)
        )
        tasks.append(second_task)
        await _wait_for_probe(scans[1], second_task)

        releases[0].set()
        first_result = await asyncio.wait_for(first_task, FLOW_WAIT_TIMEOUT)
        assert entries[1].data[CONF_REGISTRY_ID] == "pending-target"
        assert entries[1].data[CONF_PREVIOUS_REGISTRY_ID] == "stable-source"
        assert entries[1].data[CONF_REPLACE_DEVICE] is True
        releases[1].set()
        second_result = await asyncio.wait_for(second_task, FLOW_WAIT_TIMEOUT)

        assert first_result["type"] == "abort"
        assert first_result["reason"] == "reconfigure_successful"
        assert second_result["type"] == "form"
        assert second_result["errors"] == {CONF_ADDRESS: "already_configured"}
        assert entries[0].data[CONF_ADDRESS] == target
        assert entries[0].unique_id == target
        assert entries[1].data == second_before[0]
        assert entries[1].title == second_before[1]
        assert entries[1].unique_id == second_before[2]
        domain_entries = hass.config_entries.async_entries(DOMAIN)
        assert sum(entry.data[CONF_ADDRESS] == target for entry in domain_entries) == 1
        assert sum(entry.unique_id == target for entry in domain_entries) == 1
        assert scheduled == [entries[0].entry_id]
        assert probe_addresses == [target, target]
    finally:
        await _release_and_await_tasks(releases, tasks)
        for flow_id in flow_ids:
            _abort_if_running(hass, flow_id)


@pytest.mark.asyncio
async def test_loaded_competing_reconfigurations_only_create_one_runtime_owner(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: list[tuple[Any, Any]],
    status_frame: bytes,
) -> None:
    """Only the winning loaded-entry flow owns and operates the target."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.config_flow as flow_module
    import custom_components.allpowers_ble.client as client_module

    target = "11:22:33:44:55:66"
    entries = [
        _make_entry("AA:BB:CC:DD:EE:FF", title="Station One"),
        _make_entry("22:33:44:55:66:77", title="Station Two"),
    ]
    for entry in entries:
        entry.add_to_hass(hass)
    addresses = [entry.data[CONF_ADDRESS] for entry in entries]
    target_gatt = _RecordingLifecycleFakeGattClient(status_frame)
    gatts = {
        address: _RecordingLifecycleFakeGattClient(status_frame)
        for address in addresses
    }
    gatts[target] = target_gatt

    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda _hass, address, connectable: SimpleNamespace(address=address),
    )

    async def establish(*args: Any, **kwargs: Any) -> LifecycleFakeGattClient:
        del kwargs
        address = args[1].address
        return gatts[address]

    monkeypatch.setattr(client_module, "establish_connection", establish)
    assert await hass.config_entries.async_setup(entries[0].entry_id)
    assert all(entry.state is ConfigEntryState.LOADED for entry in entries)
    original_clients = [entry.runtime_data.client for entry in entries]
    assert [client.address for client in original_clients] == addresses
    second_before = (dict(entries[1].data), entries[1].title, entries[1].unique_id)

    scans = [asyncio.Event(), asyncio.Event()]
    releases = [asyncio.Event(), asyncio.Event()]
    probe_index = 0
    probe_addresses: list[str] = []
    scheduled: list[str] = []

    async def request_scan(_hass: HomeAssistant) -> None:
        return None

    async def probe(_hass: HomeAssistant, **kwargs: Any) -> None:
        nonlocal probe_index
        assert kwargs["address"] == target
        probe_addresses.append(kwargs["address"])
        index = probe_index
        probe_index += 1
        scans[index].set()
        await releases[index].wait()

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda _hass, connectable: [
            SimpleNamespace(
                address=target,
                name="ALLPOWERS R600",
                service_uuids=[SERVICE_UUID],
            )
        ],
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)
    original_schedule_reload = hass.config_entries.async_schedule_reload

    def schedule_reload(entry_id: str) -> None:
        scheduled.append(entry_id)
        original_schedule_reload(entry_id)

    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", schedule_reload)

    flow_ids = []
    for entry in entries:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "reconfigure", "entry_id": entry.entry_id},
        )
        assert result["type"] == "form"
        flow_ids.append(result["flow_id"])

    submitted = {
        CONF_ADDRESS: target,
        CONF_DEVICE_NAME: "Shared target",
        CONF_DEVICE_CHANGE: "same_device",
    }
    tasks: list[asyncio.Task[Any]] = []
    try:
        first_task = hass.async_create_task(
            hass.config_entries.flow.async_configure(flow_ids[0], submitted)
        )
        tasks.append(first_task)
        await _wait_for_probe(scans[0], first_task)
        second_task = hass.async_create_task(
            hass.config_entries.flow.async_configure(flow_ids[1], submitted)
        )
        tasks.append(second_task)
        await _wait_for_probe(scans[1], second_task)

        winning_reload = asyncio.create_task(
            _wait_for_runtime_address(entries[0], target)
        )
        tasks.append(winning_reload)
        releases[0].set()
        first_result = await asyncio.wait_for(first_task, FLOW_WAIT_TIMEOUT)
        await winning_reload
        assert entries[0].state is ConfigEntryState.LOADED
        assert entries[0].runtime_data.client.address == target
        assert not gatts[addresses[0]].is_connected
        assert target_gatt.is_connected
        assert entries[1].runtime_data.client is original_clients[1]
        assert encode_status_request() in target_gatt.payloads

        def non_status_writes() -> tuple[tuple[int, bytes], ...]:
            status_request = encode_status_request()
            return tuple(
                (id(gatt), payload)
                for gatt in gatts.values()
                for payload in gatt.payloads
                if payload != status_request
            )

        writes_before_loser = non_status_writes()
        loser_tasks: list[asyncio.Task[Any]] = []
        original_create_task = hass.async_create_task

        def record_loser_task(
            target_task: Any,
            name: str | None = None,
            eager_start: bool = True,
        ) -> asyncio.Task[Any]:
            task = original_create_task(target_task, name, eager_start)
            loser_tasks.append(task)
            return task

        monkeypatch.setattr(hass, "async_create_task", record_loser_task)
        releases[1].set()
        second_result = await asyncio.wait_for(second_task, FLOW_WAIT_TIMEOUT)
        await _drain_ha_tasks(loser_tasks)

        assert first_result["type"] == "abort"
        assert first_result["reason"] == "reconfigure_successful"
        assert second_result["type"] == "form"
        assert second_result["errors"] == {CONF_ADDRESS: "already_configured"}
        assert entries[0].data[CONF_ADDRESS] == target
        assert entries[0].unique_id == target
        assert entries[1].data == second_before[0]
        assert entries[1].title == second_before[1]
        assert entries[1].unique_id == second_before[2]
        domain_entries = hass.config_entries.async_entries(DOMAIN)
        assert sum(entry.data[CONF_ADDRESS] == target for entry in domain_entries) == 1
        assert sum(entry.unique_id == target for entry in domain_entries) == 1
        assert scheduled == [entries[0].entry_id]
        assert entries[1].state is ConfigEntryState.LOADED
        assert entries[1].runtime_data.client is original_clients[1]
        assert entries[1].runtime_data.client.address != target
        assert (
            sum(
                entry.state is ConfigEntryState.LOADED
                and entry.runtime_data.client.address == target
                for entry in domain_entries
            )
            == 1
        )
        assert probe_addresses == [target, target]
        assert non_status_writes() == writes_before_loser
    finally:
        await _release_and_await_tasks(releases, tasks)
        for flow_id in flow_ids:
            _abort_if_running(hass, flow_id)
        for entry in entries:
            if entry.state is ConfigEntryState.LOADED:
                await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_reconfigure_rejects_entry_changed_during_submission_scan(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scan suspension cannot hide a new address or registry transition."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.config_flow as flow_module

    original_address = "AA:BB:CC:DD:EE:FF"
    updated_address = "22:33:44:55:66:77"
    entry = _make_entry(
        original_address,
        title="Original station",
        minor_version=CONFIG_ENTRY_MINOR_VERSION,
    )
    entry.add_to_hass(hass)
    scan_started = asyncio.Event()
    release_scan = asyncio.Event()
    scan_count = 0
    probed: list[str] = []
    scheduled: list[str] = []

    async def request_scan(_hass: HomeAssistant) -> None:
        nonlocal scan_count
        scan_count += 1
        if scan_count == 2:
            scan_started.set()
            await release_scan.wait()

    async def probe(_hass: HomeAssistant, **kwargs: Any) -> None:
        probed.append(kwargs["address"])

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda _hass, connectable: [
            SimpleNamespace(
                address=original_address,
                name="ALLPOWERS R600",
                service_uuids=[SERVICE_UUID],
            )
        ],
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)
    monkeypatch.setattr(
        hass.config_entries,
        "async_schedule_reload",
        lambda entry_id: scheduled.append(entry_id),
    )

    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": entry.entry_id},
    )
    assert flow["type"] == "form"
    task = hass.async_create_task(
        hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {
                CONF_ADDRESS: original_address,
                CONF_DEVICE_NAME: "Submitted stale name",
            },
        )
    )
    try:
        await asyncio.wait_for(scan_started.wait(), FLOW_WAIT_TIMEOUT)
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_ADDRESS: updated_address,
                CONF_REGISTRY_ID: "pending-target",
                CONF_PREVIOUS_REGISTRY_ID: "stable-source",
                CONF_REPLACE_DEVICE: True,
            },
            title="Updated station",
            unique_id=updated_address,
        )
        updated_state = (dict(entry.data), entry.title, entry.unique_id)
        release_scan.set()

        result = await asyncio.wait_for(task, FLOW_WAIT_TIMEOUT)
        assert result["type"] == "abort"
        assert result["reason"] == "reconfigure_changed"
        assert (dict(entry.data), entry.title, entry.unique_id) == updated_state
        assert probed == []
        assert scheduled == []
    finally:
        await _release_and_await_tasks([release_scan], [task])
        _abort_if_running(hass, flow["flow_id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("reconfigure_wins", [False, True])
async def test_new_entry_and_reconfigure_race_for_same_address(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    reconfigure_wins: bool,
) -> None:
    """Actual config-entry APIs preserve address exclusivity in either order."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.config_flow as flow_module

    target = "11:22:33:44:55:66"
    existing = _make_entry(
        "AA:BB:CC:DD:EE:FF",
        title="Original station",
        minor_version=CONFIG_ENTRY_MINOR_VERSION,
    )
    existing.add_to_hass(hass)
    original = (dict(existing.data), existing.title, existing.unique_id)
    probe_started = [asyncio.Event(), asyncio.Event()]
    allow_probe = [asyncio.Event(), asyncio.Event()]
    probe_index = 0
    scheduled: list[str] = []

    async def request_scan(_hass: HomeAssistant) -> None:
        return None

    async def probe(_hass: HomeAssistant, **kwargs: Any) -> None:
        nonlocal probe_index
        assert kwargs["address"] == target
        index = probe_index
        probe_index += 1
        probe_started[index].set()
        await allow_probe[index].wait()

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda _hass, connectable: [
            SimpleNamespace(
                address=target,
                name="ALLPOWERS R600",
                service_uuids=[SERVICE_UUID],
            )
        ],
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)
    monkeypatch.setattr(
        hass.config_entries,
        "async_schedule_reload",
        lambda entry_id: scheduled.append(entry_id),
    )

    reconfigure = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": existing.entry_id},
    )
    create = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert reconfigure["type"] == create["type"] == "form"
    tasks: list[asyncio.Task[Any]] = []
    try:
        reconfigure_task = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                reconfigure["flow_id"],
                {
                    CONF_ADDRESS: target,
                    CONF_DEVICE_NAME: "Reconfigured station",
                    CONF_DEVICE_CHANGE: "same_device",
                },
            )
        )
        tasks.append(reconfigure_task)
        await _wait_for_probe(probe_started[0], reconfigure_task)
        create_task = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                create["flow_id"], {CONF_ADDRESS: target}
            )
        )
        tasks.append(create_task)
        await _wait_for_probe(probe_started[1], create_task)

        winner = 0 if reconfigure_wins else 1
        loser = 1 - winner
        allow_probe[winner].set()
        winner_task = reconfigure_task if winner == 0 else create_task
        winner_result = await asyncio.wait_for(winner_task, FLOW_WAIT_TIMEOUT)
        allow_probe[loser].set()
        loser_task = reconfigure_task if loser == 0 else create_task
        loser_result = await asyncio.wait_for(loser_task, FLOW_WAIT_TIMEOUT)

        entries = hass.config_entries.async_entries(DOMAIN)
        assert sum(entry.data[CONF_ADDRESS] == target for entry in entries) == 1
        assert sum(entry.unique_id == target for entry in entries) == 1
        if reconfigure_wins:
            assert winner_result["type"] == "abort"
            assert winner_result["reason"] == "reconfigure_successful"
            assert loser_result["type"] == "abort"
            assert existing.data[CONF_ADDRESS] == target
            surviving_entry = hass.config_entries.async_get_entry(existing.entry_id)
            assert surviving_entry is not None
            assert surviving_entry is existing
            assert scheduled == [existing.entry_id]
        else:
            assert winner_result["type"] == "create_entry"
            assert loser_result["type"] == "form"
            assert loser_result["errors"] == {CONF_ADDRESS: "already_configured"}
            assert (existing.data, existing.title, existing.unique_id) == original
            assert scheduled == []
    finally:
        await _release_and_await_tasks(allow_probe, tasks)
        _abort_if_running(hass, reconfigure["flow_id"])
        _abort_if_running(hass, create["flow_id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("remove_entry", [False, True])
async def test_reconfigure_does_not_commit_to_changed_or_removed_entry(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    remove_entry: bool,
) -> None:
    """A reconfigure cannot overwrite entry state changed during its probe."""
    del enable_custom_integrations
    import custom_components.allpowers_ble.config_flow as flow_module

    target = "11:22:33:44:55:66"
    entry = _make_entry(
        "AA:BB:CC:DD:EE:FF",
        title="Original station",
        minor_version=CONFIG_ENTRY_MINOR_VERSION,
    )
    entry.add_to_hass(hass)
    release_probe = asyncio.Event()
    probe_started = asyncio.Event()
    scheduled: list[str] = []

    async def request_scan(_hass: HomeAssistant) -> None:
        return None

    async def probe(_hass: HomeAssistant, **kwargs: Any) -> None:
        assert kwargs["address"] == target
        probe_started.set()
        await release_probe.wait()

    monkeypatch.setattr(
        flow_module.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        flow_module.bluetooth,
        "async_discovered_service_info",
        lambda _hass, connectable: [
            SimpleNamespace(
                address=target,
                name="ALLPOWERS R600",
                service_uuids=[SERVICE_UUID],
            )
        ],
    )
    monkeypatch.setattr(flow_module, "async_probe_device", probe)
    monkeypatch.setattr(
        hass.config_entries,
        "async_schedule_reload",
        lambda entry_id: scheduled.append(entry_id),
    )

    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reconfigure", "entry_id": entry.entry_id},
    )
    task = hass.async_create_task(
        hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {
                CONF_ADDRESS: target,
                CONF_DEVICE_NAME: "New name",
                CONF_DEVICE_CHANGE: "same_device",
            },
        )
    )
    try:
        await _wait_for_probe(probe_started, task)
        if remove_entry:
            await hass.config_entries.async_remove(entry.entry_id)
        else:
            hass.config_entries.async_update_entry(
                entry,
                data={**entry.data, CONF_DEVICE_NAME: "Updated concurrently"},
                title="Updated concurrently",
            )
        release_probe.set()

        result = await asyncio.wait_for(task, FLOW_WAIT_TIMEOUT)
        if remove_entry:
            assert result["type"] == "abort"
            assert result["reason"] == "reconfigure_entry_removed"
            assert hass.config_entries.async_get_entry(entry.entry_id) is None
        else:
            assert result["type"] == "form"
            assert result["errors"] == {"base": "reconfigure_changed"}
            assert entry.data[CONF_ADDRESS] == "AA:BB:CC:DD:EE:FF"
            assert entry.data[CONF_DEVICE_NAME] == "Updated concurrently"
            assert entry.title == "Updated concurrently"
        assert scheduled == []
    finally:
        await _release_and_await_tasks([release_probe], [task])
        _abort_if_running(hass, flow["flow_id"])
