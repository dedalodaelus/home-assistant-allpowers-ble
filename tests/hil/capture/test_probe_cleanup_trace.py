"""Probe trace semantics for completed and unresolved transport cleanup."""

from __future__ import annotations

import asyncio
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from bleak.exc import BleakError

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.hil.probe import (
    ProbeCapture,
    consume_probe,
    finish_probe,
    register_flow_candidates,
    ws_probe_arm,
    ws_probe_list,
)
from custom_components.allpowers_ble.hil.trace import KEY
from tests._client_runtime.client_runtime_probe_support import (
    ProbeClient,
    ProbeClientWithStopNotify,
)
from tests.ha_stubs import FakeDevice
from tests.helpers import ADDRESS, FakeHass


class FlowManager:
    """Minimal active config-flow state used by an opt-in probe capture."""

    flows = {"flow-a": "user"}

    def async_progress(self) -> list[dict[str, Any]]:
        return [
            {
                "flow_id": flow_id,
                "handler": "allpowers_ble",
                "context": {"source": source, "private": ADDRESS},
            }
            for flow_id, source in self.flows.items()
        ]

    def async_get(self, flow_id: str) -> dict[str, Any] | None:
        if flow_id in self.flows:
            return {"flow_id": flow_id, "handler": "allpowers_ble", "type": "form"}
        return None


def _setup_case() -> tuple[Any, Any]:
    hass: Any = FakeHass()
    hass.config_entries.flow = FlowManager()
    hass.config_entries.async_get_entry = lambda _entry_id: None
    connection = MagicMock()
    connection.user.is_admin = True
    connection.user.id = "admin-a"
    return hass, connection


async def _call_ws(handler: Any, *args: Any) -> Any:
    return await cast(Any, handler)(*args)


async def _arm(hass: Any, connection: Any) -> ProbeCapture:
    register_flow_candidates(hass, "flow-a", "user", [ADDRESS])
    await _call_ws(ws_probe_list, hass, connection, {"id": 1})
    listed = connection.send_result.call_args.args[1]["flows"]
    token = listed[0]["candidates"][0]["token"]
    await _call_ws(
        ws_probe_arm,
        hass,
        connection,
        {
            "id": 2,
            "flow_id": "flow-a",
            "candidate_token": token,
            "run_id": "run12345",
            "scenario_id": "probe-status",
            "requested_route": "auto",
        },
    )
    capture = hass.data[KEY].active
    assert isinstance(capture, ProbeCapture)
    return capture


def _patch_probe(monkeypatch: pytest.MonkeyPatch, client: ProbeClient) -> None:
    async def establish(*args: Any, **kwargs: Any) -> ProbeClient:
        del args, kwargs
        return client

    monkeypatch.setattr(client_module, "establish_connection", establish)
    monkeypatch.setattr(
        client_module.bluetooth,
        "async_ble_device_from_address",
        lambda *args, **kwargs: FakeDevice(),
    )


@pytest.mark.asyncio
async def test_confirmed_lost_link_emits_disconnected_without_failure(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    hass, connection = _setup_case()
    capture = await _arm(hass, connection)

    class LostLinkClient(ProbeClient):
        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            await super().write_gatt_char(characteristic, data, response=response)
            self.is_connected = False

        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            raise BleakError("proxy link already lost")

    tracer = consume_probe(hass, "flow-a", ADDRESS)
    assert tracer is not None
    _patch_probe(monkeypatch, LostLinkClient([status_frame]))
    try:
        await client_module.async_probe_device(
            hass,
            address=ADDRESS,
            advertised_name="ALLPOWERS R600",
            timeout=0.1,
            observer=tracer,
        )
        finish_probe(tracer, "success")
        events = [row["event"] for row in capture.snapshot()["events"]]
        assert "disconnected" in events
        assert "probe_disconnect_unconfirmed" not in events
        assert "probe_disconnect_failed" not in events
    finally:
        capture.erase()


@pytest.mark.asyncio
async def test_down_link_without_release_proof_has_release_unconfirmed_reason(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    hass, connection = _setup_case()
    capture = await _arm(hass, connection)

    class UncertainLostLinkClient(ProbeClient):
        async def write_gatt_char(
            self,
            characteristic: object,
            data: bytes,
            *,
            response: bool,
        ) -> None:
            await super().write_gatt_char(characteristic, data, response=response)
            self.is_connected = False

        async def disconnect(self) -> None:
            self.disconnect_calls += 1
            raise RuntimeError("release result unavailable")

    tracer = consume_probe(hass, "flow-a", ADDRESS)
    assert tracer is not None
    _patch_probe(monkeypatch, UncertainLostLinkClient([status_frame]))
    try:
        with pytest.raises(client_module.ProbeTransportOwnershipError):
            await client_module.async_probe_device(
                hass,
                address=ADDRESS,
                advertised_name="ALLPOWERS R600",
                timeout=0.1,
                observer=tracer,
            )
        finish_probe(tracer, "failure", reason="transport_cleanup_failed")
        rows = capture.snapshot()["events"]
        assert any(
            row["event"] == "probe_disconnect_unconfirmed"
            and row.get("reason_category") == "release_unconfirmed"
            for row in rows
        )
        assert any(row["event"] == "probe_disconnect_failed" for row in rows)
        assert "disconnected" not in [row["event"] for row in rows]
    finally:
        capture.erase()


@pytest.mark.asyncio
async def test_pending_stop_notify_trace_has_no_disconnect_or_disconnected(
    monkeypatch: pytest.MonkeyPatch, status_frame: bytes
) -> None:
    monkeypatch.setattr(client_module, "WRITE_TIMEOUT", 0.01)
    hass, connection = _setup_case()
    capture = await _arm(hass, connection)
    stop_entered = asyncio.Event()
    finish_stop = asyncio.Event()
    stop_finished = asyncio.Event()

    class PendingStopClient(ProbeClientWithStopNotify):
        async def stop_notify(self, characteristic: object) -> None:
            del characteristic
            self.stop_notify_calls += 1
            self.is_connected = False
            stop_entered.set()
            try:
                await finish_stop.wait()
            except asyncio.CancelledError:
                await finish_stop.wait()
            stop_finished.set()

    fake = PendingStopClient([status_frame])
    tracer = consume_probe(hass, "flow-a", ADDRESS)
    assert tracer is not None
    _patch_probe(monkeypatch, fake)
    try:
        with pytest.raises(client_module.ProbeTransportOwnershipError):
            await client_module.async_probe_device(
                hass,
                address=ADDRESS,
                advertised_name="ALLPOWERS R600",
                timeout=0.1,
                observer=tracer,
            )
        await asyncio.wait_for(stop_entered.wait(), timeout=1)
        finish_probe(tracer, "failure", reason="transport_cleanup_failed")
        events = [row["event"] for row in capture.snapshot()["events"]]
        assert fake.disconnect_calls == 0
        assert "probe_notify_stop_failed" in events
        assert "probe_disconnect_unconfirmed" in events
        assert "probe_disconnect_failed" in events
        assert "disconnected" not in events
    finally:
        finish_stop.set()
        await asyncio.wait_for(stop_finished.wait(), timeout=1)
        capture.erase()
