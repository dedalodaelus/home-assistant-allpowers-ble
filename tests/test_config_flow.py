"""Config-flow discovery, probing, and options tests."""

from __future__ import annotations

from typing import Any

import pytest

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigEntry, ConfigEntryState

from custom_components.allpowers_ble import config_flow
from custom_components.allpowers_ble.client import (
    DeviceNotFoundError,
    ProbeConnectionTimeoutError,
    ProbeGattValidationError,
    ProbeNotificationSetupError,
    ProbeStatusTimeoutError,
    UnsupportedDeviceError,
)
from custom_components.allpowers_ble.hil_probe import (
    REGISTRY_KEY,
    register_flow_candidates,
)
from custom_components.allpowers_ble.const import (
    CONF_DEVICE_IDENTITY_CONFLICT,
    CONF_PREVIOUS_REGISTRY_ID,
    CONF_REGISTRY_ID,
    CONF_REPLACE_DEVICE,
    SERVICE_UUID,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions

from tests.ha_stubs import FakeBleakError
from tests.helpers import ADDRESS, FakeHass


def service_info(
    *,
    name: str = "ALLPOWERS R600",
    address: str = ADDRESS,
    connectable: bool = True,
    service_uuids: list[str] | None = None,
) -> BluetoothServiceInfoBleak:
    """Build a Bluetooth discovery record."""
    return BluetoothServiceInfoBleak(
        name=name,
        address=address,
        rssi=-55,
        service_uuids=service_uuids or [SERVICE_UUID],
        connectable=connectable,
    )


def new_flow() -> config_flow.AllpowersConfigFlow:
    flow = config_flow.AllpowersConfigFlow()
    flow.hass = FakeHass()
    flow.context = {}
    return flow


def test_config_flow_removal_scrubs_probe_state() -> None:
    flow = new_flow()
    flow.flow_id = "removed-flow"
    register_flow_candidates(flow.hass, flow.flow_id, "confirm", [ADDRESS])

    flow.async_remove()

    assert REGISTRY_KEY not in flow.hass.data


def new_reconfigure_flow(
    entry: ConfigEntry[Any],
    *,
    other_entries: list[ConfigEntry[Any]] | None = None,
) -> config_flow.AllpowersConfigFlow:
    flow = new_flow()
    flow.context = {"source": "reconfigure"}
    flow._reconfigure_entry = entry
    flow.hass.config_entries.entries = [entry, *(other_entries or [])]
    return flow


@pytest.mark.asyncio
async def test_bluetooth_discovery_aborts_nonconnectable_and_unsupported() -> None:
    flow = new_flow()
    result = await flow.async_step_bluetooth(service_info(connectable=False))
    assert result == {"type": "abort", "reason": "not_connectable"}

    flow = new_flow()
    result = await flow.async_step_bluetooth(service_info(name="AP S700"))
    assert result == {"type": "abort", "reason": "not_supported"}


@pytest.mark.asyncio
async def test_bluetooth_discovery_opens_confirm_form() -> None:
    flow = new_flow()

    result = await flow.async_step_bluetooth(service_info())

    assert result["type"] == "form"
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"]["name"].endswith(f"({ADDRESS})")
    assert flow.unique_id == ADDRESS
    assert flow.confirm_only


@pytest.mark.asyncio
async def test_confirm_success_creates_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    flow = new_flow()
    flow._discovery_info = service_info()

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs

    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    result = await flow.async_step_confirm({})

    assert result["type"] == "create_entry"
    assert result["title"] == "ALLPOWERS R600 EEFF"
    assert result["data"]["address"] == ADDRESS
    assert result["options"] == ConnectionOptions().as_dict()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (DeviceNotFoundError("no route"), "cannot_connect"),
        (ProbeConnectionTimeoutError(), "connect_timeout"),
        (ProbeGattValidationError("missing gatt"), "gatt_unavailable"),
        (ProbeNotificationSetupError("notify failed"), "notify_failed"),
        (ProbeStatusTimeoutError(), "timeout"),
        (FakeBleakError("radio"), "cannot_connect"),
        (RuntimeError("unexpected"), "unknown"),
    ],
)
async def test_confirm_probe_errors_return_form(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    expected: str,
) -> None:
    flow = new_flow()
    flow._discovery_info = service_info()

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise error

    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    result = await flow.async_step_confirm({})

    assert result["type"] == "form"
    assert result["errors"] == {"base": expected}


@pytest.mark.asyncio
async def test_confirm_unsupported_probe_aborts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flow = new_flow()
    flow._discovery_info = service_info()

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise UnsupportedDeviceError("wrong protocol")

    monkeypatch.setattr(config_flow, "async_probe_device", probe)
    result = await flow.async_step_confirm({})
    assert result == {"type": "abort", "reason": "not_supported"}


@pytest.mark.asyncio
async def test_manual_step_discovers_candidates_and_creates_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flow = new_flow()
    candidate = service_info()
    scans = 0

    async def request_scan(hass: Any) -> None:
        nonlocal scans
        del hass
        scans += 1

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [candidate],
    )

    result = await flow.async_step_user()
    assert scans == 1
    assert result["type"] == "form"
    assert ADDRESS in flow._discovered_devices

    async def probe(*args: Any, **kwargs: Any) -> None:
        del args, kwargs

    monkeypatch.setattr(config_flow, "async_probe_device", probe)
    result = await flow.async_step_user({"address": ADDRESS})
    assert result["type"] == "create_entry"


@pytest.mark.asyncio
async def test_manual_step_aborts_when_no_devices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flow = new_flow()

    async def request_scan(hass: Any) -> None:
        del hass

    monkeypatch.setattr(
        config_flow.bluetooth, "async_request_active_scan", request_scan
    )
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: [],
    )

    result = await flow.async_step_user()
    assert result == {"type": "abort", "reason": "no_devices_found"}


@pytest.mark.asyncio
async def test_manual_step_probe_error_returns_form(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flow = new_flow()
    candidate = service_info()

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
        lambda hass, connectable: [candidate],
    )
    monkeypatch.setattr(config_flow, "async_probe_device", probe)

    initial = await flow.async_step_user()
    assert initial["type"] == "form"

    result = await flow.async_step_user({"address": ADDRESS})

    assert result["type"] == "form"
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}


def test_discover_candidates_skips_current_and_existing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flow = new_flow()
    existing = service_info(address="11:22:33:44:55:66")
    flow._discovered_devices[existing.address] = existing
    candidates = [
        service_info(),
        service_info(address=existing.address),
    ]

    monkeypatch.setattr(flow, "_async_current_ids", lambda include_ignore: [ADDRESS])
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: candidates,
    )

    flow._discover_candidates()

    assert set(flow._discovered_devices) == {existing.address}


def test_candidate_filtering_and_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    flow = new_flow()
    candidates = [
        service_info(),
        service_info(name="AP S300", address="11:22:33:44:55:66"),
        service_info(name="AP S700", address="22:33:44:55:66:77"),
        service_info(
            name="Unrelated",
            address="33:44:55:66:77:88",
            service_uuids=["0000180f-0000-1000-8000-00805f9b34fb"],
        ),
    ]
    monkeypatch.setattr(
        config_flow.bluetooth,
        "async_discovered_service_info",
        lambda hass, connectable: candidates,
    )
    flow._discover_candidates()
    assert set(flow._discovered_devices) == {ADDRESS, "11:22:33:44:55:66"}

    assert config_flow._matches_device(service_info(name="R600", service_uuids=[]))
    assert config_flow._matches_device(service_info(name="AP R600", service_uuids=[]))
    assert config_flow._matches_device(service_info(name="AP S300", service_uuids=[]))
    assert config_flow._matches_device(
        service_info(
            name="VOLIX P1800", service_uuids=["000000ff-0000-1000-8000-00805f9b34fb"]
        )
    )
    assert not config_flow._matches_device(
        service_info(
            name="VOLIX P2400", service_uuids=["000000ff-0000-1000-8000-00805f9b34fb"]
        )
    )
    assert config_flow._matches_device(
        service_info(name="ALLPOWERS X", service_uuids=[])
    )
    assert config_flow._matches_device(service_info(name="Other"))
    assert not config_flow._matches_device(
        service_info(name="Other", service_uuids=["180f"])
    )
    unnamed = service_info(name=None)  # type: ignore[arg-type]
    assert config_flow._display_name(unnamed).startswith("ALLPOWERS")
    assert config_flow._entry_title(unnamed).endswith("EEFF")


@pytest.mark.asyncio
async def test_options_flow_schema_valid_and_invalid_values() -> None:
    entry = ConfigEntry(options=ConnectionOptions().as_dict())
    flow = config_flow.AllpowersOptionsFlow()
    flow.config_entry = entry

    result = await flow.async_step_init()
    assert result["type"] == "form"
    keys = {getattr(key, "key", key) for key in result["data_schema"].schema}
    assert keys == {
        "connection_health",
        "advanced_timing",
        "experimental_controls",
    }

    values = ConnectionOptions(status_interval=15, stale_timeout=31).as_dict()
    result = await flow.async_step_init(values)
    assert result["type"] == "create_entry"
    assert result["data"]["status_interval"] == 15

    invalid = dict(values)
    invalid["stale_timeout"] = 10
    result = await flow.async_step_init(invalid)
    assert result["type"] == "form"
    assert result["errors"] == {
        "stale_timeout": "stale_timeout_must_exceed_status_interval"
    }


@pytest.mark.asyncio
async def test_options_flow_sectioned_payload_is_flattened() -> None:
    entry = ConfigEntry(options=ConnectionOptions().as_dict())
    flow = config_flow.AllpowersOptionsFlow()
    flow.config_entry = entry

    values = ConnectionOptions(
        status_interval=15,
        stale_timeout=31,
        watchdog_timeout=45,
        reconnect_max_delay=90,
        settings_stale_timeout=900,
        settings_keepalive=True,
        settings_keepalive_interval=540,
        enable_car_charger=False,
    ).as_dict()
    result = await flow.async_step_init(
        {
            "connection_health": {
                "status_interval": values["status_interval"],
                "stale_timeout": values["stale_timeout"],
                "watchdog_timeout": values["watchdog_timeout"],
            },
            "advanced_timing": {
                "reconnect_max_delay": values["reconnect_max_delay"],
                "settings_stale_timeout": values["settings_stale_timeout"],
                "settings_keepalive": values["settings_keepalive"],
                "settings_keepalive_interval": values["settings_keepalive_interval"],
            },
            "experimental_controls": {
                "enable_car_charger": values["enable_car_charger"],
            },
        }
    )

    assert result["type"] == "create_entry"
    assert result["data"] == values


@pytest.mark.asyncio
async def test_options_flow_field_level_relationship_errors() -> None:
    entry = ConfigEntry(options=ConnectionOptions().as_dict())
    flow = config_flow.AllpowersOptionsFlow()
    flow.config_entry = entry

    base = ConnectionOptions().as_dict()

    stale_invalid = dict(base)
    stale_invalid["status_interval"] = 30
    stale_invalid["stale_timeout"] = 30
    result = await flow.async_step_init(stale_invalid)
    assert result["errors"] == {
        "stale_timeout": "stale_timeout_must_exceed_status_interval"
    }

    watchdog_invalid = dict(base)
    watchdog_invalid["stale_timeout"] = 45
    watchdog_invalid["watchdog_timeout"] = 45
    result = await flow.async_step_init(watchdog_invalid)
    assert result["errors"] == {
        "watchdog_timeout": "watchdog_timeout_must_exceed_stale_timeout"
    }

    keepalive_invalid = dict(base)
    keepalive_invalid["settings_keepalive"] = True
    keepalive_invalid["settings_stale_timeout"] = 300
    keepalive_invalid["settings_keepalive_interval"] = 300
    result = await flow.async_step_init(keepalive_invalid)
    assert result["errors"] == {
        "settings_stale_timeout": (
            "settings_stale_timeout_must_exceed_keepalive_interval"
        )
    }


@pytest.mark.asyncio
async def test_options_flow_field_level_type_and_missing_errors() -> None:
    entry = ConfigEntry(options=ConnectionOptions().as_dict())
    flow = config_flow.AllpowersOptionsFlow()
    flow.config_entry = entry

    values = ConnectionOptions().as_dict()

    missing_numeric = dict(values)
    missing_numeric.pop("reconnect_max_delay")
    result = await flow.async_step_init(missing_numeric)
    assert result["errors"]["reconnect_max_delay"] == "invalid_number"

    invalid_numeric = dict(values)
    invalid_numeric["status_interval"] = "not-a-number"
    result = await flow.async_step_init(invalid_numeric)
    assert result["errors"]["status_interval"] == "invalid_number"

    invalid_boolean = dict(values)
    invalid_boolean["settings_keepalive"] = 1
    result = await flow.async_step_init(invalid_boolean)
    assert result["errors"]["settings_keepalive"] == "invalid_boolean"


def test_flatten_options_input_ignores_non_mapping_section_values() -> None:
    values = ConnectionOptions().as_dict()
    payload = {
        "connection_health": "not-a-mapping",
        "advanced_timing": ["not", "a", "mapping"],
        "experimental_controls": None,
        **values,
    }

    flattened = config_flow._flatten_options_input(payload)
    assert flattened["status_interval"] == values["status_interval"]
    assert flattened["settings_keepalive"] == values["settings_keepalive"]


def test_get_options_flow() -> None:
    handler = config_flow.AllpowersConfigFlow.async_get_options_flow(ConfigEntry())
    assert isinstance(handler, config_flow.AllpowersOptionsFlow)


@pytest.mark.asyncio
@pytest.mark.parametrize("has_update_listener", [False, True])
@pytest.mark.parametrize("device_change", ["same_device", "replacement"])
async def test_reconfigure_success_updates_existing_entry(
    monkeypatch: pytest.MonkeyPatch,
    has_update_listener: bool,
    device_change: str,
) -> None:
    new_address = "11:22:33:44:55:66"
    entry = ConfigEntry(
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
    assert flow.hass.config_entries.scheduled_reloads == (
        [] if has_update_listener else [entry.entry_id]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [None, "invalid", "collision"])
async def test_reconfigure_rejects_unconfirmed_or_conflicting_registry_transition(
    monkeypatch: pytest.MonkeyPatch, choice: str | None
) -> None:
    entry = ConfigEntry(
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
        config_flow, "async_registry_transition_conflicts", lambda *args: True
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
    assert (entry.data, entry.title, entry.unique_id) == before
    assert flow.hass.config_entries.scheduled_reloads == []


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [None, "invalid", "same_device", "replacement"])
async def test_pending_transition_can_be_recovered_without_changing_address(
    monkeypatch: pytest.MonkeyPatch, choice
):
    entry = ConfigEntry(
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

    async def request_scan(hass):
        del hass

    async def probe(*args, **kwargs):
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
        assert flow.hass.config_entries.scheduled_reloads == []
    else:
        assert result["type"] == "abort"
        assert entry.data[CONF_REPLACE_DEVICE] is (choice == "replacement")
        assert (entry.data[CONF_REGISTRY_ID] == "target") is (choice != "replacement")
        assert entry.data[CONF_PREVIOUS_REGISTRY_ID] == "source"
        assert flow.hass.config_entries.scheduled_reloads == [entry.entry_id]


@pytest.mark.asyncio
async def test_pending_replacement_rollback_restores_source_registry_identity(
    monkeypatch: pytest.MonkeyPatch,
):
    entry = ConfigEntry(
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

    async def request_scan(hass):
        del hass

    async def probe(*args, **kwargs):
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
        config_flow, "async_registry_source_address", lambda *args: ADDRESS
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
    monkeypatch, submit, unloading
):
    entry = ConfigEntry(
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

    async def request_scan(hass):
        del hass

    async def probe(*args, **kwargs):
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
    assert (entry.data, entry.title, entry.unique_id) == before
    assert flow.hass.config_entries.scheduled_reloads == []


@pytest.mark.asyncio
@pytest.mark.parametrize("unloading", [False, True])
async def test_reconfigure_rechecks_unload_state_after_suspended_probe(
    monkeypatch, unloading
):
    entry = ConfigEntry(
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        unique_id=ADDRESS,
    )
    flow = new_reconfigure_flow(entry)
    before = (dict(entry.data), entry.title, entry.unique_id)

    async def request_scan(hass):
        del hass

    async def probe(*args, **kwargs):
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
    assert (entry.data, entry.title, entry.unique_id) == before
    assert flow.hass.config_entries.scheduled_reloads == []


@pytest.mark.asyncio
async def test_reconfigure_duplicate_target_returns_field_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    duplicate_address = "11:22:33:44:55:66"
    entry = ConfigEntry(
        title="ALLPOWERS R600 EEFF",
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        options=ConnectionOptions().as_dict(),
        unique_id=ADDRESS,
        entry_id="entry-primary",
    )
    duplicate = ConfigEntry(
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
async def test_reconfigure_unavailable_target_returns_form_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = ConfigEntry(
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
    entry = ConfigEntry(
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
    entry = ConfigEntry(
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
    entry = ConfigEntry(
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
    entry = ConfigEntry(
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
    entry = ConfigEntry(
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
    assert flow.hass.config_entries.scheduled_reloads == (
        [entry.entry_id] if expected_reload else []
    )


@pytest.mark.asyncio
async def test_reconfigure_same_address_and_title_skips_metadata_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = ConfigEntry(
        title="ALLPOWERS R600 EEFF",
        data={
            "address": ADDRESS,
            "device_name": "ALLPOWERS R600",
            CONF_DEVICE_IDENTITY_CONFLICT: True,
        },
        options=ConnectionOptions().as_dict(),
        unique_id=ADDRESS,
    )
    other = ConfigEntry(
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
    entry = ConfigEntry(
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
    entry = ConfigEntry(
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
    entry = ConfigEntry(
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
    entry = ConfigEntry(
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
    flow.hass = object()
    entry = ConfigEntry(
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        unique_id=ADDRESS,
    )

    assert not flow._is_address_in_use(entry, ADDRESS)


def test_is_address_in_use_checks_multiple_entries() -> None:
    flow = new_flow()
    primary = ConfigEntry(
        data={"address": ADDRESS, "device_name": "ALLPOWERS R600"},
        unique_id=ADDRESS,
        entry_id="entry-primary",
    )
    non_matching = ConfigEntry(
        data={"address": "00:11:22:33:44:55", "device_name": "Other"},
        unique_id="00:11:22:33:44:55",
        entry_id="entry-non-matching",
    )
    matching = ConfigEntry(
        data={"address": "11:22:33:44:55:66", "device_name": "Target"},
        unique_id="11:22:33:44:55:66",
        entry_id="entry-matching",
    )
    flow.hass.config_entries.entries = [primary, non_matching, matching]

    assert flow._is_address_in_use(primary, "11:22:33:44:55:66")
