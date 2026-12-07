"""Coordinator and Home Assistant entity adapter tests."""

from __future__ import annotations

from dataclasses import replace
from time import monotonic
from typing import Any, cast
from unittest.mock import Mock

import pytest


from custom_components.allpowers_ble import (
    coordinator as coordinator_module,
)
from custom_components.allpowers_ble.entity import (
    AllpowersEntity,
    runtime_model_support,
)
from custom_components.allpowers_ble.const import CONF_ENTITY_ID_PREFIX
from custom_components.allpowers_ble.device_client.options import ConnectionOptions

from tests._coordinator_entities.support import _RegistryDevice, _RegistryStub

from tests.helpers import (
    ADDRESS,
    configured_entry,
    disconnected_snapshot,
    settings,
    snapshot,
)


def test_replacement_default_entity_ids_use_a_persistent_generation_prefix() -> None:
    entry, _, _, _ = configured_entry()
    entity = cast(Any, AllpowersEntity)(entry, "ac_output")
    assert entity.suggested_object_id == getattr(entity, "_attr_name", None)
    entry.data[CONF_ENTITY_ID_PREFIX] = "replacement-generation"
    assert entity.suggested_object_id == "replacement-generation_ac_output"


@pytest.mark.asyncio
async def test_coordinator_lifecycle_and_push_updates() -> None:
    entry, client, coordinator, _ = configured_entry()

    assert coordinator.data == client.snapshot()
    assert coordinator.connected
    assert coordinator.status_is_fresh
    assert coordinator.settings_are_fresh
    assert coordinator.controls_available
    assert coordinator.settings_controls_available

    await coordinator.async_start()
    await coordinator.async_wait_ready(12)
    options = ConnectionOptions(status_interval=15, stale_timeout=31)
    await coordinator.async_apply_options(options)
    assert client.options == options
    assert ("wait_ready", 12) in client.calls

    new_state = replace(client.snapshot(), rssi=-70)
    previous_updates = cast(Any, coordinator).update_count
    client.set_snapshot(new_state)
    assert coordinator.data.rssi == -70
    assert cast(Any, coordinator).update_count == previous_updates + 1
    assert await coordinator._async_update_data() == new_state

    await coordinator.async_shutdown()
    assert client.stopped
    assert client.callback is None
    assert entry.runtime_data.coordinator is coordinator


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_error", [False, True])
async def test_coordinator_shutdown_attempts_client_stop_after_repair_clear_failure(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    stop_error: bool,
) -> None:
    """Best-effort Repair deletion cannot skip or mask mandatory client shutdown."""
    _, client, coordinator, _ = configured_entry()
    repairs = Mock()
    repairs.clear.side_effect = RuntimeError("issue registry unavailable")
    coordinator.set_repairs_manager(repairs)
    await coordinator.async_start()

    original_stop = client.async_stop
    stop_calls = 0

    async def tracked_stop() -> None:
        nonlocal stop_calls
        stop_calls += 1
        if stop_error:
            raise RuntimeError("BLE cleanup failed")
        await original_stop()

    monkeypatch.setattr(client, "async_stop", tracked_stop)

    if stop_error:
        with pytest.raises(RuntimeError, match="BLE cleanup failed"):
            await coordinator.async_shutdown()
    else:
        await coordinator.async_shutdown()

    repairs.clear.assert_called_once_with()
    assert stop_calls == 1
    assert client.callback is None
    assert "Failed to clear ALLPOWERS BLE Repairs during shutdown" in caplog.text
    assert client.stopped == (not stop_error)


def test_coordinator_tracks_terminal_and_functional_runtime_recovery() -> None:
    _, client, coordinator, _ = configured_entry()
    repairs = Mock()
    coordinator.set_repairs_manager(repairs)

    client.runtime_failure_reason = "repeated unexpected task failures"
    client.callback()

    repairs.runtime_task_failed.assert_called_once_with()
    assert repairs.runtime_task_recovered.call_count == 0

    client.runtime_failure_reason = None
    client.functional_recovery_count = 1
    client.callback()

    assert repairs.evaluate.call_count == 2
    repairs.runtime_task_failed.assert_called_once_with()
    repairs.runtime_task_recovered.assert_called_once_with()
    assert coordinator._functional_recovery_count == 1


def test_coordinator_logs_and_contains_repair_and_registry_failures(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, client, coordinator, _ = configured_entry()
    repairs = Mock()
    repairs.evaluate.side_effect = RuntimeError("issue registry unavailable")
    repairs.runtime_task_failed.side_effect = RuntimeError("issue registry unavailable")
    coordinator.set_repairs_manager(repairs)

    def fail_metadata_refresh() -> None:
        raise RuntimeError("device registry unavailable")

    monkeypatch.setattr(
        coordinator,
        "_async_refresh_device_registry_metadata",
        fail_metadata_refresh,
    )
    client.runtime_failure_reason = "terminal runtime failure"

    client.callback()

    assert "Failed to evaluate ALLPOWERS BLE Repairs" in caplog.text
    assert "Home Assistant issue registry may be unavailable" in caplog.text
    assert "Failed to refresh ALLPOWERS BLE device registry metadata" in caplog.text
    repairs.runtime_task_failed.assert_called_once_with()


def test_coordinator_retries_failed_runtime_repair_dismissal(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, client, coordinator, _ = configured_entry()
    repairs = Mock()
    repairs.runtime_task_recovered.side_effect = RuntimeError(
        "issue registry unavailable"
    )
    coordinator.set_repairs_manager(repairs)
    client.functional_recovery_count = 1

    client.callback()
    client.callback()

    assert repairs.runtime_task_recovered.call_count == 2
    assert coordinator._functional_recovery_count == 0
    assert "Unable to dismiss the recovered ALLPOWERS BLE Repair" in caplog.text


def test_validated_registry_version_accepts_only_bcd_and_non_zero() -> None:
    assert coordinator_module._validated_registry_version("1.2", 0x12) == "1.2"
    assert coordinator_module._validated_registry_version(" 3.4 ", 0x34) == "3.4"


def test_runtime_support_uses_session_revision_and_conflict_snapshot() -> None:
    _, client, coordinator, _ = configured_entry()
    client.set_snapshot(
        replace(
            client.snapshot(),
            settings_monotonic=monotonic() - 1000,
            session_hardware_version="0.3",
            session_raw_hardware_version=0x03,
        )
    )

    support = runtime_model_support(coordinator)
    assert not coordinator.settings_are_fresh
    assert support.capabilities.write_output_controls
    assert support.capabilities.write_settings_controls

    client.set_snapshot(replace(client.snapshot(), identity_conflicted=True))
    conflicted_support = runtime_model_support(coordinator)
    assert conflicted_support.classification == "identity_conflict"
    assert not conflicted_support.capabilities.write_output_controls
    assert not conflicted_support.capabilities.write_settings_controls
    assert coordinator_module._validated_registry_version("", 0x12) is None
    assert coordinator_module._validated_registry_version(None, 0x12) is None
    assert coordinator_module._validated_registry_version("0xAF", 0xAF) is None
    assert coordinator_module._validated_registry_version("0.0", 0x00) is None


def test_coordinator_registry_refresh_returns_early_without_address_or_device(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry, client, coordinator, hass = configured_entry()

    entry.data["address"] = ""
    coordinator = cast(Any, coordinator_module.AllpowersCoordinator)(
        hass, entry, client
    )
    client.set_snapshot(
        replace(
            client.snapshot(),
            settings=settings(),
            settings_monotonic=monotonic(),
        )
    )
    entry.data["address"] = ADDRESS
    monkeypatch.delattr(coordinator_module.dr, "async_get")
    coordinator = cast(Any, coordinator_module.AllpowersCoordinator)(
        hass, entry, client
    )
    coordinator._async_refresh_device_registry_metadata()

    registry = _RegistryStub({})
    monkeypatch.setattr(
        coordinator_module.dr,
        "async_get",
        lambda hass: registry,
        raising=False,
    )
    coordinator._async_refresh_device_registry_metadata()
    assert registry.updates == []


def test_coordinator_refreshes_registry_metadata_once_per_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = replace(snapshot(), settings=None, settings_monotonic=None)
    entry, client, _, _ = configured_entry(state=start)
    registry = _RegistryStub(
        {
            ADDRESS: _RegistryDevice("dev-1", hw_version=None, sw_version=None),
        }
    )
    monkeypatch.setattr(
        coordinator_module.dr,
        "async_get",
        lambda hass: registry,
        raising=False,
    )

    client.set_snapshot(
        replace(
            start,
            settings=settings(),
            settings_monotonic=monotonic(),
        )
    )
    assert registry.updates == [("dev-1", {"hw_version": "0.3", "sw_version": "3.4"})]

    client.set_snapshot(
        replace(
            client.snapshot(),
            rssi=-70,
        )
    )
    assert len(registry.updates) == 1

    client.set_snapshot(
        replace(
            client.snapshot(),
            settings=settings(
                hardware_version="1.3",
                firmware_version="3.5",
                raw_hardware_version=0x13,
                raw_firmware_version=0x35,
            ),
            settings_monotonic=monotonic(),
        )
    )
    assert registry.updates[-1] == (
        "dev-1",
        {"hw_version": "1.3", "sw_version": "3.5"},
    )


def test_coordinator_does_not_overwrite_valid_registry_values_with_invalid_versions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry, client, _, _ = configured_entry()
    registry = _RegistryStub(
        {
            ADDRESS: _RegistryDevice("dev-1", hw_version="0.3", sw_version="3.4"),
        }
    )
    monkeypatch.setattr(
        coordinator_module.dr,
        "async_get",
        lambda hass: registry,
        raising=False,
    )

    client.set_snapshot(
        replace(
            client.snapshot(),
            settings=settings(
                hardware_version="0xAF",
                firmware_version="0xFF",
                raw_hardware_version=0xAF,
                raw_firmware_version=0xFF,
            ),
            settings_monotonic=monotonic(),
        )
    )
    assert registry.updates == []

    client.set_snapshot(
        replace(
            client.snapshot(),
            settings=settings(
                hardware_version="0xAF",
                firmware_version="3.5",
                raw_hardware_version=0xAF,
                raw_firmware_version=0x35,
            ),
            settings_monotonic=monotonic(),
        )
    )
    assert registry.updates == [("dev-1", {"sw_version": "3.5"})]


def test_coordinator_registry_refresh_is_isolated_per_entry_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry_a, client_a, _, _ = configured_entry()
    entry_b, client_b, _, hass_b = configured_entry()
    entry_b.data["address"] = "11:22:33:44:55:66"
    cast(Any, coordinator_module.AllpowersCoordinator)(hass_b, entry_b, client_b)
    registry = _RegistryStub(
        {
            ADDRESS: _RegistryDevice("dev-a", hw_version=None, sw_version=None),
            "11:22:33:44:55:66": _RegistryDevice(
                "dev-b", hw_version=None, sw_version=None
            ),
        }
    )
    monkeypatch.setattr(
        coordinator_module.dr,
        "async_get",
        lambda hass: registry,
        raising=False,
    )

    client_a.set_snapshot(replace(client_a.snapshot(), settings=settings()))
    assert registry.updates == [("dev-a", {"hw_version": "0.3", "sw_version": "3.4"})]

    client_b.set_snapshot(
        replace(
            client_b.snapshot(),
            settings=settings(
                hardware_version="2.1",
                firmware_version="4.0",
                raw_hardware_version=0x21,
                raw_firmware_version=0x40,
            ),
        )
    )
    assert registry.updates[-1] == (
        "dev-b",
        {"hw_version": "2.1", "sw_version": "4.0"},
    )


def test_coordinator_rejects_cached_or_stale_state() -> None:
    _, client, coordinator, _ = configured_entry(state=disconnected_snapshot())
    assert not coordinator.status_is_fresh
    assert not coordinator.settings_are_fresh
    assert not coordinator.controls_available
    assert not coordinator.settings_controls_available

    stale = replace(
        snapshot(),
        status_monotonic=monotonic() - client.options.stale_timeout - 1,
        settings_monotonic=(monotonic() - client.options.settings_stale_timeout - 1),
    )
    client.set_snapshot(stale)
    assert not coordinator.status_is_fresh
    assert not coordinator.settings_are_fresh
