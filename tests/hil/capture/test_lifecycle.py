"""Capture ownership, expiry, and bounded lifecycle contracts."""

from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest

from custom_components.allpowers_ble.hil.core import (
    MAX_EVENTS,
    MAX_FRAMES,
    Capture,
    CaptureStore,
)
from custom_components.allpowers_ble.hil.trace import (
    _authorized,
    _lookup,
    async_register,
    clear_entry_capture,
    ws_fetch,
    ws_start,
    ws_stop,
)
from tests.hil.support.capture_fixtures import (
    _api_case,
    _attach_capture,
    _capture_of,
    _detach_capture,
    new_capture,
)


def test_bounded_capture_sequence_and_raw_private() -> None:
    capture = new_capture()
    capture.record("tx", frame=bytes((1, 2)), direction="tx", session_generation=7)
    assert capture.frames[0]["hex"] == "0102"
    assert capture.frames[0]["seq"] == capture.events[0]["seq"]
    assert capture.frames[0]["observed_route"] == "unverified"
    for _ in range(MAX_EVENTS + 4):
        capture.record("event")
    for _ in range(MAX_FRAMES + 3):
        capture.record("rx", frame=b"x", direction="rx")
    assert capture.dropped_events > 0
    assert capture.dropped_frames > 0
    capture.stop()
    assert capture.snapshot()["complete"] is False


def test_frame_oversize_and_no_capture_after_stop() -> None:
    capture = new_capture()
    capture.record("rx", frame=b"x" * 257, direction="rx")
    assert capture.dropped_frames == 1
    assert not capture.frames
    capture.stop()
    capture.record("late", frame=b"y")
    assert len(capture.events) == 1


def test_ttl_and_erase_private_buffers() -> None:
    capture = new_capture()
    capture.record("rx", frame=b"secret")
    with patch(
        "custom_components.allpowers_ble.hil.core.monotonic",
        return_value=capture.started + 121,
    ):
        assert not capture.active()
        assert capture.snapshot()["expired"]
    capture.erase()
    assert not capture.frames
    assert not capture.events


def test_admin_only_and_owner_entry_binding() -> None:
    connection = MagicMock()
    connection.user.is_admin = False
    assert not _authorized(connection, {"id": 9})
    connection.send_error.assert_called_once()
    connection.user.is_admin = True
    connection.user.id = "wrong"
    hass = MagicMock()
    capture = new_capture()
    store = CaptureStore()
    store.active = capture
    hass.data = {"allpowers_ble_hil_capture": store}
    assert (
        _lookup(
            hass,
            connection,
            {
                "id": 5,
                "capture_id": capture.capture_id,
                "entry_id": "entry",
            },
        )
        is None
    )


def test_unload_erases_buffers_and_manager_reference() -> None:
    capture = new_capture()
    capture.record("private", frame=b"secret")
    hass = MagicMock()
    store = CaptureStore()
    store.active = capture
    hass.data = {"allpowers_ble_hil_capture": store}
    clear_entry_capture(hass, "entry")
    assert "allpowers_ble_hil_capture" not in hass.data
    assert capture.frames == []


def _required_capture(client: Any) -> Capture:
    capture = _capture_of(client)
    assert capture is not None
    return capture


async def _call_ws(handler: Any, *args: Any) -> Any:
    return await cast(Any, handler)(*args)


@pytest.mark.asyncio
async def test_websocket_explicit_start_stop_fetch_and_scope() -> None:
    hass, connection, client = _api_case()
    start = {
        "id": 1,
        "entry_id": "entry",
        "run_id": "abc12345",
        "scenario_id": "scenario-1",
        "requested_route": "active_proxy",
    }
    await _call_ws(ws_start, hass, connection, start)
    capture = _required_capture(client)
    assert capture is not None
    assert capture.requested_route == "active_proxy"
    assert capture.snapshot()["observed_route"] == "unverified"
    capture.record("rx", frame=b"secret", session_generation=3)
    common = {"id": 2, "entry_id": "entry", "capture_id": capture.capture_id}
    await _call_ws(ws_fetch, hass, connection, common)
    assert connection.send_result.call_count == 2
    connection.user.id = "intruder"
    await _call_ws(ws_fetch, hass, connection, common)
    connection.send_error.assert_called()
    connection.user.id = "user"
    await _call_ws(ws_stop, hass, connection, common)
    assert _capture_of(client) is None
    assert capture.closed
    clear_entry_capture(hass, "entry")


@pytest.mark.asyncio
async def test_websocket_rejects_nonadmin_invalid_input_and_busy() -> None:
    hass, connection, client = _api_case()
    start = {
        "id": 1,
        "entry_id": "entry",
        "run_id": "abc12345",
        "scenario_id": "scenario",
        "requested_route": "auto",
    }
    connection.user.is_admin = False
    await _call_ws(ws_start, hass, connection, start)
    assert _capture_of(client) is None
    connection.user.is_admin = True
    await _call_ws(ws_start, hass, connection, {**start, "run_id": "a"})
    assert _capture_of(client) is None
    await _call_ws(ws_start, hass, connection, start)
    assert _capture_of(client) is not None
    await _call_ws(ws_start, hass, connection, start)
    assert connection.send_error.call_count >= 3
    clear_entry_capture(hass, "entry")


@pytest.mark.asyncio
async def test_websocket_rejects_foreign_entry_and_not_ready() -> None:
    hass, connection, client = _api_case()
    msg = {
        "id": 1,
        "entry_id": "entry",
        "run_id": "abc12345",
        "scenario_id": "scenario",
        "requested_route": "auto",
    }
    hass.config_entries.async_get_entry.return_value.domain = "unrelated"
    await _call_ws(ws_start, hass, connection, msg)
    assert _capture_of(client) is None
    hass.config_entries.async_get_entry.return_value.domain = "allpowers_ble"
    hass.config_entries.async_get_entry.return_value.runtime_data = None
    await _call_ws(ws_start, hass, connection, msg)
    assert _capture_of(client) is None


def test_record_failure_cannot_disrupt_ble() -> None:
    capture = new_capture()
    capture.record("malformed", frame=cast(Any, object()))
    assert capture.dropped_events == 1
    assert not capture.frames


@pytest.mark.asyncio
async def test_expired_owner_lookup_erases_data() -> None:
    hass, connection, client = _api_case()
    start = {
        "id": 1,
        "entry_id": "entry",
        "run_id": "abc12345",
        "scenario_id": "status",
        "requested_route": "auto",
    }
    await _call_ws(ws_start, hass, connection, start)
    capture = _required_capture(client)
    capture.record("rx", frame=b"private")
    capture.started = cast(Any, capture.started) - 121
    await _call_ws(
        ws_fetch,
        hass,
        connection,
        {"id": 2, "entry_id": "entry", "capture_id": capture.capture_id},
    )
    assert _capture_of(client) is None
    assert capture.frames == []
    assert "allpowers_ble_hil_capture" not in hass.data
    connection.send_error.assert_called()


@pytest.mark.asyncio
async def test_expired_lookup_without_runtime_erases_private_data() -> None:
    """Expired evidence must scrub even after its config entry disappeared."""
    hass, connection, client = _api_case()
    await _call_ws(
        ws_start,
        hass,
        connection,
        {
            "id": 1,
            "entry_id": "entry",
            "run_id": "abc12345",
            "scenario_id": "status",
            "requested_route": "auto",
        },
    )
    capture = _required_capture(client)
    assert capture is not None
    capture.record("notification_received", frame=b"private", direction="rx")
    capture.started = cast(Any, capture.started) - 121
    hass.config_entries.async_get_entry.return_value = None

    await _call_ws(
        ws_fetch,
        hass,
        connection,
        {"id": 2, "entry_id": "entry", "capture_id": capture.capture_id},
    )
    assert capture.frames == []
    assert capture.events == []
    assert "allpowers_ble_hil_capture" not in hass.data
    connection.send_error.assert_called_with(2, "expired", "HIL request rejected")
    _detach_capture(client, capture)
    assert _capture_of(client) is None


@pytest.mark.asyncio
async def test_new_session_retains_prior_sealed_retry() -> None:
    hass, connection, client = _api_case()
    start = {
        "id": 1,
        "entry_id": "entry",
        "run_id": "abc12345",
        "scenario_id": "status",
        "requested_route": "auto",
    }
    await _call_ws(ws_start, hass, connection, start)
    old = _required_capture(client)
    old.record("rx", frame=b"private")
    old.stop()
    await _call_ws(ws_start, hass, connection, start)
    assert _capture_of(client) is not old
    assert old.frames and old.retrievable()
    assert hass.data["allpowers_ble_hil_capture"].sealed[old.capture_id] is old
    await _call_ws(
        ws_fetch,
        hass,
        connection,
        {"id": 3, "entry_id": "entry", "capture_id": old.capture_id},
    )
    assert (
        connection.send_result.call_args.args[1]["frames"][0]["hex"] == b"private".hex()
    )
    clear_entry_capture(hass, "entry")
    assert not old.frames


@pytest.mark.asyncio
async def test_new_session_replaces_unloaded_prior_entry() -> None:
    hass, connection, client = _api_case()
    previous = Capture("removed", "other", "abcdefgh", "status", "auto")
    previous.record("preexisting", frame=b"private")
    previous.stop()
    store = CaptureStore()
    store.sealed[previous.capture_id] = previous
    hass.data["allpowers_ble_hil_capture"] = store
    entry = hass.config_entries.async_get_entry.return_value
    hass.config_entries.async_get_entry.side_effect = lambda entry_id: (
        entry if entry_id == "entry" else None
    )
    await _call_ws(
        ws_start,
        hass,
        connection,
        {
            "id": 1,
            "entry_id": "entry",
            "run_id": "abc12345",
            "scenario_id": "status",
            "requested_route": "auto",
        },
    )
    assert _capture_of(client) is not previous
    assert store.sealed[previous.capture_id] is previous
    clear_entry_capture(hass, "entry")
    assert store.sealed[previous.capture_id] is previous
    clear_entry_capture(hass, "removed")
    assert "allpowers_ble_hil_capture" not in hass.data


@pytest.mark.asyncio
async def test_timer_expires_and_scrubs_even_without_fetch() -> None:
    hass, connection, client = _api_case()
    await _call_ws(
        ws_start,
        hass,
        connection,
        {
            "id": 1,
            "entry_id": "entry",
            "run_id": "abc12345",
            "scenario_id": "status",
            "requested_route": "auto",
        },
    )
    capture = _required_capture(client)
    capture.record("rx", frame=b"secret")
    callback = cast(Any, capture._expiry_handle)._callback
    callback()
    assert _capture_of(client) is None
    assert capture.frames == []
    assert not hass.data
    callback()


@pytest.mark.asyncio
async def test_timer_does_not_clear_replacement_capture() -> None:
    hass, connection, client = _api_case()
    await _call_ws(
        ws_start,
        hass,
        connection,
        {
            "id": 1,
            "entry_id": "entry",
            "run_id": "abc12345",
            "scenario_id": "status",
            "requested_route": "auto",
        },
    )
    prior = _required_capture(client)
    callback = cast(Any, prior._expiry_handle)._callback
    replacement = new_capture()
    store = hass.data["allpowers_ble_hil_capture"]
    store.active = replacement
    store.active_observer = _attach_capture(client, replacement)
    callback()
    assert _capture_of(client) is replacement
    assert store.active is replacement
    clear_entry_capture(hass, "entry")


@pytest.mark.asyncio
async def test_invalid_stop_fetch_admin_and_missing_capture() -> None:
    hass, connection, client = _api_case()
    msg = {"id": 1, "entry_id": "entry", "capture_id": "unknown"}
    connection.user.is_admin = False
    await _call_ws(ws_stop, hass, connection, msg)
    await _call_ws(ws_fetch, hass, connection, msg)
    connection.user.is_admin = True
    await _call_ws(ws_stop, hass, connection, msg)
    await _call_ws(ws_fetch, hass, connection, msg)
    assert connection.send_error.call_count == 4
    assert _capture_of(client) is None


@pytest.mark.asyncio
async def test_stop_without_runtime_does_not_leak() -> None:
    hass, connection, client = _api_case()
    await _call_ws(
        ws_start,
        hass,
        connection,
        {
            "id": 1,
            "entry_id": "entry",
            "run_id": "abc12345",
            "scenario_id": "status",
            "requested_route": "auto",
        },
    )
    capture = _required_capture(client)
    hass.config_entries.async_get_entry.return_value.runtime_data = None
    await _call_ws(
        ws_stop,
        hass,
        connection,
        {"id": 2, "entry_id": "entry", "capture_id": capture.capture_id},
    )
    assert capture.closed
    clear_entry_capture(hass, "entry")


@pytest.mark.asyncio
async def test_register_and_integration_setup_are_explicit() -> None:
    from custom_components.allpowers_ble import async_setup

    hass, connection, client = _api_case()
    assert await async_setup(hass, {})
    await _call_ws(async_register, hass)
    assert _capture_of(client) is None


def test_sealed_capture_remains_idempotently_retrievable_then_expires() -> None:
    capture = new_capture()
    capture.record("rx", frame=b"private", direction="rx")
    capture.stop()
    first = capture.snapshot()
    assert capture.retrievable()
    capture.stop()
    assert capture.snapshot() == first
    with patch(
        "custom_components.allpowers_ble.hil.core.monotonic",
        return_value=cast(Any, capture.sealed_at) + 31,
    ):
        assert not capture.retrievable()


@pytest.mark.asyncio
async def test_stop_response_failure_recovered_by_fetch() -> None:
    hass, connection, client = _api_case()
    req = {
        "id": 1,
        "entry_id": "entry",
        "run_id": "abc12345",
        "scenario_id": "status",
        "requested_route": "auto",
    }
    await _call_ws(ws_start, hass, connection, req)
    capture = _required_capture(client)
    capture.record("tx", frame=b"secret", direction="tx")
    stop = {"id": 2, "entry_id": "entry", "capture_id": capture.capture_id}
    connection.send_result.side_effect = RuntimeError("lost socket")
    with pytest.raises(RuntimeError):
        await _call_ws(ws_stop, hass, connection, stop)
    assert _capture_of(client) is None
    assert capture.closed and capture.retrievable()
    connection.send_result.side_effect = None
    await _call_ws(ws_fetch, hass, connection, stop)
    result = connection.send_result.call_args.args[1]
    assert result["closed"] is True
    assert result["frame_count"] == 1
    assert result["frames"][0]["hex"] == b"secret".hex()
    await _call_ws(ws_stop, hass, connection, stop)
    assert connection.send_result.call_args.args[1] == result
    clear_entry_capture(hass, "entry")
    assert not capture.frames


def test_sustained_traffic_exceeds_budget_and_cannot_claim_complete() -> None:
    capture = new_capture()
    for i in range(180):
        capture.record("notification_received", frame=bytes((i % 256,)), direction="rx")
        capture.record("notification_decoded", decoded_packets=1)
    capture.stop()
    snapshot = capture.snapshot()
    assert snapshot["frame_count"] == MAX_FRAMES
    assert snapshot["event_count"] == MAX_EVENTS
    assert snapshot["dropped_frames"] == 180 - MAX_FRAMES
    assert snapshot["dropped_events"] == 360 - MAX_EVENTS
    assert snapshot["complete"] is False
    assert snapshot["qualification_allowed"] is False


@pytest.mark.asyncio
async def test_stop_rearms_bounded_expiry_when_timer_reference_is_missing() -> None:
    hass, connection, client = _api_case()
    await _call_ws(
        ws_start,
        hass,
        connection,
        {
            "id": 1,
            "entry_id": "entry",
            "run_id": "abc12345",
            "scenario_id": "status",
            "requested_route": "auto",
        },
    )
    capture = _required_capture(client)
    cast(Any, capture._expiry_handle).cancel()
    capture._expiry_handle = None
    await _call_ws(
        ws_stop,
        hass,
        connection,
        {
            "id": 2,
            "entry_id": "entry",
            "capture_id": capture.capture_id,
        },
    )
    assert cast(Any, capture)._expiry_handle is not None
    assert capture.closed and capture.retrievable()
    clear_entry_capture(hass, "entry")


@pytest.mark.asyncio
async def test_opt_in_capture_does_not_add_ble_writes_or_change_status_request() -> (
    None
):
    from custom_components.allpowers_ble.protocol import encode_status_request
    from tests._client_runtime.support import connect_fake, make_client

    writes = []
    for enabled in (False, True):
        client = make_client()
        fake = connect_fake(client)
        capture = new_capture() if enabled else None
        if capture is not None:
            _attach_capture(client, capture)
        else:
            assert client._observer is None
        await client.async_request_status()
        writes.append(list(fake.writes))
        if capture is not None:
            assert len(capture.frames) == 1
            assert capture.frames[0]["hex"] == encode_status_request().hex()
        else:
            assert _capture_of(client) is None
    assert writes == [[encode_status_request()], [encode_status_request()]]


def test_stop_near_active_ttl_still_allows_bounded_sealed_recovery() -> None:
    capture = new_capture()
    capture.record("write_attempt", frame=b"private", direction="tx")
    capture.started = cast(Any, capture.started) - 119
    capture.stop()
    with patch(
        "custom_components.allpowers_ble.hil.core.monotonic",
        return_value=cast(Any, capture.sealed_at) + 2,
    ):
        assert capture.retrievable()
        result = capture.snapshot()
        assert result["closed"]
        assert result["complete"]
        assert not result["expired"]
        assert result["frames"][0]["hex"] == b"private".hex()
    capture.erase()


@pytest.mark.asyncio
async def test_runtime_stop_seals_incomplete_once_and_preserves_retry_bytes() -> None:
    from tests._client_runtime.support import connect_fake, make_client

    hass, connection, _ = _api_case()
    client = make_client()
    connect_fake(client)
    hass.config_entries.async_get_entry.return_value.runtime_data.client = client
    start = {
        "id": 1,
        "entry_id": "entry",
        "run_id": "abc12345",
        "scenario_id": "shutdown",
        "requested_route": "auto",
    }
    await _call_ws(ws_start, hass, connection, start)
    capture = _required_capture(client)
    capture.record("notification_received", frame=b"private", direction="rx")
    original_ttl = capture._expiry_handle
    await client.async_stop()
    assert capture.termination_reason == "runtime_stopped"
    assert capture.closed and capture.sealed_at is not None
    assert cast(Any, original_ttl).cancelled()
    assert capture._expiry_handle is not original_ttl
    assert not capture.snapshot()["complete"]
    stop = {"id": 2, "entry_id": "entry", "capture_id": capture.capture_id}
    await _call_ws(ws_stop, hass, connection, stop)
    stopped = connection.send_result.call_args.args[1]
    assert stopped["termination_reason"] == "runtime_stopped"
    assert stopped["complete"] is False
    assert stopped["frames"][0]["hex"] == b"private".hex()
    assert [r["event"] for r in capture.events].count("capture_stopped") == 0
    await _call_ws(ws_fetch, hass, connection, stop)
    assert connection.send_result.call_args.args[1] == stopped
    await _call_ws(ws_stop, hass, connection, stop)
    assert connection.send_result.call_args.args[1] == stopped
    assert [r["event"] for r in capture.events].count("capture_stopped") == 0
    expiry = cast(Any, capture._expiry_handle)._callback
    expiry()
    assert capture.frames == [] and capture.events == []
    assert "allpowers_ble_hil_capture" not in hass.data


@pytest.mark.asyncio
async def test_requested_stop_keeps_complete_and_sealed_timer_on_retry() -> None:
    hass, connection, client = _api_case()
    await _call_ws(
        ws_start,
        hass,
        connection,
        {
            "id": 1,
            "entry_id": "entry",
            "run_id": "abc12345",
            "scenario_id": "normal",
            "requested_route": "auto",
        },
    )
    capture = _required_capture(client)
    capture.record("notification_received", frame=b"ok", direction="rx")
    old_timer = capture._expiry_handle
    stop = {"id": 2, "entry_id": "entry", "capture_id": capture.capture_id}
    await _call_ws(ws_stop, hass, connection, stop)
    expected = connection.send_result.call_args.args[1]
    assert expected["complete"] is True
    assert expected["termination_reason"] == "requested_stop"
    assert cast(Any, old_timer).cancelled()
    assert capture._expiry_handle is not old_timer
    await _call_ws(ws_stop, hass, connection, stop)
    assert connection.send_result.call_args.args[1] == expected
    assert [e["event"] for e in capture.events].count("capture_stopped") == 1
    clear_entry_capture(hass, "entry")


def test_expired_stop_cannot_promote_capture_or_erasure_to_complete() -> None:
    capture = new_capture()
    capture.record("notification_received", frame=b"ok", direction="rx")
    capture.started = cast(Any, capture.started) - 121
    capture.stop()
    assert capture.termination_reason == "expired"
    assert capture.closed and not capture.retrievable()
    assert not capture.snapshot()["complete"]
    capture.erase()
    assert capture.termination_reason == "erased"
    assert not capture.snapshot()["complete"]


@pytest.mark.asyncio
@pytest.mark.parametrize("still_attached", [True, False])
async def test_new_start_forgets_expired_active_capture_without_erasing_replacement(
    still_attached: Any,
) -> None:
    hass, connection, client = _api_case()
    start = {
        "id": 1,
        "entry_id": "entry",
        "run_id": "abc12345",
        "scenario_id": "expired-a",
        "requested_route": "auto",
    }
    await _call_ws(ws_start, hass, connection, start)
    old = _required_capture(client)
    old.record("notification_received", frame=b"secret", direction="rx")
    old.started -= 121
    if not still_attached:
        _detach_capture(client, _required_capture(client))
    await _call_ws(
        ws_start, hass, connection, {**start, "id": 2, "scenario_id": "new-b"}
    )
    new = _required_capture(client)
    assert new is not None and new is not old
    assert old.frames == [] and old._expiry_handle is None
    assert hass.data["allpowers_ble_hil_capture"].active is new
    clear_entry_capture(hass, "entry")
    assert not hass.data
