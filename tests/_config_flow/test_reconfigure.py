"""Config-flow discovery, probing, and options tests."""

from __future__ import annotations

from typing import Any

import pytest
from typing import cast

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble import config_flow
from custom_components.allpowers_ble._config_flow import (
    reconfigure as config_flow_reconfigure,
)
from custom_components.allpowers_ble.client import (
    DeviceNotFoundError,
    UnsupportedDeviceError,
)
from custom_components.allpowers_ble.const import (
    CONF_DEVICE_IDENTITY_CONFLICT,
    CONF_PREVIOUS_REGISTRY_ID,
    CONF_REGISTRY_ID,
    CONF_REPLACE_DEVICE,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions

from tests.ha_stubs import ConfigEntry as StubConfigEntry
from tests.helpers import ADDRESS, FakeHass

from tests._config_flow.support import (
    _config_entry,
    new_flow,
    new_reconfigure_flow,
    service_info,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("has_update_listener", [False, True])
@pytest.mark.parametrize("device_change", ["same_device", "replacement"])
async def test_reconfigure_success_updates_existing_entry(
    monkeypatch: pytest.MonkeyPatch,
    has_update_listener: bool,
    device_change: str,
) -> None:
    new_address = "11:22:33:44:55:66"
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={
            "address": ADDRESS,
            "device_name": "ALLPOWERS R600",
            CONF_DEVICE_IDENTITY_CONFLICT: True,
        },
        options=ConnectionOptions().as_dict(),
        unique_id=ADDRESS,
    )
    if has_update_listener:

        async def listener(hass: Any, config_entry: ConfigEntry[Any]) -> None:
            del hass, config_entry

        entry.add_update_listener(listener)
    flow = new_reconfigure_flow(entry)

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [
            service_info(name="ALLPOWERS R600", address=new_address)
        ],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    result = await flow.async_step_reconfigure()
    assert result["type"] == "form"
    assert result["step_id"] == "reconfigure"

    result = await flow.async_step_reconfigure(
        {
            "address": new_address,
            "device_change": device_change,
            "device_name": "Station Patio",
        }
    )

    assert result == {"type": "abort", "reason": "reconfigure_successful"}
    assert entry.data["address"] == new_address
    assert entry.data["device_name"] == "Station Patio"
    assert entry.data["device_identity"] == "ALLPOWERS R600"
    assert entry.data[CONF_DEVICE_IDENTITY_CONFLICT] is False
    assert entry.unique_id == new_address
    assert entry.title == "Station Patio 5566"
    assert len(entry.data[CONF_REGISTRY_ID]) == 32
    assert entry.data[CONF_PREVIOUS_REGISTRY_ID] == ADDRESS
    assert entry.data[CONF_REPLACE_DEVICE] == (device_change == "replacement")
    assert cast(Any, flow.hass.config_entries).scheduled_reloads == (
        [] if has_update_listener else [entry.entry_id]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [None, "invalid", "collision"])
async def test_reconfigure_rejects_unconfirmed_or_conflicting_registry_transition(
    monkeypatch: pytest.MonkeyPatch, choice: str | None
) -> None:
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        unique_id=ADDRESS,
    )
    flow = new_reconfigure_flow(entry)
    before = (dict(entry.data), entry.title, entry.unique_id)

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        assert choice == "collision"

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth, "async_discovered_service_info", lambda *args, **kw: []
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)
    monkeypatch.setattr(
        config_flow_reconfigure,
        "async_registry_transition_conflicts",
        lambda *args: True,
    )
    result = await flow.async_step_reconfigure(
        {
            "address": "11:22:33:44:55:66",
            "device_name": "Station Patio",
            "device_change": "same_device" if choice == "collision" else choice,
        }
    )
    assert result["type"] == "form"
    assert result["errors"] == (
        {"base": "registry_conflict"}
        if choice == "collision"
        else {"device_change": "device_change_required"}
    )
    assert cast(Any, flow.hass.config_entries).scheduled_reloads == []
    assert (entry.data, entry.title, entry.unique_id) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [None, "invalid", "same_device", "replacement"])
async def test_pending_transition_can_be_recovered_without_changing_address(
    monkeypatch: pytest.MonkeyPatch, choice: str | None
) -> None:
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={
            "address": ADDRESS,
            "device_name": "ALLPOWERS R600",
            CONF_REGISTRY_ID: "target",
            CONF_PREVIOUS_REGISTRY_ID: "source",
            CONF_REPLACE_DEVICE: False,
        },
        unique_id=ADDRESS,
    )
    entry.state = ConfigEntryState.SETUP_ERROR
    flow = new_reconfigure_flow(entry)

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)
    payload = {"address": ADDRESS, "device_name": "ALLPOWERS R600"}
    if choice is not None:
        payload["device_change"] = choice
    result = await flow.async_step_reconfigure(payload)
    if choice == "invalid":
        assert result["errors"] == {"device_change": "device_change_required"}
        assert cast(Any, flow.hass.config_entries).scheduled_reloads == []
    else:
        assert result["type"] == "abort"
        assert entry.data[CONF_REPLACE_DEVICE] is (choice == "replacement")
        assert (entry.data[CONF_REGISTRY_ID] == "target") is (choice != "replacement")
        assert entry.data[CONF_PREVIOUS_REGISTRY_ID] == "source"
        assert cast(Any, flow.hass.config_entries).scheduled_reloads == [entry.entry_id]


@pytest.mark.asyncio
async def test_pending_replacement_rollback_restores_source_registry_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _config_entry(
        title="Replacement",
        data={
            "address": "11:22:33:44:55:66",
            "device_name": "Replacement",
            CONF_REGISTRY_ID: "pending-target",
            CONF_PREVIOUS_REGISTRY_ID: "stable-source",
            CONF_REPLACE_DEVICE: True,
        },
        unique_id="11:22:33:44:55:66",
    )
    flow = new_reconfigure_flow(entry)

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)
    monkeypatch.setattr(
        config_flow_reconfigure,
        "async_registry_source_address",
        lambda *args: ADDRESS,
    )
    result = await flow.async_step_reconfigure(
        {
            "address": ADDRESS,
            "device_name": "ALLPOWERS R600",
            "device_change": "same_device",
        }
    )
    assert result["type"] == "abort"
    assert entry.data[CONF_REGISTRY_ID] == "stable-source"
    assert entry.data[CONF_REPLACE_DEVICE] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("submit", [False, True])
@pytest.mark.parametrize("unloading", [False, True])
async def test_failed_unload_reconfiguration_requires_restart_without_updates(
    monkeypatch: pytest.MonkeyPatch, submit: bool, unloading: bool
) -> None:
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        unique_id=ADDRESS,
    )
    entry.state = (
        ConfigEntryState.UNLOAD_IN_PROGRESS
        if unloading
        else ConfigEntryState.FAILED_UNLOAD
    )
    flow = new_reconfigure_flow(entry)
    before = (dict(entry.data), entry.title, entry.unique_id)

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        pytest.fail("A terminal entry must not open another BLE probe")

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)
    result = await flow.async_step_reconfigure(
        {
            "address": "11:22:33:44:55:66",
            "device_name": "Replacement",
            "device_change": "replacement",
        }
        if submit
        else None
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": entry.state.value}
    assert cast(Any, flow.hass.config_entries).scheduled_reloads == []
    assert (entry.data, entry.title, entry.unique_id) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("unloading", [False, True])
async def test_reconfigure_rechecks_unload_state_after_suspended_probe(
    monkeypatch: pytest.MonkeyPatch, unloading: bool
) -> None:
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        unique_id=ADDRESS,
    )
    flow = new_reconfigure_flow(entry)
    before = (dict(entry.data), entry.title, entry.unique_id)

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        entry.state = (
            ConfigEntryState.UNLOAD_IN_PROGRESS
            if unloading
            else ConfigEntryState.FAILED_UNLOAD
        )

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)
    result = await flow.async_step_reconfigure(
        {
            "address": "11:22:33:44:55:66",
            "device_name": "Replacement",
            "device_change": "replacement",
        }
    )
    assert result["errors"] == {"base": entry.state.value}
    assert cast(Any, flow.hass.config_entries).scheduled_reloads == []
    assert (entry.data, entry.title, entry.unique_id) == before


@pytest.mark.asyncio
async def test_reconfigure_duplicate_target_returns_field_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    duplicate_address = "11:22:33:44:55:66"
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        options=ConnectionOptions().as_dict(),
        unique_id=ADDRESS,
        entry_id="entry-primary",
    )
    duplicate = _config_entry(
        title="ALLPOWERS R600 5566",
        data={"address": duplicate_address, "device_name": "Other"},
        options=ConnectionOptions().as_dict(),
        unique_id=duplicate_address,
        entry_id="entry-duplicate",
    )
    flow = new_reconfigure_flow(entry, other_entries=[duplicate])

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise AssertionError("probe should not run for duplicate targets")

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [
            service_info(name="ALLPOWERS R600", address=duplicate_address)
        ],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    result = await flow.async_step_reconfigure(
        {
            "address": duplicate_address,
            "device_name": "Station Patio",
        }
    )

    assert result["type"] == "form"
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"address": "already_configured"}
    assert entry.data["address"] == ADDRESS
    assert entry.unique_id == ADDRESS


@pytest.mark.asyncio
@pytest.mark.parametrize("interleaving", ["duplicate", "changed", "removed"])
async def test_reconfigure_revalidates_entry_and_address_after_probe(
    monkeypatch: pytest.MonkeyPatch,
    interleaving: str,
) -> None:
    target = "11:22:33:44:55:66"
    entry = _config_entry(
        title="Original station",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        unique_id=ADDRESS,
    )
    flow = new_reconfigure_flow(entry)
    fake_entries = cast(FakeHass, flow.hass).config_entries

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        if interleaving == "duplicate":
            fake_entries.entries.append(
                cast(
                    StubConfigEntry[Any],
                    _config_entry(
                        title="Other station",
                        data={"address": target},
                        unique_id=target,
                        entry_id="other-entry",
                    ),
                )
            )
        elif interleaving == "changed":
            flow.hass.config_entries.async_update_entry(
                entry, title="Updated concurrently"
            )
        else:
            fake_entries.entries.remove(cast(StubConfigEntry[Any], entry))

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth, "async_discovered_service_info", lambda *a, **k: []
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)
    result = await flow.async_step_reconfigure(
        {
            "address": target,
            "device_name": "Changed station",
            "device_change": "replacement",
        }
    )

    assert result["type"] == "form"
    if interleaving == "duplicate":
        assert result["errors"] == {"address": "already_configured"}
        assert entry.data["address"] == ADDRESS
        assert entry.title == "Original station"
        assert entry.unique_id == ADDRESS
    elif interleaving == "changed":
        assert result["errors"] == {"base": "reconfigure_changed"}
        assert entry.data["address"] == ADDRESS
        assert entry.title == "Updated concurrently"
        assert entry.unique_id == ADDRESS
    else:
        assert result["errors"] == {"base": "reconfigure_changed"}
        assert entry.data["address"] == ADDRESS
        assert entry.title == "Original station"
        assert entry.unique_id == ADDRESS
        assert entry not in flow.hass.config_entries.async_entries()
    assert fake_entries.scheduled_reloads == []


@pytest.mark.asyncio
async def test_reconfigure_unavailable_target_returns_form_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        options=ConnectionOptions().as_dict(),
        unique_id=ADDRESS,
    )
    flow = new_reconfigure_flow(entry)

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise DeviceNotFoundError("no route")

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [service_info(name="ALLPOWERS R600")],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    result = await flow.async_step_reconfigure(
        {"address": ADDRESS, "device_name": "ALLPOWERS R600"}
    )

    assert result["type"] == "form"
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.asyncio
async def test_reconfigure_incompatible_target_returns_form_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        options=ConnectionOptions().as_dict(),
        unique_id=ADDRESS,
    )
    flow = new_reconfigure_flow(entry)

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise UnsupportedDeviceError("wrong protocol")

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [service_info(name="ALLPOWERS R600")],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    result = await flow.async_step_reconfigure(
        {"address": ADDRESS, "device_name": "ALLPOWERS R600"}
    )

    assert result["type"] == "form"
    assert result["errors"] == {"base": "not_supported"}


@pytest.mark.asyncio
async def test_reconfigure_cancel_keeps_entry_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        options=ConnectionOptions().as_dict(),
        unique_id=ADDRESS,
    )
    before = (dict(entry.data), entry.title, entry.unique_id)
    flow = new_reconfigure_flow(entry)

    async def request_scan(hass: Any) -> None:
        del hass

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [service_info(name="ALLPOWERS R600")],
    )

    result = await flow.async_step_reconfigure()

    assert result["type"] == "form"
    assert result["step_id"] == "reconfigure"
    assert (entry.data, entry.title, entry.unique_id) == before


@pytest.mark.asyncio
async def test_reconfigure_does_not_modify_migration_or_options_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    new_address = "11:22:33:44:55:66"
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        options={"status_interval": 25.0},
        unique_id=ADDRESS,
        version=1,
        minor_version=0,
    )
    flow = new_reconfigure_flow(entry)

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [
            service_info(name="ALLPOWERS R600", address=new_address)
        ],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    result = await flow.async_step_reconfigure(
        {
            "address": new_address,
            "device_change": "same_device",
            "device_name": "Station Patio",
        }
    )

    assert result == {"type": "abort", "reason": "reconfigure_successful"}
    assert entry.version == 1
    assert entry.minor_version == 0
    assert entry.options == {"status_interval": 25.0}


@pytest.mark.asyncio
async def test_reconfigure_accepts_selected_address_missing_from_discovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing_address = "11:22:33:44:55:66"
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        options=ConnectionOptions().as_dict(),
        unique_id=ADDRESS,
    )
    flow = new_reconfigure_flow(entry)

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    result = await flow.async_step_reconfigure(
        {
            "address": missing_address,
            "device_name": "Station Patio",
            "device_change": "same_device",
        }
    )

    assert result == {"type": "abort", "reason": "reconfigure_successful"}
    assert entry.data["address"] == missing_address


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "expected_reload"),
    [
        (ConfigEntryState.NOT_LOADED, False),
        (ConfigEntryState.SETUP_IN_PROGRESS, False),
        (ConfigEntryState.SETUP_RETRY, True),
        (ConfigEntryState.SETUP_ERROR, True),
    ],
)
async def test_no_op_reconfigure_without_listener_only_recovers_failed_setup(
    monkeypatch: pytest.MonkeyPatch,
    state: ConfigEntryState,
    expected_reload: bool,
) -> None:
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={
            "address": ADDRESS,
            "device_name": "ALLPOWERS R600",
            "device_identity": "ALLPOWERS R600",
        },
        unique_id=ADDRESS,
    )
    entry.state = state
    initial_data = dict(entry.data)
    flow = new_reconfigure_flow(entry)

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth, "async_discovered_service_info", lambda *args, **kw: []
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    result = await flow.async_step_reconfigure(
        {"address": ADDRESS, "device_name": "ALLPOWERS R600"}
    )
    assert result == {"type": "abort", "reason": "reconfigure_successful"}
    assert entry.data == initial_data
    assert cast(Any, flow.hass.config_entries).scheduled_reloads == (
        [entry.entry_id] if expected_reload else []
    )


@pytest.mark.asyncio
async def test_reconfigure_same_address_and_title_skips_metadata_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={
            "address": ADDRESS,
            "device_name": "ALLPOWERS R600",
            CONF_DEVICE_IDENTITY_CONFLICT: True,
        },
        options=ConnectionOptions().as_dict(),
        unique_id=ADDRESS,
    )
    other = _config_entry(
        title="Other",
        data={"address": "11:22:33:44:55:66", "device_name": "Other"},
        options=ConnectionOptions().as_dict(),
        unique_id="11:22:33:44:55:66",
    )
    flow = new_reconfigure_flow(entry, other_entries=[other])

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs

    update_calls: list[dict[str, Any]] = []
    original_update = flow.hass.config_entries.async_update_entry

    def track_update(entry_obj: Any, **kwargs: Any) -> None:
        update_calls.append(dict(kwargs))
        original_update(entry_obj, **kwargs)

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [service_info(name="ALLPOWERS R600")],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)
    monkeypatch.setattr(flow.hass.config_entries, "async_update_entry", track_update)

    result = await flow.async_step_reconfigure(
        {"address": ADDRESS, "device_name": "ALLPOWERS R600"}
    )

    assert result == {"type": "abort", "reason": "reconfigure_successful"}
    assert update_calls == [
        {
            "unique_id": ADDRESS,
            "title": "ALLPOWERS R600 EEFF",
            "data": {
                "address": ADDRESS,
                "device_name": "ALLPOWERS R600",
                "device_identity": "ALLPOWERS R600",
                CONF_DEVICE_IDENTITY_CONFLICT: True,
            },
        }
    ]
    assert entry.data[CONF_DEVICE_IDENTITY_CONFLICT] is True


@pytest.mark.asyncio
async def test_reconfigure_same_address_reuses_active_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        options=ConnectionOptions().as_dict(),
        unique_id=ADDRESS,
    )

    class _RuntimeData:
        class coordinator:
            status_is_fresh = True

    entry.runtime_data = _RuntimeData()
    flow = new_reconfigure_flow(entry)

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise AssertionError("probe should not run when active session is reusable")

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [service_info(name="ALLPOWERS R600")],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    result = await flow.async_step_reconfigure(
        {"address": ADDRESS, "device_name": "Station Patio"}
    )

    assert result == {"type": "abort", "reason": "reconfigure_successful"}
    assert entry.data["address"] == ADDRESS
    assert entry.data["device_name"] == "Station Patio"


@pytest.mark.asyncio
async def test_reconfigure_synthetic_current_device_does_not_promote_display_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _config_entry(
        title="AP R600 V2.0",
        data={"address": ADDRESS, "device_name": "AP R600 V2.0"},
        options=ConnectionOptions().as_dict(),
        unique_id=ADDRESS,
    )

    class _RuntimeData:
        class coordinator:
            status_is_fresh = True

    entry.runtime_data = _RuntimeData()
    flow = new_reconfigure_flow(entry)

    async def request_scan(hass: Any) -> None:
        del hass

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise AssertionError("the reusable active session should skip probing")

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    result = await flow.async_step_reconfigure(
        {"address": ADDRESS, "device_name": "AP R600 V2.0"}
    )

    assert result == {"type": "abort", "reason": "reconfigure_successful"}
    assert entry.data["device_name"] == "AP R600 V2.0"
    assert entry.data["device_identity"] == ""


@pytest.mark.asyncio
async def test_reconfigure_same_address_with_stale_session_runs_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        options=ConnectionOptions().as_dict(),
        unique_id=ADDRESS,
    )

    class _RuntimeData:
        class coordinator:
            status_is_fresh = False

    entry.runtime_data = _RuntimeData()
    flow = new_reconfigure_flow(entry)

    async def request_scan(hass: Any) -> None:
        del hass

    probe_calls = 0

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        nonlocal probe_calls
        probe_calls += 1

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [service_info(name="ALLPOWERS R600")],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    result = await flow.async_step_reconfigure(
        {"address": ADDRESS, "device_name": "Station Patio"}
    )

    assert result == {"type": "abort", "reason": "reconfigure_successful"}
    assert probe_calls == 1


def test_discover_reconfigure_candidates_filters_unsupported_and_non_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _config_entry(
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        unique_id=ADDRESS,
    )
    flow = new_reconfigure_flow(entry)
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [
            service_info(name="Other", service_uuids=["180f"]),
            service_info(name="AP S700", address="11:22:33:44:55:66"),
            service_info(name="ALLPOWERS R600", address="22:33:44:55:66:77"),
        ],
    )

    discovered = flow._discover_reconfigure_candidates(entry)

    assert set(discovered) == {"22:33:44:55:66:77"}


def test_is_address_in_use_without_config_entries_manager_returns_false() -> None:
    flow = new_flow()
    flow.hass = cast(HomeAssistant, object())
    entry = _config_entry(
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        unique_id=ADDRESS,
    )

    assert not flow._is_address_in_use(entry, ADDRESS)


def test_is_address_in_use_checks_multiple_entries() -> None:
    flow = new_flow()
    primary = _config_entry(
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        unique_id=ADDRESS,
        entry_id="entry-primary",
    )
    non_matching = _config_entry(
        data={"address": "00:11:22:33:44:55", "device_name": "Other"},
        unique_id="00:11:22:33:44:55",
        entry_id="entry-non-matching",
    )
    matching = _config_entry(
        data={"address": "11:22:33:44:55:66", "device_name": "Target"},
        unique_id="11:22:33:44:55:66",
        entry_id="entry-matching",
    )
    cast(FakeHass, flow.hass).config_entries.entries = [
        cast(StubConfigEntry[Any], entry) for entry in (primary, non_matching, matching)
    ]

    assert flow._is_address_in_use(primary, "11:22:33:44:55:66")
