"""Sealed capture storage and cross-entry ownership contracts."""

from types import SimpleNamespace
from typing import Any, cast
import pytest
from custom_components.allpowers_ble.hil.core import (
    Capture,
    CaptureStore,
    MAX_SEALED_CAPTURES,
)
from custom_components.allpowers_ble.hil.trace import (
    clear_entry_capture,
    ws_fetch,
    ws_start,
    ws_stop,
)
from tests.hil.support.capture_fixtures import (
    _CaptureClient,
    _api_case,
    _capture_of,
    new_capture,
)


def _assert_store_contains(store: CaptureStore, capture: Capture) -> None:
    assert store.find(capture.capture_id) is capture


async def _call_ws(handler: Any, *args: Any) -> Any:
    return await cast(Any, handler)(*args)


@pytest.mark.asyncio
async def test_sealed_capture_survives_new_active_run_and_remains_private() -> None:
    hass, connection, client = _api_case()
    request = {
        "id": 1,
        "entry_id": "entry",
        "run_id": "abcdefgh",
        "scenario_id": "first",
        "requested_route": "auto",
    }
    await _call_ws(ws_start, hass, connection, request)
    first = _capture_of(client)
    assert first is not None
    first.record("notification_received", frame=b"private-A", direction="rx")
    stop_a = {"id": 2, "entry_id": "entry", "capture_id": first.capture_id}
    await _call_ws(ws_stop, hass, connection, stop_a)
    sealed = connection.send_result.call_args.args[1]
    assert sealed["complete"] and sealed["frame_count"] == 1
    await _call_ws(
        ws_start, hass, connection, {**request, "id": 3, "scenario_id": "second"}
    )
    second = _capture_of(client)
    assert second is not None
    store = hass.data["allpowers_ble_hil_capture"]
    assert store.active is second and store.sealed[first.capture_id] is first
    second.record("notification_received", frame=b"private-B", direction="rx")
    await _call_ws(ws_fetch, hass, connection, stop_a)
    assert connection.send_result.call_args.args[1] == sealed
    await _call_ws(ws_stop, hass, connection, stop_a)
    assert connection.send_result.call_args.args[1] == sealed
    assert store.active is second
    connection.user.id = "other-admin"
    await _call_ws(ws_fetch, hass, connection, stop_a)
    assert connection.send_error.call_args.args[1] == "not_found"
    connection.user.id = "user"
    await _call_ws(ws_fetch, hass, connection, {**stop_a, "entry_id": "wrong"})
    assert connection.send_error.call_args.args[1] == "not_found"
    assert first._expiry_handle is not None
    callback = first._expiry_handle._callback
    assert callable(callback)
    callback()
    assert first.frames == [] and first.capture_id not in store.sealed
    assert _capture_of(client) is second and store.active is second
    clear_entry_capture(hass, "entry")
    assert not second.frames and not hass.data


@pytest.mark.asyncio
async def test_sealed_fifo_evicts_only_oldest_and_entry_unload_erases_every_run() -> (
    None
):
    hass, connection, client = _api_case()
    sealed: list[Capture] = []
    for number in range(MAX_SEALED_CAPTURES + 1):
        await _call_ws(
            ws_start,
            hass,
            connection,
            {
                "id": number * 2 + 1,
                "entry_id": "entry",
                "run_id": "abc12345",
                "scenario_id": f"run-{number}",
                "requested_route": "auto",
            },
        )
        capture = _capture_of(client)
        assert capture is not None
        capture.record(
            "notification_received", frame=f"private-{number}".encode(), direction="rx"
        )
        await _call_ws(
            ws_stop,
            hass,
            connection,
            {
                "id": number * 2 + 2,
                "entry_id": "entry",
                "capture_id": capture.capture_id,
            },
        )
        sealed.append(capture)
    store = hass.data["allpowers_ble_hil_capture"]
    assert store.active is None
    assert list(store.sealed) == [item.capture_id for item in sealed[1:]]
    assert not sealed[0].frames and sealed[0].termination_reason == "erased"
    assert all(item.frames for item in sealed[1:])
    await _call_ws(
        ws_start,
        hass,
        connection,
        {
            "id": 99,
            "entry_id": "entry",
            "run_id": "abc12345",
            "scenario_id": "new-run",
            "requested_route": "auto",
        },
    )
    latest = _capture_of(client)
    assert latest is not None
    latest.record("notification_received", frame=b"private-latest", direction="rx")
    clear_entry_capture(hass, "entry")
    assert not hass.data
    assert not latest.frames and latest._expiry_handle is None
    assert all(not item.frames and item._expiry_handle is None for item in sealed)
    assert _capture_of(client) is None


@pytest.mark.asyncio
async def test_unload_first_entry_preserves_other_entry_active_capture() -> None:
    hass, connection, client = _api_case()
    other_client = _CaptureClient(7)
    entry = hass.config_entries.async_get_entry.return_value
    other_entry = SimpleNamespace(
        entry_id="other-entry",
        domain="allpowers_ble",
        runtime_data=SimpleNamespace(client=other_client),
    )
    hass.config_entries.async_get_entry.side_effect = {
        "entry": entry,
        "other-entry": other_entry,
    }.get
    request = {
        "id": 1,
        "entry_id": "entry",
        "run_id": "abcdefgh",
        "scenario_id": "first",
        "requested_route": "auto",
    }
    await _call_ws(ws_start, hass, connection, request)
    first = _capture_of(client)
    assert first is not None
    first.record("notification_received", frame=b"first", direction="rx")
    await _call_ws(
        ws_stop,
        hass,
        connection,
        {"id": 2, "entry_id": "entry", "capture_id": first.capture_id},
    )
    await _call_ws(
        ws_start,
        hass,
        connection,
        {**request, "entry_id": "other-entry", "scenario_id": "second"},
    )
    second = _capture_of(other_client)
    assert second is not None
    second.record("notification_received", frame=b"second", direction="rx")
    clear_entry_capture(hass, "entry")
    store = hass.data["allpowers_ble_hil_capture"]
    assert not first.frames and first.capture_id not in store.sealed
    assert store.active is second and second.frames
    assert _capture_of(other_client) is second
    clear_entry_capture(hass, "other-entry")
    assert not hass.data


def test_capture_store_unknown_and_foreign_remove_are_noops() -> None:
    store = CaptureStore()
    first = new_capture()
    second = new_capture()
    store.active = first
    store.remove(second)
    assert store.active is first
    assert store.find("missing") is None
    store.seal(first)
    _assert_store_contains(store, first)
    assert cast(Any, store).active is None
    store.remove(second)
    _assert_store_contains(store, first)
    store.remove(first)
    assert store.empty()


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["loaded", "runtime_unloaded", "entry_removed"])
async def test_expired_active_capture_detaches_own_entry_not_new_entry(
    origin: Any,
) -> None:
    hass, connection, first_client = _api_case()
    first_entry = hass.config_entries.async_get_entry.return_value
    second_client = _CaptureClient(8)
    second_entry = SimpleNamespace(
        entry_id="entry-B",
        domain="allpowers_ble",
        runtime_data=SimpleNamespace(client=second_client),
    )
    registry = {"entry": first_entry, "entry-B": second_entry}
    hass.config_entries.async_get_entry.side_effect = registry.get
    request = {
        "id": 1,
        "entry_id": "entry",
        "run_id": "abcdefgh",
        "scenario_id": "first",
        "requested_route": "auto",
    }
    await _call_ws(ws_start, hass, connection, request)
    first_capture = _capture_of(first_client)
    assert first_capture is not None
    first_capture.record("notification_received", frame=b"A-private", direction="rx")
    first_timer = first_capture._expiry_handle
    assert first_timer is not None
    expiry_callback = cast(Any, first_timer)._callback
    assert callable(expiry_callback)
    first_capture.started -= 121
    if origin == "runtime_unloaded":
        first_entry.runtime_data = None
    elif origin == "entry_removed":
        registry.pop("entry")
    await _call_ws(
        ws_start,
        hass,
        connection,
        {**request, "id": 2, "entry_id": "entry-B", "scenario_id": "second"},
    )
    second_capture = _capture_of(second_client)
    assert second_capture is not None and second_capture is not first_capture
    assert second_capture.entry_id == "entry-B"
    if origin == "loaded":
        assert _capture_of(first_client) is None
    assert first_capture.events == [] and first_capture.frames == []
    assert first_timer.cancelled()
    store = hass.data["allpowers_ble_hil_capture"]
    assert store.active is second_capture
    expiry_callback()
    assert _capture_of(second_client) is second_capture
    assert store.active is second_capture
    await _call_ws(
        ws_fetch,
        hass,
        connection,
        {"id": 3, "entry_id": "entry", "capture_id": first_capture.capture_id},
    )
    connection.send_error.assert_called()
    await _call_ws(
        ws_start,
        hass,
        connection,
        {**request, "id": 4, "entry_id": "entry", "scenario_id": "busy-test"},
    )
    # A live B must continue owning the one active slot.
    assert store.active is second_capture
    assert _capture_of(second_client) is second_capture
    clear_entry_capture(hass, "entry-B")
    assert not hass.data


@pytest.mark.asyncio
async def test_start_for_other_entry_rejects_busy_active_capture() -> None:
    hass, connection, first_client = _api_case()
    first_entry = hass.config_entries.async_get_entry.return_value
    second_client = _CaptureClient(8)
    second_entry = SimpleNamespace(
        entry_id="entry-B",
        domain="allpowers_ble",
        runtime_data=SimpleNamespace(client=second_client),
    )
    hass.config_entries.async_get_entry.side_effect = {
        "entry": first_entry,
        "entry-B": second_entry,
    }.get
    request = {
        "id": 1,
        "entry_id": "entry",
        "run_id": "abcdefgh",
        "scenario_id": "first",
        "requested_route": "auto",
    }
    await _call_ws(ws_start, hass, connection, request)
    active = _capture_of(first_client)
    assert active is not None
    await _call_ws(
        ws_start,
        hass,
        connection,
        {**request, "id": 2, "entry_id": "entry-B", "scenario_id": "second"},
    )
    assert _capture_of(first_client) is active
    assert _capture_of(second_client) is None
    assert connection.send_error.call_args.args[1] == "busy"
    clear_entry_capture(hass, "entry")
