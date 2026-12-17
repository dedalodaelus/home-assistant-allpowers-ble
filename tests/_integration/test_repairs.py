"""Unit tests for Repairs manager behavior."""

from __future__ import annotations

import builtins
import sys
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest
from homeassistant.helpers import issue_registry as ir

from custom_components.allpowers_ble import (
    _create_migration_issue,
    _delete_migration_issue,
)
from custom_components.allpowers_ble.const import DOMAIN
from custom_components.allpowers_ble.repairs import (
    ISSUE_NO_ROUTE,
    ISSUE_RUNTIME_TASK_FAILURE,
    ISSUE_WATCHDOG,
    AllpowersRepairsManager,
    async_create_fix_flow,
    async_mark_setup_cleanup_failed,
    async_observe_unload_result,
    async_unload_block_reason,
)
from custom_components.allpowers_ble.device_client.models import (
    ConnectionFailureOutcome,
)
from tests.ha_stubs import ConfigEntry, ConfigEntryState
from tests.helpers import FakeHass, snapshot


def _fake_hass() -> Any:
    return FakeHass()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
async def test_unload_observer_survives_cleanup_and_unsubscribes_on_final_state(
    failure: bool,
) -> None:
    import asyncio

    hass = _fake_hass()
    cast(Any, hass).loop = asyncio.get_running_loop()
    entry: ConfigEntry[Any] = ConfigEntry(entry_id="observer-test")
    cast(Any, ir.async_delete_issue)(hass, DOMAIN, f"{entry.entry_id}_failed_unload")
    cast(Any, async_observe_unload_result)(hass, entry)
    assert len(entry._state_callbacks) == 1
    entry.state = ConfigEntryState.UNLOAD_IN_PROGRESS
    entry._state_callbacks[0]()
    assert len(entry._state_callbacks) == 1
    assert (
        cast(Any, ir.async_get)(hass).async_get_issue(
            DOMAIN, f"{entry.entry_id}_failed_unload"
        )
        is None
    )
    entry.state = (
        ConfigEntryState.FAILED_UNLOAD if failure else ConfigEntryState.NOT_LOADED
    )
    entry._state_callbacks[0]()
    entry._state_callbacks[0]()
    await asyncio.sleep(0)
    assert entry._state_callbacks == []
    assert (
        cast(Any, ir.async_get)(hass).async_get_issue(
            DOMAIN, f"{entry.entry_id}_failed_unload"
        )
        is not None
    ) is failure


@pytest.mark.asyncio
async def test_remove_entry_clears_only_its_persistent_unload_repair() -> None:
    from custom_components.allpowers_ble import async_remove_entry

    hass = _fake_hass()
    entry: ConfigEntry[Any] = ConfigEntry(entry_id="removed-entry")
    other: ConfigEntry[Any] = ConfigEntry(entry_id="other-entry")
    cast(Any, async_mark_setup_cleanup_failed)(hass, entry)
    cast(Any, async_mark_setup_cleanup_failed)(hass, other)
    await cast(Any, async_remove_entry)(hass, entry)
    assert (
        cast(Any, ir.async_get)(hass).async_get_issue(
            DOMAIN, f"{entry.entry_id}_failed_unload"
        )
        is None
    )
    assert (
        cast(Any, ir.async_get)(hass).async_get_issue(
            DOMAIN, f"{other.entry_id}_failed_unload"
        )
        is not None
    )
    assert cast(Any, async_unload_block_reason)(hass, entry) is None
    assert cast(Any, async_unload_block_reason)(hass, other) == "failed_unload"


def test_setup_restart_guard_is_scoped_to_home_assistant_instance() -> None:
    hass = _fake_hass()
    fresh_hass = _fake_hass()
    entry: ConfigEntry[Any] = ConfigEntry(entry_id="restart-scoping")
    other: ConfigEntry[Any] = ConfigEntry(entry_id="unaffected-entry")
    cast(Any, async_mark_setup_cleanup_failed)(hass, entry)
    assert cast(Any, async_unload_block_reason)(hass, entry) == "failed_unload"
    assert cast(Any, async_unload_block_reason)(hass, other) is None
    assert cast(Any, async_unload_block_reason)(fresh_hass, entry) is None


def _issue_id(entry_id: str, issue_key: str) -> str:
    return f"{entry_id}_{issue_key}"


def test_no_route_issue_requires_persistence_and_is_deduplicated() -> None:
    hass = _fake_hass()
    entry_id = "entry-no-route"
    manager = AllpowersRepairsManager(
        hass,
        entry_id=entry_id,
        entry_title="ALLPOWERS R600",
        initial_snapshot=snapshot(),
    )

    no_route = replace(
        snapshot(),
        connected=False,
        connection_failure=ConnectionFailureOutcome(1, "no_route"),
    )

    manager.evaluate(no_route, status_is_fresh=False)
    manager.evaluate(no_route, status_is_fresh=False)
    assert (
        cast(Any, ir.async_get)(hass).async_get_issue(
            DOMAIN, _issue_id(entry_id, ISSUE_NO_ROUTE)
        )
        is None
    )

    for generation in (2, 3):
        third_failure = replace(
            no_route,
            connection_failure=ConnectionFailureOutcome(generation, "no_route"),
        )
        manager.evaluate(third_failure, status_is_fresh=False)
    created = cast(Any, ir.async_get)(hass).async_get_issue(
        DOMAIN, _issue_id(entry_id, ISSUE_NO_ROUTE)
    )
    assert created is not None

    registry = cast(Any, ir.async_get)(hass)
    issue_id = _issue_id(entry_id, ISSUE_NO_ROUTE)
    manager.evaluate(no_route, status_is_fresh=False)
    manager.evaluate(
        replace(no_route, connection_failure=ConnectionFailureOutcome(4, "no_route")),
        status_is_fresh=False,
    )
    assert registry.async_get_issue(DOMAIN, issue_id) is created

    manager.evaluate(
        replace(no_route, connection_failure=ConnectionFailureOutcome(5, "other")),
        status_is_fresh=False,
    )
    assert registry.async_get_issue(DOMAIN, issue_id) is None
    manager.evaluate(no_route, status_is_fresh=False)
    for generation in (6, 7):
        manager.evaluate(
            replace(
                no_route,
                connection_failure=ConnectionFailureOutcome(generation, "no_route"),
            ),
            status_is_fresh=False,
        )
    assert registry.async_get_issue(DOMAIN, issue_id) is None


def test_no_route_issue_is_removed_after_recovery() -> None:
    hass = _fake_hass()
    entry_id = "entry-recovery"
    manager = AllpowersRepairsManager(
        hass,
        entry_id=entry_id,
        entry_title="ALLPOWERS R600",
        initial_snapshot=snapshot(),
    )

    no_route = replace(
        snapshot(),
        connected=False,
        connection_failure=ConnectionFailureOutcome(1, "no_route"),
    )
    for generation in range(1, 4):
        manager.evaluate(
            replace(
                no_route,
                connection_failure=ConnectionFailureOutcome(generation, "no_route"),
            ),
            status_is_fresh=False,
        )

    recovered = replace(no_route, connected=True, connection_failure=None)
    manager.evaluate(recovered, status_is_fresh=True)

    assert (
        cast(Any, ir.async_get)(hass).async_get_issue(
            DOMAIN, _issue_id(entry_id, ISSUE_NO_ROUTE)
        )
        is None
    )


def test_watchdog_issue_requires_repeated_resets_and_clears_when_fresh() -> None:
    hass = _fake_hass()
    entry_id = "entry-watchdog"
    baseline = snapshot()
    manager = AllpowersRepairsManager(
        hass,
        entry_id=entry_id,
        entry_title="ALLPOWERS R600",
        initial_snapshot=baseline,
    )

    unstable = replace(
        baseline,
        connected=False,
        statistics=replace(baseline.statistics, watchdog_resets=4),
    )
    manager.evaluate(unstable, status_is_fresh=False)
    assert (
        cast(Any, ir.async_get)(hass).async_get_issue(
            DOMAIN, _issue_id(entry_id, ISSUE_WATCHDOG)
        )
        is not None
    )

    recovered = replace(unstable, connected=True)
    manager.evaluate(recovered, status_is_fresh=True)
    assert (
        cast(Any, ir.async_get)(hass).async_get_issue(
            DOMAIN, _issue_id(entry_id, ISSUE_WATCHDOG)
        )
        is None
    )


def test_legacy_watchdog_warning_is_updated_during_stale_telemetry() -> None:
    hass = _fake_hass()
    entry_id = "entry-legacy-watchdog"
    baseline = replace(snapshot(), connected=False)
    manager = AllpowersRepairsManager(
        hass, entry_id=entry_id, entry_title="ALLPOWERS R600", initial_snapshot=baseline
    )
    issue_id = _issue_id(entry_id, ISSUE_WATCHDOG)
    cast(Any, ir.async_create_issue)(
        hass,
        DOMAIN,
        issue_id,
        translation_key=ISSUE_WATCHDOG,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
    )

    manager.evaluate(baseline, status_is_fresh=False)
    registry = cast(Any, ir.async_get)(hass)
    updated = registry.async_get_issue(DOMAIN, issue_id)
    assert updated is not None and not updated.is_fixable
    manager.evaluate(baseline, status_is_fresh=False)
    assert registry.async_get_issue(DOMAIN, issue_id) is updated
    manager.clear()


def test_clear_removes_owned_issues() -> None:
    hass = _fake_hass()
    entry_id = "entry-clear"
    baseline = snapshot()
    manager = AllpowersRepairsManager(
        hass,
        entry_id=entry_id,
        entry_title="ALLPOWERS R600",
        initial_snapshot=baseline,
    )

    no_route = replace(
        baseline,
        connected=False,
        connection_failure=ConnectionFailureOutcome(1, "no_route"),
    )
    unstable = replace(
        no_route,
        statistics=replace(no_route.statistics, watchdog_resets=4),
    )
    for generation in range(1, 4):
        manager.evaluate(
            replace(
                unstable,
                connection_failure=ConnectionFailureOutcome(generation, "no_route"),
            ),
            status_is_fresh=False,
        )

    manager.clear()

    registry = cast(Any, ir.async_get)(hass)
    assert registry.async_get_issue(DOMAIN, _issue_id(entry_id, ISSUE_NO_ROUTE)) is None
    assert registry.async_get_issue(DOMAIN, _issue_id(entry_id, ISSUE_WATCHDOG)) is None


def test_clear_is_noop_when_no_active_issues() -> None:
    hass = _fake_hass()
    manager = AllpowersRepairsManager(
        hass,
        entry_id="entry-noop",
        entry_title="ALLPOWERS R600",
        initial_snapshot=snapshot(),
    )

    manager.clear()


def test_runtime_task_repair_is_created_and_dismissed_after_recovery() -> None:
    hass = _fake_hass()
    entry_id = "entry-runtime-failure"
    manager = AllpowersRepairsManager(
        hass,
        entry_id=entry_id,
        entry_title="ALLPOWERS R600",
        initial_snapshot=snapshot(),
    )
    registry = cast(Any, ir.async_get)(hass)
    issue_id = _issue_id(entry_id, ISSUE_RUNTIME_TASK_FAILURE)

    manager.runtime_task_failed()

    issue = registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == ISSUE_RUNTIME_TASK_FAILURE

    manager.runtime_task_recovered()

    assert registry.async_get_issue(DOMAIN, issue_id) is None


def test_migration_issue_helpers_handle_missing_issue_registry_import() -> None:
    hass = _fake_hass()
    entry: ConfigEntry[Any] = ConfigEntry(title="ALLPOWERS R600", data={}, options={})
    original_import: Any = builtins.__import__

    def fake_import(
        name: str,
        globals: object = None,
        locals: object = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> object:
        if name == "homeassistant.helpers" and "issue_registry" in fromlist:
            raise ModuleNotFoundError("issue registry is unavailable")
        return original_import(name, globals, locals, fromlist, level)

    cast(Any, builtins).__import__ = fake_import
    try:
        cast(Any, _create_migration_issue)(hass, entry)
        cast(Any, _delete_migration_issue)(hass, entry)
    finally:
        cast(Any, builtins).__import__ = original_import


@pytest.mark.asyncio
async def test_coordinator_hooks_call_repairs_manager() -> None:
    from tests.helpers import configured_entry

    _, client, coordinator, _ = configured_entry()
    calls: list[tuple[str, bool]] = []

    manager = SimpleNamespace(
        evaluate=lambda state, *, status_is_fresh: calls.append(
            ("evaluate", status_is_fresh)
        ),
        clear=lambda: calls.append(("clear", False)),
    )

    cast(Any, coordinator).set_repairs_manager(manager)
    client.set_snapshot(snapshot())

    assert calls and calls[0][0] == "evaluate"

    await coordinator.async_shutdown()
    assert ("clear", False) in calls


@pytest.mark.asyncio
async def test_legacy_fix_request_aborts_instead_of_reporting_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fallback for legacy records takes the abort path in the flow API."""

    class StubRepairsFlow:
        def async_abort(self, *, reason: str) -> dict[str, str]:
            return {"type": "abort", "reason": reason}

    monkeypatch.setitem(
        sys.modules,
        "homeassistant.components.repairs.models",
        SimpleNamespace(RepairsFlow=StubRepairsFlow, RepairsFlowResult=dict),
    )
    flow = await async_create_fix_flow(_fake_hass(), "legacy_issue", None)
    assert await cast(Any, flow).async_step_init() == {
        "type": "abort",
        "reason": "not_fixable",
    }
