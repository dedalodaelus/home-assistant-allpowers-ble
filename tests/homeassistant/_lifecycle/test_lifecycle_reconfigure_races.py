"""Real Home Assistant regressions for concurrent reconfiguration flows."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.const import CONF_ADDRESS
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
from tests.homeassistant._lifecycle.support import _make_entry

pytestmark = pytest.mark.homeassistant


async def _wait_for_probe(event: asyncio.Event, task: asyncio.Task[Any]) -> None:
    """Surface a completed flow if it returns before reaching its held probe."""
    event_task = asyncio.create_task(event.wait())
    done, _ = await asyncio.wait(
        (event_task, task), return_when=asyncio.FIRST_COMPLETED
    )
    if task in done:
        event_task.cancel()
        await asyncio.gather(event_task, return_exceptions=True)
        await task
        raise AssertionError("flow completed without entering its probe")
    await event_task


@pytest.mark.asyncio
async def test_competing_reconfigurations_only_commit_one_target_address(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second real HA flow rechecks ownership after both probes suspend."""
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
    scheduled: list[str] = []

    async def request_scan(_hass: HomeAssistant) -> None:
        return None

    async def probe(_hass: HomeAssistant, **kwargs: Any) -> None:
        nonlocal probe_index
        assert kwargs["address"] == target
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
    first_task = hass.async_create_task(
        hass.config_entries.flow.async_configure(flow_ids[0], submitted)
    )
    await _wait_for_probe(scans[0], first_task)
    second_task = hass.async_create_task(
        hass.config_entries.flow.async_configure(flow_ids[1], submitted)
    )
    await _wait_for_probe(scans[1], second_task)

    releases[0].set()
    first_result = await first_task
    releases[1].set()
    second_result = await second_task

    assert first_result["type"] == "abort"
    assert first_result["reason"] == "reconfigure_successful"
    assert second_result["type"] == "form"
    assert second_result["errors"] == {CONF_ADDRESS: "already_configured"}
    assert entries[0].data[CONF_ADDRESS] == target
    assert entries[0].unique_id == target
    assert entries[1].data == second_before[0]
    assert entries[1].title == second_before[1]
    assert entries[1].unique_id == second_before[2]
    assert (
        sum(
            entry.data[CONF_ADDRESS] == target
            for entry in hass.config_entries.async_entries(DOMAIN)
        )
        == 1
    )
    assert scheduled == [entries[0].entry_id]
    hass.config_entries.flow.async_abort(flow_ids[1])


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
    await _wait_for_probe(probe_started[0], reconfigure_task)
    create_task = hass.async_create_task(
        hass.config_entries.flow.async_configure(
            create["flow_id"], {CONF_ADDRESS: target}
        )
    )
    await _wait_for_probe(probe_started[1], create_task)

    winner = 0 if reconfigure_wins else 1
    loser = 1 - winner
    allow_probe[winner].set()
    winner_result = await (reconfigure_task if winner == 0 else create_task)
    allow_probe[loser].set()
    loser_result = await (reconfigure_task if loser == 0 else create_task)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert sum(entry.data[CONF_ADDRESS] == target for entry in entries) == 1
    if reconfigure_wins:
        assert winner_result["type"] == "abort"
        assert winner_result["reason"] == "reconfigure_successful"
        assert loser_result["type"] == "abort"
        assert existing.data[CONF_ADDRESS] == target
        assert scheduled == [existing.entry_id]
    else:
        assert winner_result["type"] == "create_entry"
        assert loser_result["type"] == "form"
        assert loser_result["errors"] == {CONF_ADDRESS: "already_configured"}
        assert (existing.data, existing.title, existing.unique_id) == original
        assert scheduled == []
        hass.config_entries.flow.async_abort(reconfigure["flow_id"])
    assert all(getattr(entry, "runtime_data", None) is None for entry in entries)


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

    result = await task
    assert result["type"] == "form"
    assert result["errors"] == {"base": "reconfigure_changed"}
    assert scheduled == []
    if remove_entry:
        assert hass.config_entries.async_get_entry(entry.entry_id) is None
    else:
        assert entry.data[CONF_ADDRESS] == "AA:BB:CC:DD:EE:FF"
        assert entry.data[CONF_DEVICE_NAME] == "Updated concurrently"
        assert entry.title == "Updated concurrently"
    hass.config_entries.flow.async_abort(flow["flow_id"])
