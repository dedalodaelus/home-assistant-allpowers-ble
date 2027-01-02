"""Home Assistant Repairs behavior for persistent actionable failures."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

from bleak.backends.device import BLEDevice

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.const import CONF_ADDRESS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.allpowers_ble.const import DOMAIN
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.coordinator import AllpowersCoordinator
from custom_components.allpowers_ble.device_client.models import (
    AllpowersSnapshot,
    ConnectionFailureOutcome,
)
from custom_components.allpowers_ble.repairs import AllpowersRepairsManager

from tests.helpers import snapshot
from tests.homeassistant._lifecycle.support import LifecycleFakeGattClient

pytestmark = pytest.mark.homeassistant


class RepairFakeClient:
    """Integration-facing fake BLE client for Repairs state transitions."""

    instances: list[RepairFakeClient] = []
    default_state = snapshot()
    ready_failures = 0

    def __init__(
        self,
        *,
        hass: HomeAssistant,
        address: str,
        advertised_name: str,
        device_identity: str,
        model_identity_callback: Callable[[str], None] | None,
        options: ConnectionOptions,
        identity_conflicted: bool = False,
        identity_conflict_callback: Callable[[bool], None] | None = None,
        passive_hint: bool = False,
        passive_hint_callback: Callable[[bool], None] | None = None,
        config_entry_id: str | None = None,
    ) -> None:
        del hass, config_entry_id
        del passive_hint, passive_hint_callback
        self.address = address
        self.options = options
        self._snapshot = replace(
            RepairFakeClient.default_state,
            advertised_name=advertised_name,
            model_identity=device_identity,
        )
        self.callback: Callable[[], None] | None = None
        self.runtime_failure_reason: str | None = None
        self.functional_recovery_count = 0
        self.write_authority_revoked = False
        RepairFakeClient.instances.append(self)

    def set_update_callback(self, callback: Callable[[], None] | None) -> None:
        self.callback = callback

    def revoke_write_authority(self) -> None:
        if self.write_authority_revoked:
            return
        self.write_authority_revoked = True
        if self.callback is not None:
            self.callback()

    def snapshot(self) -> AllpowersSnapshot:
        return self._snapshot

    def set_snapshot(self, value: AllpowersSnapshot) -> None:
        self._snapshot = value
        if self.callback is not None:
            self.callback()

    def set_runtime_failure(self, reason: str) -> None:
        self.runtime_failure_reason = reason
        if self.callback is not None:
            self.callback()

    def complete_functional_recovery(self) -> None:
        self.runtime_failure_reason = None
        self.functional_recovery_count += 1
        if self.callback is not None:
            self.callback()

    def update_advertisement(self, service_info: BluetoothServiceInfoBleak) -> None:
        del service_info

    async def async_start(self) -> None:
        return None

    async def async_stop(self) -> None:
        return None

    async def async_wait_ready(self, timeout: float) -> None:
        del timeout
        if RepairFakeClient.ready_failures:
            RepairFakeClient.ready_failures -= 1
            raise TimeoutError("injected first-status timeout")

    async def async_apply_options(self, options: ConnectionOptions) -> None:
        self.options = options


@pytest.fixture(autouse=True)
def reset_repair_client() -> None:
    RepairFakeClient.instances.clear()
    RepairFakeClient.default_state = snapshot()
    RepairFakeClient.ready_failures = 0


@pytest.fixture
def bluetooth_callbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch Bluetooth APIs used by setup_entry."""

    from homeassistant.components import bluetooth

    monkeypatch.setattr(
        bluetooth,
        "async_ble_device_from_address",
        lambda hass, address, connectable: object(),
    )
    monkeypatch.setattr(
        bluetooth,
        "async_register_callback",
        lambda *args, **kwargs: lambda: None,
    )


def _make_entry(address: str, *, title: str) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=address,
        version=1,
        minor_version=1,
        title=title,
        data={CONF_ADDRESS: address, "device_name": title.replace(" AABB", "")},
        options=ConnectionOptions().as_dict(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("configuration", "expect_repair"),
    (
        pytest.param({DOMAIN: {}}, True, id="yaml-domain-configured"),
        pytest.param({}, False, id="no-domain-configured"),
    ),
)
async def test_config_entry_only_yaml_setup_creates_home_assistant_repair(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    configuration: dict[str, Any],
    expect_repair: bool,
) -> None:
    """Real Home Assistant reports YAML setup without creating an entry."""
    del enable_custom_integrations
    await async_setup_component(hass, DOMAIN, configuration)
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(
        "homeassistant", f"config_entry_only_{DOMAIN}"
    )
    assert (issue is not None) is expect_repair
    assert hass.config_entries.async_entries(DOMAIN) == []


@pytest.mark.asyncio
async def test_persistent_no_route_repair_deduplicates_and_dismisses(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    """Drive completed connection attempts through the real client and registry."""
    from custom_components.allpowers_ble import client as client_module

    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(address, title="ALLPOWERS R600 AABB")
    entry.add_to_hass(hass)
    route: BLEDevice | None = None
    gatt = LifecycleFakeGattClient(status_frame)
    entered, finish_connect, retry, recovered = (asyncio.Event() for _ in range(4))
    attempts_done: asyncio.Queue[int] = asyncio.Queue()
    connector_calls = 0

    async def connect(*args: Any, **kwargs: Any) -> Any:
        nonlocal connector_calls
        connector_calls += 1
        if connector_calls == 1:
            entered.set()
            await finish_connect.wait()
            # Same exception and wording as no route, but after route selection.
            raise client_module.DeviceNotFoundError("No connectable Bluetooth route")
        return gatt

    monkeypatch.setattr(client_module, "establish_connection", connect)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *_args, **_kwargs: route,
    )
    client = client_module.AllpowersBLEClient(
        hass=hass,
        address=address,
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    coordinator = AllpowersCoordinator(hass, entry, client)
    coordinator.set_repairs_manager(
        AllpowersRepairsManager(
            hass,
            entry_id=entry.entry_id,
            entry_title=entry.title,
            initial_snapshot=client.snapshot(),
        )
    )

    async def wait_for_retry(**_kwargs: Any) -> bool:
        attempts_done.put_nowait(client.snapshot().statistics.connection_attempts)
        await retry.wait()
        retry.clear()
        return False

    def observe_recovery() -> None:
        if coordinator.data.connected and coordinator.data.connection_failure is None:
            recovered.set()

    async def publish_updates() -> None:
        for rssi in (-45, -70, -55):
            client.update_advertisement(
                SimpleNamespace(name="ALLPOWERS R600", rssi=rssi)
            )
        await coordinator.async_apply_options(ConnectionOptions(status_interval=25))

    monkeypatch.setattr(client, "_wait_for_retry_trigger", wait_for_retry)
    unsubscribe = coordinator.async_add_listener(observe_recovery)
    issue_id = f"{entry.entry_id}_persistent_no_route"
    registry = ir.async_get(hass)
    task = asyncio.create_task(client._connection_loop())
    try:
        async with asyncio.timeout(5):
            assert await attempts_done.get() == 1
            assert (
                client.snapshot().last_error == "DeviceNotFoundError: device_selection"
            )
            assert connector_calls == 0
            await publish_updates()
            assert registry.async_get_issue(DOMAIN, issue_id) is None

            route = BLEDevice(address, "ALLPOWERS R600", {})
            retry.set()
            await entered.wait()
            assert client.snapshot().statistics.connection_attempts == 2
            assert attempts_done.empty()
            await publish_updates()
            assert registry.async_get_issue(DOMAIN, issue_id) is None
            finish_connect.set()
            assert await attempts_done.get() == 2
            assert (
                client.snapshot().last_error == "DeviceNotFoundError: gatt_connection"
            )

            route = None
            for number in range(3, 5):
                retry.set()
                assert await attempts_done.get() == number
                assert registry.async_get_issue(DOMAIN, issue_id) is None
            retry.set()
            assert await attempts_done.get() == 5
            first_issue = registry.async_get_issue(DOMAIN, issue_id)
            assert first_issue is not None and not first_issue.is_fixable
            registry.async_ignore(DOMAIN, issue_id, True)
            retry.set()
            assert await attempts_done.get() == 6
            ignored = registry.async_get_issue(DOMAIN, issue_id)
            assert ignored is not None and ignored.dismissed_version is not None

            ir.async_delete_issue(hass, DOMAIN, issue_id)
            await publish_updates()
            assert registry.async_get_issue(DOMAIN, issue_id) is None
            retry.set()
            assert await attempts_done.get() == 7
            assert registry.async_get_issue(DOMAIN, issue_id) is not None
            registry.async_ignore(DOMAIN, issue_id, True)

            route = BLEDevice(address, "ALLPOWERS R600", {})
            retry.set()
            await recovered.wait()
            assert connector_calls == 2
            assert gatt.writes == 1
            assert coordinator.status_is_fresh
            assert registry.async_get_issue(DOMAIN, issue_id) is None

            route = None
            await client.async_reconnect("manual")
            assert await attempts_done.get() == 8
            for number in range(9, 12):
                retry.set()
                assert await attempts_done.get() == number
                assert (registry.async_get_issue(DOMAIN, issue_id) is not None) == (
                    number == 11
                )
            new_issue = registry.async_get_issue(DOMAIN, issue_id)
            assert new_issue is not None and new_issue.dismissed_version is None
            assert connector_calls == 2
            assert gatt.writes == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        unsubscribe()
        await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_cancelled_route_attempt_preserves_completed_no_route_outcome(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
) -> None:
    """An in-flight cancellation cannot replace a completed no-route outcome."""
    from custom_components.allpowers_ble import client as client_module

    address = "AA:BB:CC:DD:EE:FF"
    entry = _make_entry(address, title="ALLPOWERS R600 AABB")
    entry.add_to_hass(hass)
    route: BLEDevice | None = None
    entered, retry, hold = (asyncio.Event() for _ in range(3))
    attempts_done: asyncio.Queue[int] = asyncio.Queue()

    async def connect(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        entered.set()
        await hold.wait()
        return LifecycleFakeGattClient(status_frame)

    monkeypatch.setattr(client_module, "establish_connection", connect)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *_args, **_kwargs: route,
    )
    client = client_module.AllpowersBLEClient(
        hass=hass,
        address=address,
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    coordinator = AllpowersCoordinator(hass, entry, client)
    coordinator.set_repairs_manager(
        AllpowersRepairsManager(
            hass,
            entry_id=entry.entry_id,
            entry_title=entry.title,
            initial_snapshot=client.snapshot(),
        )
    )

    async def wait_for_retry(**_kwargs: Any) -> bool:
        attempts_done.put_nowait(client.snapshot().statistics.connection_attempts)
        await retry.wait()
        retry.clear()
        return False

    monkeypatch.setattr(client, "_wait_for_retry_trigger", wait_for_retry)
    issue_id = f"{entry.entry_id}_persistent_no_route"
    task = asyncio.create_task(client._connection_loop())
    try:
        async with asyncio.timeout(5):
            assert await attempts_done.get() == 1
            completed = client.snapshot().connection_failure
            assert completed == ConnectionFailureOutcome(1, "no_route")
            assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
            route = BLEDevice(address, "ALLPOWERS R600", {})
            retry.set()
            await entered.wait()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert client.snapshot().connection_failure == completed
            assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_watchdog_repair_persists_then_dismisses_when_fresh(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: None,
) -> None:
    """Repeated watchdog resets raise a Repair that clears once status is fresh."""
    del enable_custom_integrations
    del bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", RepairFakeClient)

    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 AABB")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    client = RepairFakeClient.instances[-1]
    issue_id = f"{entry.entry_id}_repeated_watchdog_resets"
    registry = ir.async_get(hass)

    unstable = replace(
        client.snapshot(),
        connected=False,
        statistics=replace(client.snapshot().statistics, watchdog_resets=4),
    )
    client.set_snapshot(unstable)
    await hass.async_block_till_done()
    issue = registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None and not issue.is_fixable

    ir.async_delete_issue(hass, DOMAIN, issue_id)
    client.set_snapshot(unstable)
    assert registry.async_get_issue(DOMAIN, issue_id) is None

    unstable = replace(
        unstable, statistics=replace(unstable.statistics, watchdog_resets=5)
    )
    client.set_snapshot(unstable)
    assert registry.async_get_issue(DOMAIN, issue_id) is not None

    stable = replace(unstable, connected=True)
    client.set_snapshot(stable)
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.asyncio
async def test_repairs_cleanup_on_reload_unload_and_multiple_entries(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: None,
) -> None:
    """Repairs are entry-scoped, survive dedupe, and are cleaned on reload/unload."""
    del enable_custom_integrations
    del bluetooth_callbacks
    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", RepairFakeClient)

    entry_a = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 AABB")
    entry_b = _make_entry("11:22:33:44:55:66", title="ALLPOWERS S300 5566")
    entry_a.add_to_hass(hass)
    entry_b.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry_a.entry_id)
    if entry_b.state is ConfigEntryState.NOT_LOADED:
        assert await hass.config_entries.async_setup(entry_b.entry_id)
    await hass.async_block_till_done()

    by_address = {
        client.address.upper(): client for client in RepairFakeClient.instances
    }
    issue_a = f"{entry_a.entry_id}_persistent_no_route"
    issue_b = f"{entry_b.entry_id}_persistent_no_route"
    registry = ir.async_get(hass)

    disconnected_a = replace(
        by_address["AA:BB:CC:DD:EE:FF"].snapshot(),
        connected=False,
        last_error="DeviceNotFoundError: no route",
    )
    disconnected_b = replace(
        by_address["11:22:33:44:55:66"].snapshot(),
        connected=False,
        last_error="DeviceNotFoundError: no route",
    )

    for generation in range(1, 4):
        for disconnected, client in (
            (disconnected_a, by_address["AA:BB:CC:DD:EE:FF"]),
            (disconnected_b, by_address["11:22:33:44:55:66"]),
        ):
            client.set_snapshot(
                replace(
                    disconnected,
                    last_error=f"Reworded diagnostic {generation}",
                    connection_failure=ConnectionFailureOutcome(generation, "no_route"),
                )
            )
    await hass.async_block_till_done()

    assert registry.async_get_issue(DOMAIN, issue_a) is not None
    assert registry.async_get_issue(DOMAIN, issue_b) is not None

    assert await hass.config_entries.async_reload(entry_a.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, issue_a) is None
    assert registry.async_get_issue(DOMAIN, issue_b) is not None

    assert await hass.config_entries.async_unload(entry_b.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, issue_b) is None


@pytest.mark.asyncio
async def test_runtime_failure_repair_survives_failed_reload_and_setup_retry(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    bluetooth_callbacks: None,
) -> None:
    """Only functional recovery or entry removal clears the terminal Repair."""
    del enable_custom_integrations, bluetooth_callbacks
    from datetime import UTC, datetime, timedelta
    from pytest_homeassistant.common import async_fire_time_changed

    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED

    import custom_components.allpowers_ble.client as client_module

    monkeypatch.setattr(client_module, "AllpowersBLEClient", RepairFakeClient)
    entry = _make_entry("AA:BB:CC:DD:EE:FF", title="ALLPOWERS R600 AABB")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    first_client = RepairFakeClient.instances[-1]
    issue_id = f"{entry.entry_id}_unexpected_runtime_task_failure"
    registry = ir.async_get(hass)
    first_client.set_runtime_failure("maintenance failed three times")
    await hass.async_block_till_done()
    issue = registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert not issue.is_fixable

    RepairFakeClient.ready_failures = 1
    assert not await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, issue_id) is not None

    if entry.state is ConfigEntryState.SETUP_RETRY:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        async_fire_time_changed(hass, datetime.now(UTC) + timedelta(seconds=60))
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert registry.async_get_issue(DOMAIN, issue_id) is not None
    RepairFakeClient.instances[-1].complete_functional_recovery()
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, issue_id) is None

    RepairFakeClient.instances[-1].set_runtime_failure("terminal again")
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, issue_id) is not None
    assert await hass.config_entries.async_remove(entry.entry_id) == {
        "require_restart": False
    }
    assert registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.asyncio
async def test_repairs_platform_refuses_to_resolve_legacy_fixable_issue(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A legacy fixable record cannot silently disappear through Core's fallback."""
    from homeassistant.data_entry_flow import FlowResultType

    del enable_custom_integrations
    assert await async_setup_component(hass, "repairs", {})
    assert await async_setup_component(hass, DOMAIN, {})
    issue_id = "legacy_persistent_no_route"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="persistent_no_route",
    )
    flow_manager = repairs_flow_manager(hass)
    assert flow_manager is not None
    result = await flow_manager.async_init(DOMAIN, context={"issue_id": issue_id})
    if result["type"] is FlowResultType.FORM:
        # Exercise the previous generic confirmation before checking the registry.
        result = await flow_manager.async_configure(result["flow_id"], {})
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
    assert result["type"] is FlowResultType.ABORT
    assert "Invalid repairs platform" not in caplog.text


@pytest.mark.asyncio
async def test_invalid_migration_repair_clears_after_migration_or_removal(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    """Invalid options surface guidance until the fault or its entry goes away."""
    from homeassistant.data_entry_flow import UnknownStep

    from custom_components.allpowers_ble import async_migrate_entry, async_remove_entry

    del enable_custom_integrations
    assert await async_setup_component(hass, "repairs", {})
    assert await async_setup_component(hass, DOMAIN, {})
    flow_manager = repairs_flow_manager(hass)
    assert flow_manager is not None
    registry = ir.async_get(hass)
    for address, remove in (("AA:BB:CC:DD:EE:FF", False), ("11:22:33:44:55:66", True)):
        entry = MockConfigEntry(
            domain=DOMAIN,
            version=1,
            minor_version=0,
            data={CONF_ADDRESS: address, "device_name": "ALLPOWERS R600"},
            options={"settings_keepalive": "invalid"},
        )
        entry.add_to_hass(hass)
        issue_id = f"{entry.entry_id}_invalid_migrated_options"
        assert not await async_migrate_entry(hass, entry)
        issue = registry.async_get_issue(DOMAIN, issue_id)
        assert issue is not None and not issue.is_fixable
        with pytest.raises(UnknownStep):
            await flow_manager.async_init(DOMAIN, context={"issue_id": issue_id})
        assert registry.async_get_issue(DOMAIN, issue_id) is issue
        if remove:
            await async_remove_entry(hass, entry)
        else:
            hass.config_entries.async_update_entry(entry, options={})
            assert await async_migrate_entry(hass, entry)
        assert registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.asyncio
async def test_legacy_watchdog_warning_becomes_guidance_without_losing_ignore(
    hass: HomeAssistant,
) -> None:
    """Convert the existing stale incident before another watchdog reset."""
    entry = _make_entry("11:22:33:44:55:66", title="ALLPOWERS R600")
    entry.add_to_hass(hass)
    issue_id = f"{entry.entry_id}_repeated_watchdog_resets"
    registry = ir.async_get(hass)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        issue_domain=DOMAIN,
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="repeated_watchdog_resets",
        translation_placeholders={"entry_title": entry.title},
    )
    ignored = registry.async_ignore(DOMAIN, issue_id, True)
    assert ignored.is_fixable and ignored.dismissed_version is not None
    baseline = replace(snapshot(), connected=False)
    repairs = AllpowersRepairsManager(
        hass,
        entry_id=entry.entry_id,
        entry_title=entry.title,
        initial_snapshot=baseline,
    )

    repairs.evaluate(baseline, status_is_fresh=False)
    updated = registry.async_get_issue(DOMAIN, issue_id)
    assert updated is not None and not updated.is_fixable
    assert updated.created == ignored.created
    assert updated.dismissed_version == ignored.dismissed_version
    assert updated.active

    reset = replace(
        baseline, statistics=replace(baseline.statistics, watchdog_resets=4)
    )
    repairs.evaluate(reset, status_is_fresh=False)
    assert registry.async_get_issue(DOMAIN, issue_id) is updated
    repairs.evaluate(replace(reset, connected=True), status_is_fresh=True)
    assert registry.async_get_issue(DOMAIN, issue_id) is None
