"""Tests for setup-time, snapshot-bound config identity callbacks."""

from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import Mock

from custom_components.allpowers_ble import _identity_persistence_callbacks
from custom_components.allpowers_ble.const import (
    CONF_DEVICE_IDENTITY,
    CONF_DEVICE_IDENTITY_CONFLICT,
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


def test_conflict_callback_skips_unchanged_conflict_state() -> None:
    data: dict[str, object] = {CONF_DEVICE_IDENTITY_CONFLICT: True}
    snapshot, entry, update_entry, _, conflict_callback = _setup_callbacks(data)
    entry.data = dict(snapshot)

    conflict_callback(True)

    assert snapshot[CONF_DEVICE_IDENTITY_CONFLICT] is True
    update_entry.assert_not_called()
