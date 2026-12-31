"""Tests for setup-time, snapshot-bound config identity callbacks."""

from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.allpowers_ble import (
    _identity_persistence_callbacks,
    _passive_hint_persistence_callback,
)
from custom_components.allpowers_ble.const import (
    CONF_DEVICE_IDENTITY,
    CONF_DEVICE_IDENTITY_CONFLICT,
    CONF_PASSIVE_ADDRESS,
)


def _setup_callbacks(
    data: dict[str, object], *, title: str = "Power station"
) -> tuple[
    dict[str, object],
    SimpleNamespace,
    Mock,
    Callable[[str], None],
    Callable[[bool], None],
]:
    entry = SimpleNamespace(data=dict(data), title=title)
    update_entry = Mock()
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_update_entry=update_entry)
    )
    model_callback, conflict_callback = _identity_persistence_callbacks(
        hass, entry, data, title
    )
    return data, entry, update_entry, model_callback, conflict_callback


def test_model_identity_callback_updates_snapshot_and_config_entry() -> None:
    data: dict[str, object] = {CONF_DEVICE_IDENTITY: ""}
    snapshot, entry, update_entry, model_callback, _ = _setup_callbacks(data)

    model_callback("ALLPOWERS R600")

    assert snapshot[CONF_DEVICE_IDENTITY] == "ALLPOWERS R600"
    update_entry.assert_called_once_with(
        entry,
        data={CONF_DEVICE_IDENTITY: "ALLPOWERS R600"},
    )


def test_identity_callbacks_ignore_entries_changed_since_setup() -> None:
    snapshot: dict[str, object] = {CONF_DEVICE_IDENTITY: ""}
    _, entry, update_entry, model_callback, conflict_callback = _setup_callbacks(
        snapshot
    )
    entry.data = {"new_config": True}

    model_callback("ALLPOWERS R600")
    conflict_callback(True)

    assert snapshot == {CONF_DEVICE_IDENTITY: ""}
    update_entry.assert_not_called()


@pytest.mark.parametrize("edit", ["data", "title"])
def test_conflict_resolution_ignores_concurrent_entry_edit(edit: str) -> None:
    data: dict[str, object] = {CONF_DEVICE_IDENTITY_CONFLICT: True}
    snapshot, entry, update_entry, _, conflict_callback = _setup_callbacks(data)
    if edit == "data":
        entry.data = {**snapshot, "operator_note": "keep"}
    else:
        entry.title = "Renamed station"

    conflict_callback(False)

    assert snapshot[CONF_DEVICE_IDENTITY_CONFLICT] is True
    update_entry.assert_not_called()


def test_stale_conflict_callback_ignores_reloaded_entry_snapshot() -> None:
    data: dict[str, object] = {CONF_DEVICE_IDENTITY_CONFLICT: True}
    snapshot, entry, update_entry, _, conflict_callback = _setup_callbacks(data)
    new_snapshot = dict(snapshot)
    entry.data = dict(new_snapshot)
    entry.runtime_data = SimpleNamespace(config_data=new_snapshot)

    conflict_callback(False)

    assert entry.data[CONF_DEVICE_IDENTITY_CONFLICT] is True
    update_entry.assert_not_called()


def test_conflict_callback_skips_unchanged_conflict_state() -> None:
    data: dict[str, object] = {CONF_DEVICE_IDENTITY_CONFLICT: True}
    snapshot, entry, update_entry, _, conflict_callback = _setup_callbacks(data)
    entry.data = dict(snapshot)

    conflict_callback(True)

    assert snapshot[CONF_DEVICE_IDENTITY_CONFLICT] is True
    update_entry.assert_not_called()


def test_passive_hint_persistence_is_snapshot_guarded_and_address_scoped() -> None:
    data: dict[str, object] = {"address": "AA:BB:CC:DD:EE:FF"}
    entry = SimpleNamespace(data=dict(data), title="Power station")
    update_entry = Mock()
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_update_entry=update_entry)
    )
    persist = _passive_hint_persistence_callback(
        hass, entry, data, entry.title, "AA:BB:CC:DD:EE:FF"
    )

    persist(True)
    assert data[CONF_PASSIVE_ADDRESS] == "AA:BB:CC:DD:EE:FF"
    entry.data = dict(data)
    persist(True)
    update_entry.assert_called_once_with(
        entry,
        data={
            "address": "AA:BB:CC:DD:EE:FF",
            CONF_PASSIVE_ADDRESS: "AA:BB:CC:DD:EE:FF",
        },
    )

    entry.data = {
        "address": "11:22:33:44:55:66",
        CONF_PASSIVE_ADDRESS: "11:22:33:44:55:66",
    }
    persist(False)
    assert data[CONF_PASSIVE_ADDRESS] == "AA:BB:CC:DD:EE:FF"
    assert update_entry.call_count == 1


def test_passive_hint_deactivation_removes_only_own_address() -> None:
    data: dict[str, object] = {
        "address": "AA:BB:CC:DD:EE:FF",
        CONF_PASSIVE_ADDRESS: "AA:BB:CC:DD:EE:FF",
    }
    entry = SimpleNamespace(data=dict(data), title="Power station")
    update_entry = Mock()
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_update_entry=update_entry)
    )
    persist = _passive_hint_persistence_callback(
        hass, entry, data, entry.title, "AA:BB:CC:DD:EE:FF"
    )

    persist(False)

    assert CONF_PASSIVE_ADDRESS not in data
    assert update_entry.call_args.kwargs["data"] == {"address": "AA:BB:CC:DD:EE:FF"}


def test_passive_hint_deactivation_preserves_another_address() -> None:
    data: dict[str, object] = {
        "address": "AA:BB:CC:DD:EE:FF",
        CONF_PASSIVE_ADDRESS: "11:22:33:44:55:66",
    }
    entry = SimpleNamespace(data=dict(data), title="Power station")
    update_entry = Mock()
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_update_entry=update_entry)
    )
    persist = _passive_hint_persistence_callback(
        hass, entry, data, entry.title, "AA:BB:CC:DD:EE:FF"
    )

    persist(False)

    assert data[CONF_PASSIVE_ADDRESS] == "11:22:33:44:55:66"
    update_entry.assert_not_called()


def test_passive_hint_callback_ignores_concurrent_title_change() -> None:
    data: dict[str, object] = {"address": "AA:BB:CC:DD:EE:FF"}
    entry = SimpleNamespace(data=dict(data), title="Power station")
    update_entry = Mock()
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_update_entry=update_entry)
    )
    persist = _passive_hint_persistence_callback(
        hass, entry, data, entry.title, "AA:BB:CC:DD:EE:FF"
    )

    entry.title = "Renamed station"
    persist(True)

    assert CONF_PASSIVE_ADDRESS not in data
    update_entry.assert_not_called()
