"""Exercise HIL endpoints through real Home Assistant WebSocket validation."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Protocol
from zipfile import ZipFile

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.auth.models import User
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble.hil.capabilities import (
    async_register as async_register_capabilities,
)
from custom_components.allpowers_ble.hil import trace as hil_trace
from custom_components.allpowers_ble.hil.trace import (
    Capture,
    KEY,
    async_register,
    clear_entry_capture,
)
from tests._support.capabilities import capability_summary

pytestmark = pytest.mark.homeassistant


class _CaptureClient:
    """Minimal identity-safe client protocol for WebSocket lifecycle tests."""

    def __init__(self, generation: int) -> None:
        self._active_session_generation = generation
        self.observer: _CaptureTestObserver | None = None

    @property
    def hil_capture(self) -> Capture | None:
        return self.observer.capture if self.observer is not None else None

    def attach_observer(self, observer: _CaptureTestObserver) -> None:
        self.observer = observer

    def detach_observer(self, observer: _CaptureTestObserver) -> None:
        if self.observer is observer:
            self.observer = None

    def finalize_observer(self, observer: _CaptureTestObserver) -> None:
        assert self.observer is observer


class _CaptureTestObserver(Protocol):
    capture: Capture


def _require_capture(client: _CaptureClient) -> Capture:
    capture = client.hil_capture
    if capture is None:
        raise AssertionError("expected an active HIL capture")
    return capture


def _assert_new_capture_id(capture: Capture, previous_id: str) -> None:
    assert capture.capture_id != previous_id


def _assert_distinct_captures(first: Capture, second: Capture) -> None:
    assert first is not second


def _assert_client_capture(client: _CaptureClient, expected: Capture) -> None:
    if client.hil_capture is not expected:
        raise AssertionError("unexpected active HIL capture")


def _assert_client_detached(client: _CaptureClient) -> None:
    if client.hil_capture is not None:
        raise AssertionError("client retains an expired HIL capture")


def _assert_capture_removed(store: Any, capture_id: str) -> None:
    if capture_id in store.sealed:
        raise AssertionError("expired capture remains in the sealed store")


def _assert_store_keeps_capture(
    store: Any, client: _CaptureClient, capture: Capture
) -> None:
    assert store.active is capture
    _assert_client_capture(client, capture)


def _assert_capture_store_present(hass: HomeAssistant) -> None:
    if KEY not in hass.data:
        raise AssertionError("capture store key was removed unexpectedly")


def _assert_store_active(store: Any, expected: Capture) -> None:
    if store.active is not expected:
        raise AssertionError("unexpected active HIL capture")


@pytest.mark.asyncio
async def test_hil_real_websocket_auth_schema_and_sealed_retrieval(
    hass: HomeAssistant,
    hass_ws_client: Any,
    hass_admin_user: User,
) -> None:
    """A real authenticated WS connection validates commands and serializes bytes."""
    await async_register(hass)
    client = _CaptureClient(8)
    entry = MockConfigEntry(domain="allpowers_ble", data={})
    entry.add_to_hass(hass)
    entry.runtime_data = SimpleNamespace(client=client)
    ws = await hass_ws_client()
    request = {
        "type": "allpowers_ble/hil/start",
        "entry_id": entry.entry_id,
        "run_id": "test12345",
        "scenario_id": "real-ws",
        "requested_route": "local_adapter",
    }

    await ws.send_json_auto_id({k: v for k, v in request.items() if k != "run_id"})
    invalid = await ws.receive_json()
    assert invalid["success"] is False
    assert invalid["error"]["code"] == "invalid_format"

    saved_groups = hass_admin_user.groups
    hass_admin_user.groups = []
    await ws.send_json_auto_id(request)
    denied = await ws.receive_json()
    assert denied["success"] is False
    assert client.hil_capture is None

    hass_admin_user.groups = saved_groups

    await ws.send_json_auto_id(request)
    success = await ws.receive_json()
    assert success["success"] is True
    capture_id = success["result"]["capture_id"]
    _require_capture(client).record("write_attempt", direction="tx", frame=b"private")

    await ws.send_json_auto_id(request)
    busy = await ws.receive_json()
    assert busy["success"] is False
    assert busy["error"]["code"] == "busy"

    lookup = {
        "type": "allpowers_ble/hil/fetch",
        "entry_id": entry.entry_id,
        "capture_id": capture_id,
    }
    await ws.send_json_auto_id({**lookup, "entry_id": "other"})
    wrong_entry = await ws.receive_json()
    assert wrong_entry["success"] is False
    assert wrong_entry["error"]["code"] == "not_found"

    # A second authenticated admin may not retrieve another user's private bytes.
    other = await hass.auth.async_create_user(
        "HIL other admin", group_ids=[GROUP_ID_ADMIN]
    )
    refresh = await hass.auth.async_create_refresh_token(other, "http://127.0.0.1")
    other_ws = await hass_ws_client(hass, hass.auth.async_create_access_token(refresh))
    await other_ws.send_json_auto_id(lookup)
    cross_user = await other_ws.receive_json()
    assert cross_user["success"] is False
    assert cross_user["error"]["code"] == "not_found"

    stop = {**lookup, "type": "allpowers_ble/hil/stop"}
    await ws.send_json_auto_id(stop)
    stopped = await ws.receive_json()
    assert stopped["success"] is True
    sealed = stopped["result"]
    assert sealed["closed"] is True
    assert sealed["frame_count"] == 1
    assert sealed["frames"][0]["hex"] == b"private".hex()
    assert sealed["observed_route"] == "unverified"
    assert sealed["qualification_allowed"] is False
    assert client.hil_capture is None

    await ws.send_json_auto_id(lookup)
    retry = await ws.receive_json()
    assert retry["success"] is True
    assert retry["result"] == sealed
    await ws.send_json_auto_id(stop)
    repeat = await ws.receive_json()
    assert repeat["success"] is True
    assert repeat["result"] == sealed

    # Starting a second scenario must not invalidate the first sealed retry.
    await ws.send_json_auto_id({**request, "scenario_id": "real-ws-B"})
    second = await ws.receive_json()
    assert second["success"] is True
    second_capture = _require_capture(client)
    _assert_new_capture_id(second_capture, capture_id)
    second_capture.record("notification_received", direction="rx", frame=b"B-secret")
    await ws.send_json_auto_id(lookup)
    first_again = await ws.receive_json()
    assert first_again["success"] is True
    assert first_again["result"] == sealed
    _assert_client_capture(client, second_capture)
    await other_ws.send_json_auto_id(lookup)
    still_private = await other_ws.receive_json()
    assert still_private["success"] is False
    assert still_private["error"]["code"] == "not_found"

    store = hass.data[KEY]
    assert store.active is second_capture
    assert capture_id in store.sealed
    store.sealed[capture_id]._expiry_handle._callback()
    _assert_capture_store_present(hass)
    _assert_capture_removed(store, capture_id)
    _assert_client_capture(client, second_capture)
    _assert_store_active(store, second_capture)
    clear_entry_capture(hass, entry.entry_id)
    assert KEY not in hass.data
    assert second_capture.frames == []


@pytest.mark.asyncio
async def test_installed_build_fingerprint_is_admin_only(
    hass: HomeAssistant,
    hass_ws_client: Any,
    hass_admin_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await async_register(hass)
    admin = await hass_ws_client()
    await admin.send_json_auto_id({"type": "allpowers_ble/hil/build"})
    result = await admin.receive_json()
    assert result["success"] is True
    payload = result["result"]
    assert payload["schema_version"] == 1
    assert len(payload["fingerprint"]) == 64
    assert set(payload) == {"schema_version", "fingerprint"}

    saved_groups = hass_admin_user.groups
    hass_admin_user.groups = []
    denied_ws = await hass_ws_client()
    await denied_ws.send_json_auto_id({"type": "allpowers_ble/hil/build"})
    denied = await denied_ws.receive_json()
    assert denied["success"] is False
    assert denied["error"]["code"] == "unauthorized"
    hass_admin_user.groups = saved_groups

    def fail_scan() -> str:
        raise OSError("private path must not reach the client")

    monkeypatch.setattr(hil_trace, "_integration_fingerprint", fail_scan)
    await admin.send_json_auto_id({"type": "allpowers_ble/hil/build"})
    failed = await admin.receive_json()
    assert failed["success"] is False
    assert failed["error"]["code"] == "scan_failed"
    assert failed["error"]["message"] == "Integration fingerprint unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_notice", ["LICENSE", "THIRD_PARTY_NOTICES.md"])
async def test_installed_build_fingerprint_matches_extracted_archive(
    hass: HomeAssistant,
    hass_ws_client: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    missing_notice: str,
) -> None:
    """The installed digest requires both notices and tracks ordinary files."""
    from custom_components import allpowers_ble
    from scripts.hil import environment
    from scripts.repository.release.build_release import build_release

    archive = tmp_path / "allpowers_ble.zip"
    build_release(archive, clean=False)
    config_dir = tmp_path / "config"
    package_dir = config_dir / "custom_components" / "allpowers_ble"
    package_dir.mkdir(parents=True)
    with ZipFile(archive) as source:
        source.extractall(package_dir)
    monkeypatch.setattr(allpowers_ble, "__file__", str(package_dir / "__init__.py"))

    runner_fingerprint = environment.local_integration_fingerprint()
    assert runner_fingerprint is not None

    await async_register(hass)
    ws = await hass_ws_client()
    await ws.send_json_auto_id({"type": "allpowers_ble/hil/build"})
    result = await ws.receive_json()
    assert result["success"] is True
    assert result["result"]["fingerprint"] == runner_fingerprint

    notice_path = package_dir / missing_notice
    original_notice = notice_path.read_bytes()
    notice_path.unlink()
    assert environment.local_integration_fingerprint() == runner_fingerprint

    await ws.send_json_auto_id({"type": "allpowers_ble/hil/build"})
    missing_result = await ws.receive_json()
    assert missing_result["success"] is True
    installed_fingerprint = missing_result["result"]["fingerprint"]
    assert installed_fingerprint != runner_fingerprint

    mismatch = environment.integration_build(
        json.loads((package_dir / "manifest.json").read_text(encoding="utf-8")),
        installed_fingerprint,
    )
    assert mismatch["build_match"] == "mismatch"
    assert mismatch["installed_commit"]["value"] is None
    assert mismatch["installed_commit"]["verified"] is False

    notice_path.write_bytes(original_notice)
    await ws.send_json_auto_id({"type": "allpowers_ble/hil/build"})
    restored_result = await ws.receive_json()
    assert restored_result["success"] is True
    assert restored_result["result"]["fingerprint"] == runner_fingerprint

    manifest = package_dir / "manifest.json"
    manifest.write_bytes(manifest.read_bytes() + b"\n")
    await ws.send_json_auto_id({"type": "allpowers_ble/hil/build"})
    changed_result = await ws.receive_json()
    assert changed_result["success"] is True
    assert changed_result["result"]["fingerprint"] != runner_fingerprint


@pytest.mark.asyncio
async def test_hil_capability_snapshot_is_admin_scoped_and_allowlisted(
    hass: HomeAssistant,
    hass_ws_client: Any,
    hass_admin_user: User,
) -> None:
    """The read-only capability endpoint rejects unsafe targets and private data."""
    await async_register_capabilities(hass)
    settings = SimpleNamespace(
        hardware_version="0.3",
        raw_hardware_version=0x03,
        firmware_version="0.2",
        raw_firmware_version=0x02,
    )
    coordinator = SimpleNamespace(
        data=SimpleNamespace(
            model_identity="R600",
            identity_conflicted=False,
            session_hardware_version="0.3",
            session_raw_hardware_version=0x03,
            settings=settings,
            status=SimpleNamespace(
                ac_enabled=True, dc_enabled=False, light_enabled=True
            ),
        ),
        settings_are_fresh=True,
        status_is_fresh=True,
        connected=True,
    )
    client = SimpleNamespace(
        options=SimpleNamespace(
            enable_car_charger=False,
            settings_keepalive=False,
            settings_keepalive_interval=540,
            settings_stale_timeout=600,
        ),
        active_session_generation=7,
        observed_route="local_adapter",
        session_status_notification_count=12,
        has_pending_transaction=False,
        write_authority_revoked=False,
        snapshot=lambda: coordinator.data,
        diagnostic_summary=lambda: capability_summary(
            generation=7,
            logical_connected=True,
            transport_connected=True,
            status_fresh=True,
            settings_fresh=True,
            route="local_adapter",
            status_notifications=12,
        ),
    )
    entry = MockConfigEntry(
        domain="allpowers_ble", data={}, state=ConfigEntryState.LOADED
    )
    entry.add_to_hass(hass)
    entry.runtime_data = SimpleNamespace(coordinator=coordinator, client=client)
    ws = await hass_ws_client()
    request = {
        "type": "allpowers_ble/hil/capabilities",
        "entry_id": entry.entry_id,
    }

    saved_groups = hass_admin_user.groups
    hass_admin_user.groups = []
    await ws.send_json_auto_id(request)
    denied = await ws.receive_json()
    assert denied["success"] is False
    assert denied["error"]["code"] == "unauthorized"
    hass_admin_user.groups = saved_groups

    await ws.send_json_auto_id({**request, "entry_id": "unknown-entry"})
    wrong_entry = await ws.receive_json()
    assert wrong_entry["success"] is False
    assert wrong_entry["error"]["code"] == "not_found"

    unloaded_entry = MockConfigEntry(
        domain="allpowers_ble", data={}, state=ConfigEntryState.NOT_LOADED
    )
    unloaded_entry.add_to_hass(hass)
    unloaded_entry.runtime_data = SimpleNamespace(
        coordinator=coordinator, client=client
    )
    await ws.send_json_auto_id({**request, "entry_id": unloaded_entry.entry_id})
    unloaded = await ws.receive_json()
    assert unloaded["success"] is False
    assert unloaded["error"]["code"] == "not_ready"

    await ws.send_json_auto_id(request)
    response = await ws.receive_json()
    assert response["success"] is True
    result = response["result"]
    assert result == {
        "schema_version": 2,
        "model": "R600",
        "profile": "r600-hw-0.3",
        "classification": "verified",
        "verified": True,
        "identity_conflicted": False,
        "hardware_revision": "0.3",
        "raw_hardware_revision": 0x03,
        "firmware_revision": "0.2",
        "raw_firmware_revision": 0x02,
        "settings_options": {
            "keepalive_enabled": False,
            "keepalive_interval_seconds": 540,
            "stale_timeout_seconds": 600,
        },
        "capabilities": {
            "read_telemetry": True,
            "write_output_controls": True,
            "write_settings_controls": True,
            "write_settings_keepalive": True,
            "car_charger_enabled": False,
        },
        "features": {
            feature: {
                "physical_presence": "unknown",
                "production_authorized": feature != "telemetry",
                "candidate_hil_eligible": False,
                "runtime_ready": True,
            }
            for feature in (
                "ac_output",
                "dc_output",
                "light_output",
                "eco_mode",
                "work_mode",
                "eco_timeout",
                "car_charger",
                "telemetry",
            )
        },
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "session_generation": 7,
        "observed_route": "local_adapter",
        "status_notification_count": 12,
        "pending_transaction": False,
        "output_states": {
            "ac_output": True,
            "dc_output": False,
            "light_output": True,
        },
    }
    assert entry.entry_id not in str(result)


@pytest.mark.asyncio
async def test_hil_real_websocket_expired_other_entry_detaches_its_client(
    hass: HomeAssistant, hass_ws_client: Any
) -> None:
    """An A timer must never remain attached or erase a newer B runtime."""
    await async_register(hass)
    first_client = _CaptureClient(10)
    second_client = _CaptureClient(11)
    first_entry = MockConfigEntry(domain="allpowers_ble", data={})
    second_entry = MockConfigEntry(domain="allpowers_ble", data={})
    first_entry.add_to_hass(hass)
    second_entry.add_to_hass(hass)
    first_entry.runtime_data = SimpleNamespace(client=first_client)
    second_entry.runtime_data = SimpleNamespace(client=second_client)
    ws = await hass_ws_client()
    start = {
        "type": "allpowers_ble/hil/start",
        "entry_id": first_entry.entry_id,
        "run_id": "test12345",
        "scenario_id": "first",
        "requested_route": "auto",
    }

    await ws.send_json_auto_id(start)
    first_response = await ws.receive_json()
    assert first_response["success"]
    first = _require_capture(first_client)
    first.record("notification_received", direction="rx", frame=b"A-secret")
    first_timer = first._expiry_handle
    assert first_timer is not None
    callback_attribute = "_callback"
    expiry_callback = getattr(first_timer, callback_attribute)

    # Cross-entry start must still be busy until A's monotonic TTL expires.
    await ws.send_json_auto_id(
        {**start, "entry_id": second_entry.entry_id, "scenario_id": "busy"}
    )
    busy = await ws.receive_json()
    assert not busy["success"] and busy["error"]["code"] == "busy"
    assert first_client.hil_capture is first and second_client.hil_capture is None

    first.started -= 121
    await ws.send_json_auto_id(
        {**start, "entry_id": second_entry.entry_id, "scenario_id": "second"}
    )
    second_response = await ws.receive_json()
    assert second_response["success"]
    second = _require_capture(second_client)
    _assert_client_detached(first_client)
    _assert_distinct_captures(first, second)
    assert first_timer.cancelled() and first._expiry_handle is None
    assert first.events == [] and first.frames == []
    store = hass.data[KEY]
    assert store.active is second

    # Even a forced late callback for A must not touch B.
    expiry_callback()
    _assert_store_keeps_capture(store, second_client, second)
    await ws.send_json_auto_id(
        {
            "type": "allpowers_ble/hil/fetch",
            "entry_id": first_entry.entry_id,
            "capture_id": first_response["result"]["capture_id"],
        }
    )
    removed = await ws.receive_json()
    assert removed["success"] is False
    clear_entry_capture(hass, second_entry.entry_id)
    assert second_client.hil_capture is None
    assert KEY not in hass.data
