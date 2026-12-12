"""Installed-Core end-to-end config-flow probe capture regression."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from time import monotonic
from typing import Any

import pytest
from bleak.backends.device import BLEDevice
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from scripts.hil import cli
from scripts.hil.api import HAAPIError

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble import const as const_module
from custom_components.allpowers_ble.client import ProbeConnectionTimeoutError
from custom_components.allpowers_ble.const import DOMAIN, SERVICE_UUID
from custom_components.allpowers_ble.hil.probe import (
    KEY,
    REGISTRY_KEY,
    TTL,
    async_register,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests._client_runtime.client_runtime_probe_support import ProbeClientWithStopNotify
from tests._client_runtime.support import AutoStatusClient, Services
from tests.ha_stubs import FakeClient, FakeDevice

pytestmark = pytest.mark.homeassistant

ADDRESS = "AA:BB:CC:DD:EE:FF"
OTHER_ADDRESS = "11:22:33:44:55:66"


def _discovery(address: str = ADDRESS) -> BluetoothServiceInfoBleak:
    return BluetoothServiceInfoBleak(
        name="ALLPOWERS R600",
        address=address,
        rssi=-55,
        manufacturer_data={},
        service_data={},
        service_uuids=[SERVICE_UUID],
        source="test",
        device=BLEDevice(address, "ALLPOWERS R600", {}),
        advertisement=None,
        connectable=True,
        time=monotonic(),
        tx_power=None,
    )


@pytest.mark.asyncio
async def test_real_ha_probe_reservation_blocks_same_address_and_allows_others(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    status_frame: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The active probe reserves its address across establishment and teardown."""
    del enable_custom_integrations
    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    clients = {
        ADDRESS: [
            ProbeClientWithStopNotify([status_frame]),
            ProbeClientWithStopNotify([status_frame]),
        ],
        OTHER_ADDRESS: [ProbeClientWithStopNotify([status_frame])],
    }
    calls: dict[str, int] = {ADDRESS: 0, OTHER_ADDRESS: 0}

    async def establish(*args: Any, **kwargs: Any) -> Any:
        del kwargs
        device = args[1]
        address = device.address.upper()
        calls[address] += 1
        if address == ADDRESS and calls[address] == 1:
            first_entered.set()
            await release_first.wait()
        return clients[address].pop(0)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda _hass, address, **_kwargs: BLEDevice(address, "ALLPOWERS R600", {}),
    )

    first_probe = asyncio.create_task(
        client_module.async_probe_device(
            hass,
            address=ADDRESS,
            advertised_name="ALLPOWERS R600",
            timeout=1.0,
        )
    )
    try:
        await asyncio.wait_for(first_entered.wait(), timeout=0.5)

        with pytest.raises(client_module.ProbeTransportOwnershipError):
            await client_module.async_probe_device(
                hass,
                address=ADDRESS,
                advertised_name="ALLPOWERS R600",
                timeout=1.0,
            )
        assert calls[ADDRESS] == 1

        runtime = client_module.AllpowersBLEClient(
            hass=hass,
            address=ADDRESS,
            advertised_name="ALLPOWERS R600",
            options=ConnectionOptions(),
        )
        with pytest.raises(client_module.ProbeTransportOwnershipError):
            await runtime._connect_once()
        assert calls[ADDRESS] == 1

        other = await client_module.async_probe_device(
            hass,
            address=OTHER_ADDRESS,
            advertised_name="ALLPOWERS R600",
            timeout=1.0,
        )
        assert other.status.battery_percent == 73
        assert calls[OTHER_ADDRESS] == 1

        release_first.set()
        first = await asyncio.wait_for(first_probe, timeout=1.0)
        assert first.status.battery_percent == 73
        assert calls[ADDRESS] == 1

        retry = await client_module.async_probe_device(
            hass,
            address=ADDRESS,
            advertised_name="ALLPOWERS R600",
            timeout=1.0,
        )
        assert retry.status.battery_percent == 73
        assert calls[ADDRESS] == 2
    finally:
        release_first.set()
        if not first_probe.done():
            first_probe.cancel()
            await asyncio.gather(first_probe, return_exceptions=True)


@pytest.mark.asyncio
async def test_real_ha_flow_blocks_entry_and_runtime_when_probe_cleanup_is_unresolved(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    status_frame: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unresolved temporary GATT owner cannot authorize a competing client."""
    del enable_custom_integrations

    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "bluetooth"},
        data=_discovery(),
    )
    assert flow["type"] == "form" and flow["step_id"] == "confirm"

    class StillConnectedProbe(ProbeClientWithStopNotify):
        async def disconnect(self) -> None:
            self.disconnect_calls += 1

    probe = StillConnectedProbe([status_frame])
    establish_calls = 0

    async def establish(*args: Any, **kwargs: Any) -> Any:
        nonlocal establish_calls
        del args, kwargs
        establish_calls += 1
        return probe

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )

    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert result["type"] == "form"
    assert result["errors"] == {"base": "transport_cleanup_failed"}
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert establish_calls == 1
    assert probe.is_connected
    assert probe.disconnect_calls == 1

    runtime = client_module.AllpowersBLEClient(
        hass=hass,
        address=ADDRESS,
        advertised_name="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    with pytest.raises(client_module.ProbeTransportOwnershipError):
        await runtime._connect_once()
    assert establish_calls == 1

    retry = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert retry["type"] == "form"
    assert retry["errors"] == {"base": "transport_cleanup_failed"}
    assert establish_calls == 1
    assert hass.config_entries.async_entries(DOMAIN) == []


@pytest.mark.asyncio
async def test_real_ha_flow_websocket_and_simulated_gatt_probe(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    hass_ws_client: Any,
    hass_admin_user: Any,
    notification_builder: Callable[[int, bytes], bytes],
    settings_frame: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Arm an actual Bluetooth flow then capture its normal HA form probe."""
    del enable_custom_integrations
    await async_register(hass)

    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "bluetooth"},
        data=_discovery(),
    )
    assert flow["type"] == "form" and flow["step_id"] == "confirm"
    flow_id = flow["flow_id"]
    assert flow_id in hass.data[REGISTRY_KEY]

    admin_ws = await hass_ws_client()
    await admin_ws.send_json_auto_id({"type": "allpowers_ble/hil/probe/list"})
    candidates = await admin_ws.receive_json()
    assert candidates["success"] is True
    offered = next(
        row for row in candidates["result"]["flows"] if row["flow_id"] == flow_id
    )
    assert offered["source"] == "bluetooth"
    assert offered["candidates"] == [
        {"token": offered["candidates"][0]["token"], "label": "Candidate 1"}
    ]
    token = offered["candidates"][0]["token"]
    assert ADDRESS not in token

    # Real WebSocket authorization rejects a non-admin before creating a capture.
    saved_groups = hass_admin_user.groups
    hass_admin_user.groups = []
    await admin_ws.send_json_auto_id(
        {
            "type": "allpowers_ble/hil/probe/arm",
            "flow_id": flow_id,
            "candidate_token": token,
            "run_id": "e2e-run-0001",
            "scenario_id": "real-ha-probe",
            "requested_route": "auto",
        }
    )
    unauthorized = await admin_ws.receive_json()
    assert unauthorized["success"] is False
    assert KEY not in hass.data
    hass_admin_user.groups = saved_groups

    wrong_target = {
        "type": "allpowers_ble/hil/probe/arm",
        "flow_id": flow_id,
        "candidate_token": "not-the-candidate-token",
        "run_id": "e2e-run-0001",
        "scenario_id": "real-ha-probe",
        "requested_route": "auto",
    }
    await admin_ws.send_json_auto_id(wrong_target)
    rejected = await admin_ws.receive_json()
    assert rejected["success"] is False
    assert KEY not in hass.data

    await admin_ws.send_json_auto_id({**wrong_target, "flow_id": "wrong-flow-id"})
    wrong_flow = await admin_ws.receive_json()
    assert wrong_flow["success"] is False

    await admin_ws.send_json_auto_id({**wrong_target, "candidate_token": token})
    armed = await admin_ws.receive_json()
    assert armed["success"] is True
    capture_id = armed["result"]["capture_id"]

    probe_status_frame = notification_builder(
        0x01,
        bytes((0x13, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
    )
    runtime_status_frame = notification_builder(
        0x01,
        bytes((0x13, 61, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78)),
    )
    assert probe_status_frame != runtime_status_frame
    probe = ProbeClientWithStopNotify([settings_frame, probe_status_frame])
    runtime = AutoStatusClient(runtime_status_frame)
    connections = [probe, runtime]

    async def establish(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        return connections.pop(0)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )

    # Submit the ordinary confirm form through Home Assistant's FlowManager.
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] == "create_entry"
    assert result["data"]["address"] == ADDRESS
    assert probe.writes == [client_module.encode_status_request()]
    assert probe.stop_notify_calls == 1
    assert probe.disconnect_calls == 1

    # Fetch through the same authenticated WS API; response is sealed/private.
    await admin_ws.send_json_auto_id(
        {
            "type": "allpowers_ble/hil/probe/fetch",
            "flow_id": flow_id,
            "capture_id": capture_id,
        }
    )
    fetched = await admin_ws.receive_json()
    assert fetched["success"] is True
    capture = fetched["result"]
    assert capture["schema_version"] == 2
    assert capture["capture_scope"] == "config_probe"
    assert capture["probe_outcome"] == "success"
    assert capture["capture_complete"] is True
    assert capture["qualification_allowed"] is False
    assert capture["observed_route"] == "unverified"
    assert capture["dropped_events"] == capture["dropped_frames"] == 0
    assert capture["frame_count"] == 3
    frames = capture["frames"]
    assert [frame["direction"] for frame in frames] == ["tx", "rx", "rx"]
    assert frames[0]["command_type"] == "status_request"
    tx_ids = {
        frame.get("transaction_id") for frame in frames if frame["direction"] == "tx"
    }
    assert len(tx_ids) == 1 and None not in tx_ids
    correlated_rx = [frame for frame in frames if frame["direction"] == "rx"]
    assert all(frame.get("transaction_id") in tx_ids for frame in correlated_rx)
    events = [row["event"] for row in capture["events"]]
    required_order = (
        "probe_armed",
        "probe_started",
        "connect_attempt",
        "route_observed",
        "connected",
        "probe_gatt_validated",
        "probe_notify_started",
        "write_attempt",
        "notification_received",
        "notification_decoded",
        "probe_status_received",
        "write_ok",
        "probe_notify_stopped",
        "probe_disconnect_attempted",
        "disconnected",
        "probe_succeeded",
    )
    positions = [events.index(event) for event in required_order]
    assert positions == sorted(positions), list(enumerate(events))
    correlation_events = {
        row["event"]: row.get("transaction_id")
        for row in capture["events"]
        if row["event"]
        in {
            "write_attempt",
            "write_ok",
            "notification_received",
            "notification_decoded",
            "probe_status_received",
        }
    }
    assert set(correlation_events) == {
        "write_attempt",
        "write_ok",
        "notification_received",
        "notification_decoded",
        "probe_status_received",
    }
    assert set(correlation_events.values()) == tx_ids
    assert ADDRESS not in str(capture["events"])
    assert ADDRESS not in str(capture["frames"])
    assert hass.data[KEY].sealed[capture_id].user_id == hass_admin_user.id
    assert capture["flow_id"] == flow_id
    assert capture["probe_outcome"] == "success"
    assert flow_id not in hass.data.get(REGISTRY_KEY, {})

    other_admin = await hass.auth.async_create_user(
        "HIL probe other admin", group_ids=[GROUP_ID_ADMIN]
    )
    refresh = await hass.auth.async_create_refresh_token(
        other_admin, "http://127.0.0.1"
    )
    other_ws = await hass_ws_client(hass, hass.auth.async_create_access_token(refresh))
    await other_ws.send_json_auto_id(
        {
            "type": "allpowers_ble/hil/probe/fetch",
            "flow_id": flow_id,
            "capture_id": capture_id,
        }
    )
    isolated = await other_ws.receive_json()
    assert isolated["success"] is False
    assert isolated["error"]["code"] == "not_found"

    # The real created entry may initialize its runtime; release it and the
    # deliberately private sealed capture before pytest's leak checks.
    entries = hass.config_entries.async_entries(DOMAIN)
    loaded_entries = [
        entry for entry in entries if entry.state is ConfigEntryState.LOADED
    ]
    assert len(loaded_entries) == 1
    runtime_client = loaded_entries[0].runtime_data.client
    assert runtime_client._ready_event.is_set()
    runtime_status = runtime_client.snapshot().status
    assert runtime_status is not None
    assert runtime_status.battery_percent == 61
    assert runtime.status_requests == 1
    assert runtime.writes == [client_module.encode_status_request()]
    for entry in loaded_entries:
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert runtime.disconnect_calls == 1
    store = hass.data[KEY]
    sealed_capture = store.find(capture_id)
    assert sealed_capture is not None
    store.remove(sealed_capture)
    sealed_capture.erase()
    if store.empty():
        hass.data.pop(KEY, None)


@pytest.mark.asyncio
async def test_real_ha_successful_probe_then_silent_runtime_readiness_timeout(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    status_frame: bytes,
    settings_frame: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Probe telemetry cannot satisfy the later runtime session's readiness."""
    del enable_custom_integrations

    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "bluetooth"},
        data=_discovery(),
    )
    assert flow["type"] == "form" and flow["step_id"] == "confirm"

    probe = ProbeClientWithStopNotify([settings_frame, status_frame])
    runtime = FakeClient()
    runtime.services = Services()
    connections = [probe, runtime]
    connection_count = 0

    async def establish(*args: Any, **kwargs: Any) -> Any:
        nonlocal connection_count
        del args, kwargs
        connection_count += 1
        return connections.pop(0)

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    monkeypatch.setattr(const_module, "INITIAL_DATA_TIMEOUT", 0.01)

    registered_callbacks: list[Any] = []
    registration_history: list[Any] = []
    unsubscription_history: list[Any] = []

    def register_callback(
        hass: HomeAssistant, callback: Any, matcher: Any, mode: Any
    ) -> Callable[[], None]:
        del hass, matcher, mode
        registered_callbacks.append(callback)
        registration_history.append(callback)

        def unsubscribe() -> None:
            registered_callbacks.remove(callback)
            unsubscription_history.append(callback)

        return unsubscribe

    monkeypatch.setattr(
        client_module.bluetooth, "async_register_callback", register_callback
    )

    observed_timeouts: list[float] = []
    original_wait_ready = client_module.AllpowersBLEClient.async_wait_ready

    async def observe_wait_ready(
        client: client_module.AllpowersBLEClient, timeout: float
    ) -> None:
        try:
            await original_wait_ready(client, timeout)
        except TimeoutError:
            observed_timeouts.append(timeout)
            raise

    monkeypatch.setattr(
        client_module.AllpowersBLEClient, "async_wait_ready", observe_wait_ready
    )

    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not hasattr(entry, "runtime_data")
    assert observed_timeouts == [0.01]
    assert connection_count == 2
    assert probe.writes == [client_module.encode_status_request()]
    assert probe.stop_notify_calls == 1
    assert probe.disconnect_calls == 1
    assert runtime.writes == [client_module.encode_status_request()]
    assert runtime.disconnect_calls == 1
    assert not runtime.is_connected
    assert len(registration_history) == 1
    assert unsubscription_history == registration_history
    assert registered_callbacks == []


@pytest.mark.asyncio
async def test_real_ha_duplicate_flows_require_explicit_selection_and_isolate_capture(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    hass_ws_client: Any,
    status_frame: bytes,
    settings_frame: bytes,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Duplicate flow labels require a current-list choice; another flow cannot consume it."""
    del enable_custom_integrations
    address_b = "BB:CC:DD:EE:FF:00"
    await async_register(hass)
    flow_a = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "bluetooth"},
        data=_discovery(),
    )
    flow_b = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "bluetooth"},
        data=_discovery(address_b),
    )
    flow_a_id = flow_a["flow_id"]
    flow_b_id = flow_b["flow_id"]
    ws = await hass_ws_client()
    await ws.send_json_auto_id({"type": "allpowers_ble/hil/probe/list"})
    listed = await ws.receive_json()
    assert listed["success"] is True
    flows = listed["result"]["flows"]
    assert len(flows) == 2
    candidate_a = next(row for row in flows if row["flow_id"] == flow_a_id)
    candidate_b = next(row for row in flows if row["flow_id"] == flow_b_id)
    assert candidate_a["source"] == candidate_b["source"] == "bluetooth"
    assert candidate_a["step"] == candidate_b["step"] == "confirm"
    assert candidate_a["candidates"][0]["label"] == "Candidate 1"
    assert candidate_b["candidates"][0]["label"] == "Candidate 1"

    unscoped = cli.make_parser().parse_args(
        [
            "probe-trace",
            "--ha-url",
            "https://example.test",
            "--non-interactive",
            "--candidate",
            "1",
        ]
    )
    with pytest.raises(HAAPIError, match="ambiguous across flows"):
        cli._select_probe(listed["result"], unscoped)
    assert KEY not in hass.data

    selected_args = cli.make_parser().parse_args(
        ["probe-trace", "--ha-url", "https://example.test"]
    )
    monkeypatch.setattr("builtins.input", lambda *_args: "1")
    selected_flow, selected_token = cli._select_probe(listed["result"], selected_args)
    assert selected_flow == flow_a_id
    assert selected_token == candidate_a["candidates"][0]["token"]
    assert selected_token != candidate_b["candidates"][0]["token"]

    await ws.send_json_auto_id(
        {
            "type": "allpowers_ble/hil/probe/arm",
            "flow_id": selected_flow,
            "candidate_token": selected_token,
            "run_id": "duplicate-flow-run-1",
            "scenario_id": "duplicate-flow-isolation",
            "requested_route": "auto",
        }
    )
    armed = await ws.receive_json()
    assert armed["success"] is True
    capture_id = armed["result"]["capture_id"]
    active_capture = hass.data[KEY].active
    assert active_capture is not None
    assert active_capture.flow_id == flow_a_id
    assert active_capture.candidate_token == selected_token

    clients: list[ProbeClientWithStopNotify] = []

    async def establish(*args: Any, **kwargs: Any) -> ProbeClientWithStopNotify:
        del args, kwargs
        client = ProbeClientWithStopNotify([settings_frame, status_frame])
        clients.append(client)
        return client

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )

    result_b = await hass.config_entries.flow.async_configure(flow_b_id, {})
    assert result_b["type"] == "create_entry"
    assert result_b["data"]["address"] == address_b
    assert active_capture.probe_state == "armed"
    assert [row["event"] for row in active_capture.snapshot()["events"]] == [
        "probe_armed"
    ]

    result_a = await hass.config_entries.flow.async_configure(flow_a_id, {})
    assert result_a["type"] == "create_entry"
    assert result_a["data"]["address"] == ADDRESS
    assert len(clients) >= 2
    assert active_capture.probe_outcome == "success"
    assert active_capture.flow_id == flow_a_id
    assert active_capture.snapshot()["frame_count"] == 3

    await ws.send_json_auto_id(
        {
            "type": "allpowers_ble/hil/probe/fetch",
            "flow_id": flow_a_id,
            "capture_id": capture_id,
        }
    )
    fetched = await ws.receive_json()
    assert fetched["success"] is True
    assert fetched["result"]["flow_id"] == flow_a_id
    assert fetched["result"]["probe_outcome"] == "success"
    assert fetched["result"]["frame_count"] == 3
    assert ADDRESS not in str(fetched["result"]["events"])
    assert address_b not in str(fetched["result"]["events"])

    output = capsys.readouterr()
    assert flow_a_id not in output.out + output.err
    assert flow_b_id not in output.out + output.err
    assert selected_token not in output.out + output.err
    assert ADDRESS not in output.out + output.err
    assert address_b not in output.out + output.err

    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state.value == "loaded":
            await hass.config_entries.async_unload(entry.entry_id)
    store = hass.data[KEY]
    captured = store.find(capture_id)
    assert captured is not None
    store.remove(captured)
    captured.erase()
    if store.empty():
        hass.data.pop(KEY, None)


@pytest.mark.asyncio
async def test_real_ha_flow_cancellation_makes_candidate_ineligible(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    hass_ws_client: Any,
) -> None:
    """A cancelled real flow cannot be listed or armed through the WS API."""
    del enable_custom_integrations
    await async_register(hass)
    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "bluetooth"},
        data=_discovery(),
    )
    flow_id = flow["flow_id"]
    ws = await hass_ws_client()
    await ws.send_json_auto_id({"type": "allpowers_ble/hil/probe/list"})
    listed = await ws.receive_json()
    candidate = listed["result"]["flows"][0]["candidates"][0]["token"]
    await ws.send_json_auto_id(
        {
            "type": "allpowers_ble/hil/probe/arm",
            "flow_id": flow_id,
            "candidate_token": candidate,
            "run_id": "cancel-run-0001",
            "scenario_id": "cancel-flow",
            "requested_route": "auto",
        }
    )
    armed = await ws.receive_json()
    assert armed["success"] is True
    hass.config_entries.flow.async_abort(flow_id)
    assert flow_id not in hass.data.get(REGISTRY_KEY, {})
    assert KEY not in hass.data

    await ws.send_json_auto_id({"type": "allpowers_ble/hil/probe/list"})
    listed = await ws.receive_json()
    assert listed["success"] is True
    assert all(row["flow_id"] != flow_id for row in listed["result"]["flows"])


@pytest.mark.asyncio
async def test_real_ha_failed_probe_and_expired_capture_cleanup(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    hass_ws_client: Any,
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    """Failed probes seal safe evidence; expired captures erase through WS."""
    del enable_custom_integrations
    await async_register(hass)
    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "bluetooth"},
        data=_discovery(),
    )
    flow_id = flow["flow_id"]
    ws = await hass_ws_client()
    await ws.send_json_auto_id({"type": "allpowers_ble/hil/probe/list"})
    listed = await ws.receive_json()
    token = listed["result"]["flows"][0]["candidates"][0]["token"]
    arm_request = {
        "type": "allpowers_ble/hil/probe/arm",
        "flow_id": flow_id,
        "candidate_token": token,
        "run_id": "failure-run-0001",
        "scenario_id": "connect-failure",
        "requested_route": "auto",
    }
    await ws.send_json_auto_id(arm_request)
    armed = await ws.receive_json()
    assert armed["success"] is True
    failure_id = armed["result"]["capture_id"]

    async def fail_connect(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise ProbeConnectionTimeoutError("simulated connection timeout")

    monkeypatch.setattr(client_module, "establish_connection", fail_connect)
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] == "form"
    assert result["errors"] == {"base": "cannot_connect"}
    await ws.send_json_auto_id(
        {
            "type": "allpowers_ble/hil/probe/fetch",
            "flow_id": flow_id,
            "capture_id": failure_id,
        }
    )
    fetched = await ws.receive_json()
    assert fetched["success"] is True
    assert fetched["result"]["probe_outcome"] == "failure"
    assert fetched["result"]["capture_complete"] is True
    assert fetched["result"]["frame_count"] == 0

    # Re-arm the still-active flow, then expire through the same real WS API.
    await ws.send_json_auto_id({"type": "allpowers_ble/hil/probe/list"})
    listed_again = await ws.receive_json()
    token = listed_again["result"]["flows"][0]["candidates"][0]["token"]
    await ws.send_json_auto_id(
        {
            **arm_request,
            "candidate_token": token,
            "run_id": "expired-run-0001",
            "scenario_id": "expired-capture",
        }
    )
    expired_arm = await ws.receive_json()
    assert expired_arm["success"] is True
    active = hass.data[KEY].active
    assert active is not None
    expired_capture = active
    expired_capture_id = expired_arm["result"]["capture_id"]
    active.started -= TTL + 1
    await ws.send_json_auto_id(
        {
            "type": "allpowers_ble/hil/probe/fetch",
            "flow_id": flow_id,
            "capture_id": expired_capture_id,
        }
    )
    expired = await ws.receive_json()
    assert expired["success"] is False
    assert expired["error"]["code"] == "expired"
    store = hass.data[KEY]
    assert store.active is None
    assert failure_id in store.sealed
    assert store.find(expired_capture_id) is None
    assert expired_capture.target_address is None
    assert expired_capture.candidate_token is None

    # A late fetch is generic not_found after the expired capture was erased.
    await ws.send_json_auto_id(
        {
            "type": "allpowers_ble/hil/probe/fetch",
            "flow_id": flow_id,
            "capture_id": expired_capture_id,
        }
    )
    late_fetch = await ws.receive_json()
    assert late_fetch["success"] is False
    assert late_fetch["error"]["code"] == "not_found"
    assert store.find(expired_capture_id) is None

    hass.config_entries.flow.async_abort(flow_id)
    assert REGISTRY_KEY not in hass.data

    # Reopen the intended form and arm using its fresh listing/token.
    retry_flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "bluetooth"},
        data=_discovery(),
    )
    retry_flow_id = retry_flow["flow_id"]
    await ws.send_json_auto_id({"type": "allpowers_ble/hil/probe/list"})
    retry_listing = await ws.receive_json()
    assert retry_listing["success"] is True
    retry_args = cli.make_parser().parse_args(
        [
            "probe-trace",
            "--ha-url",
            "https://example.test",
            "--non-interactive",
        ]
    )
    retry_selected_flow, retry_token = cli._select_probe(
        retry_listing["result"], retry_args
    )
    assert retry_selected_flow == retry_flow_id
    await ws.send_json_auto_id(
        {
            "type": "allpowers_ble/hil/probe/arm",
            "flow_id": retry_selected_flow,
            "candidate_token": retry_token,
            "run_id": "recovery-run-0001",
            "scenario_id": "recovery-after-expiry",
            "requested_route": "auto",
        }
    )
    retry_armed = await ws.receive_json()
    assert retry_armed["success"] is True
    retry_capture_id = retry_armed["result"]["capture_id"]

    fake = ProbeClientWithStopNotify([settings_frame, status_frame])

    async def establish(*args: Any, **kwargs: Any) -> ProbeClientWithStopNotify:
        del args, kwargs
        return fake

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )
    retry_result = await hass.config_entries.flow.async_configure(retry_flow_id, {})
    assert retry_result["type"] == "create_entry"
    assert retry_result["data"]["address"] == ADDRESS
    await ws.send_json_auto_id(
        {
            "type": "allpowers_ble/hil/probe/fetch",
            "flow_id": retry_flow_id,
            "capture_id": retry_capture_id,
        }
    )
    retry_fetched = await ws.receive_json()
    assert retry_fetched["success"] is True
    assert retry_fetched["result"]["probe_outcome"] == "success"
    assert retry_fetched["result"]["frame_count"] == 3
    assert retry_fetched["result"]["qualification_allowed"] is False

    sealed_failure = store.find(failure_id)
    assert sealed_failure is not None
    store.remove(sealed_failure)
    sealed_failure.erase()
    retry_capture = store.find(retry_capture_id)
    assert retry_capture is not None
    store.remove(retry_capture)
    retry_capture.erase()
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state.value == "loaded":
            await hass.config_entries.async_unload(entry.entry_id)
    if store.empty():
        hass.data.pop(KEY, None)
