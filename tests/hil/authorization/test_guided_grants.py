"""Guided candidate execution through scoped backend grants and fake BLE."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from custom_components.allpowers_ble.hil import write as hil_write
from custom_components.allpowers_ble.const import NOTIFY_UUID, SERVICE_UUID, WRITE_UUID
from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.device_client.model_support import (
    ModelFeature,
    PhysicalPresence,
)
from tests._client_logic.support import (
    _connected_client,
    _set_schedule_status_refresh,
    _set_runtime_model_support,
    _settings,
    _status,
)

from tests.hil.support.write_grants import _Connection, _FakeHass


def _assert_guided_executor_result(
    parent: Path,
    tier_status: int,
    expected_outcome: str,
    expected_write_count: int,
    failure: str | None,
    fake_ble: Any,
) -> None:
    import hashlib
    import json

    from custom_components.allpowers_ble.protocol import encode_output_control

    execution = json.loads((parent / "tier-execution.json").read_text())
    result = execution["steps"][0]
    if expected_outcome == "pass":
        assert tier_status == 0
        assert execution["review_state"] == "pending"
        assert result["human_review"] == "pending"
        assert execution["device"] == {
            "model": "S500",
            "hardware_version": "1",
            "firmware_version": "1",
        }
        assert execution["requested_route"] == "auto"
        assert execution["verified_routes"] == ["local_adapter"]
        assert result["observed_routes"] == ["local_adapter"]
    else:
        assert tier_status == 2
    if failure in {"grant_denied", "restore_ambiguous"}:
        assert execution["steps"][1]["outcome"] == "blocked"
        assert result["reason"] in execution["steps"][1]["reason"]
    if failure == "restore_ambiguous":
        assert "restor" in result["reason"].lower()
        assert len(fake_ble.writes) == 2
    if failure == "grant_denied":
        assert len(fake_ble.writes) == 0
        assert "denied" in result["reason"].lower()
    assert result["outcome"] == expected_outcome, result
    assert len(fake_ble.writes) == expected_write_count
    expected_packets = [
        encode_output_control(dc=True, ac=False, light=True),
        encode_output_control(dc=False, ac=False, light=True),
    ][:expected_write_count]
    assert fake_ble.writes == expected_packets
    if expected_outcome == "pass":
        evidence = json.loads((parent / "tier-dc_output_cycle.json").read_text())
        assert evidence["outcome"] == "pass"
        assert [action["confirmed"] for action in evidence["actions"]] == [True, True]
        assert all(action["trace_complete"] for action in evidence["actions"])
        assert all(
            action["transaction"]["kind"] == "output"
            and action["transaction"]["session_generation"] == 1
            for action in evidence["actions"]
        )
        trace_artifacts = [
            item for action in evidence["actions"] for item in action["trace_evidence"]
        ]
        assert {item["path"].rsplit("/", 1)[-1] for item in trace_artifacts} == {
            "trace.json",
            "events.jsonl",
            "frames.jsonl",
        }
        for item in trace_artifacts:
            path = parent / item["path"]
            assert hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]
        metadata = json.loads(
            (parent / evidence["actions"][0]["trace_path"] / "trace.json").read_text()
        )
        assert metadata["observed_route"] == "local_adapter"
        assert metadata["route_observations"][0]["session_generation"] == 1
        assert "token" not in json.dumps(evidence).lower()
    else:
        evidence_path = parent / "tier-dc_output_cycle.json"
        if evidence_path.exists():
            evidence = json.loads(evidence_path.read_text())
            assert evidence["outcome"] == "inconclusive"
            if failure == "change_trace_corrupt":
                assert evidence["actions"][0]["trace_valid"] is False
                assert evidence["actions"][1]["trace_complete"] is True
                assert evidence["restored_state"] == "off"
        assert result["outcome"] != "pass"


@pytest.mark.parametrize(
    ("answers", "failure", "expected_outcome", "expected_write_count"),
    [
        (["1", "1", "1", "1", "1"], None, "pass", 2),
        (["2"], None, "skipped", 0),
        (["1", "1"], "trace_start_denied", "inconclusive", 0),
        (["1", "1"], "grant_denied", "inconclusive", 0),
        (["1", "1"], "disconnect", "inconclusive", 1),
        (["1", "1", "1", "1", "1"], "change_trace_corrupt", "inconclusive", 2),
        (["1", "1", "1", "1", "1"], "restore_ambiguous", "inconclusive", 2),
    ],
)
def test_guided_candidate_executor_uses_backend_grants_and_fake_ble(
    notification_builder: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    answers: list[str],
    failure: str | None,
    expected_outcome: str,
    expected_write_count: int,
) -> None:
    """Drive the CLI executor through real grant handlers and the Fake BLE client."""
    from contextlib import contextmanager
    from time import monotonic

    from scripts.hil import api as hil_api
    from scripts.hil import cli as hil_cli
    from scripts.hil.discovery import Device
    from custom_components.allpowers_ble.route_attribution import ConnectedRoute

    client, fake_ble = _connected_client()
    client._status = _status()
    client._status_monotonic = monotonic()
    client._settings = _settings(firmware_version="test-fw")
    client._settings_monotonic = monotonic()
    client._session_hardware_revision = ("test-hw", 1)
    client._connected_route = (
        1,
        ConnectedRoute("local_adapter", "bluez", "bluez_device_path", "hci0"),
    )
    _set_schedule_status_refresh(client, lambda: None)
    support = SimpleNamespace(model="SYNTHETIC TEST MODEL", profile="synthetic-v1")
    _set_runtime_model_support(client, support)
    coordinator = SimpleNamespace(
        data=SimpleNamespace(
            session_hardware_version="test-hw",
            settings=_settings(firmware_version="test-fw"),
            identity_conflicted=False,
        ),
        settings_are_fresh=True,
        status_is_fresh=True,
    )
    hass = _FakeHass(SimpleNamespace(client=client, coordinator=coordinator))
    monkeypatch.setattr(
        hil_write, "runtime_model_support", lambda _coordinator: support
    )
    candidate = SimpleNamespace(
        hil_candidate_eligible=True, physical_presence=PhysicalPresence.PRESENT
    )
    monkeypatch.setattr(
        hil_write, "model_feature_capability", lambda _support, _feature: candidate
    )
    monkeypatch.setattr(
        client_module, "model_feature_capability", lambda _support, _feature: candidate
    )

    def validator(profile: Any, status: Any) -> bool:
        return profile == "synthetic-v1" and isinstance(status, type(_status()))

    policy = hil_write.CandidatePolicy(
        model=support.model,
        hardware="test-hw",
        firmware="test-fw",
        profile=support.profile,
        feature=ModelFeature.DC_OUTPUT,
        gatt_contract=(SERVICE_UUID, WRITE_UUID, NOTIFY_UUID),
        physical_presence=PhysicalPresence.PRESENT,
        semantic_validator=validator,
    )
    monkeypatch.setattr(
        hil_write,
        "CANDIDATE_POLICIES",
        {(support.model, "test-hw", "test-fw", ModelFeature.DC_OUTPUT): policy},
    )
    original_write = fake_ble.write_gatt_char
    loop = asyncio.new_event_loop()

    async def write_and_confirm(
        characteristic: Any, data: bytes, *, response: bool
    ) -> None:
        await original_write(characteristic, data, response=response)
        write_number = len(fake_ble.writes)
        if failure == "disconnect" and write_number == 1:
            from bleak.exc import BleakError

            raise BleakError("synthetic disconnect after GATT write")
        if failure == "restore_ambiguous" and write_number == 2:
            from bleak.exc import BleakError

            raise BleakError("synthetic ambiguous restoration write")
        output_flags = data[7]
        status_flags = (
            (0x01 if output_flags & 0x01 else 0)
            | (0x02 if output_flags & 0x02 else 0)
            | (0x10 if output_flags & 0x20 else 0)
        )
        status_packet = notification_builder(
            0x01, bytes((status_flags, 50, 0, 100, 0, 25, 0, 90))
        )
        from tests._client_logic.support import fake_notification_characteristic

        client._notification_handler(
            fake_notification_characteristic(), bytearray(status_packet)
        )

    monkeypatch.setattr(fake_ble, "write_gatt_char", write_and_confirm)

    class FakeHA:
        origin = "https://example.test"

        def __init__(self) -> None:
            self.state = "off"
            self.trace_stops = 0

        def hil_capabilities(self, _entry_id: str) -> dict[str, Any]:
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "pending_transaction": False,
                "session_generation": 1,
                "schema_version": 2,
                "output_states": {
                    "ac_output": None,
                    "dc_output": self.state == "on",
                    "light_output": None,
                },
                "features": {
                    "dc_output": {
                        "physical_presence": "present",
                        "candidate_hil_eligible": True,
                        "production_authorized": False,
                        "runtime_ready": True,
                    }
                },
            }

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            from custom_components.allpowers_ble.hil import trace as hil_trace

            connection = _Connection()
            command = commands[0]
            if failure == "trace_start_denied" and command["type"].endswith("/start"):
                raise hil_api.HAAPIError("synthetic trace start denial")
            handler = (
                hil_trace.ws_start
                if command["type"].endswith("/start")
                else hil_trace.ws_stop
            )
            loop.run_until_complete(
                cast(Any, handler)(hass, connection, {"id": 40, **command})
            )
            if connection.errors:
                raise hil_api.HAAPIError("synthetic trace command rejected")
            result = connection.results[-1][1]
            if command["type"].endswith("/stop"):
                self.trace_stops += 1
                if failure == "change_trace_corrupt" and self.trace_stops == 1:
                    result["event_count"] += 1
            return [result]

        @contextmanager
        def websocket_session(self) -> Iterator[FakeHA]:
            yield self

        def experimental_output(
            self,
            entry_id: str,
            feature: str,
            target: bool,
            *,
            authorization_confirmed: bool,
            execution_confirmed: bool,
        ) -> dict[str, Any]:
            connection = _Connection()

            async def execute_backend() -> dict[str, Any]:
                await cast(Any, hil_write.ws_write_authorize)(
                    hass,
                    connection,
                    {
                        "id": 30,
                        "entry_id": entry_id,
                        "feature": feature,
                        "target": target,
                    },
                )
                if connection.errors:
                    raise hil_api.HAAPIError("synthetic authorization denied")
                token = connection.results[-1][1]["token"]
                if failure == "grant_denied":
                    hil_write.store(cast(Any, hass)).grants.pop(token)
                await cast(Any, hil_write.ws_write_execute)(
                    hass,
                    connection,
                    {"id": 31, "entry_id": entry_id, "token": token},
                )
                if connection.errors:
                    raise hil_api.HAAPIError("synthetic grant execution denied")
                result = connection.results[-1][1]
                await cast(Any, hil_write.ws_write_revoke)(
                    hass, connection, {"id": 32, "token": token}
                )
                return result

            assert authorization_confirmed is True
            assert execution_confirmed is True
            result = loop.run_until_complete(execute_backend())
            if result.get("confirmed") is True:
                self.state = "on" if target else "off"
            return result

    device = Device(
        device_id="synthetic-device",
        model="S500",
        hardware="1",
        firmware="1",
        state_entities={},
        entry_state="loaded",
        control_entities={},
        config_entry_id="entry-a",
    )
    service_answers = iter(answers)
    services = replace(
        hil_cli._suite_services(), prompt=lambda *a, **k: next(service_answers)
    )
    from scripts.hil.storage import write_run

    api = FakeHA()
    monkeypatch.setattr(hil_cli, "_suite_services", lambda: services)
    parent = write_run(tmp_path, "guided-parent", {}, {})
    plan_steps = [{"id": "dc_output_cycle"}]
    if failure in {"grant_denied", "restore_ambiguous"}:
        plan_steps.append({"id": "dc_output_cycle"})
    try:
        tier_status = hil_cli._execute_tier_suite(
            cast(Any, api),
            argparse.Namespace(
                route="auto", output_root=tmp_path, non_interactive=False
            ),
            device,
            {},
            parent,
            "0123456789abcdef",
            {"requested_tier": "gold", "steps": plan_steps},
            {
                "features": {
                    "dc_output": {
                        "physical_presence": "present",
                        "candidate_hil_eligible": True,
                        "production_authorized": False,
                    }
                }
            },
        )
    finally:
        loop.close()
    _assert_guided_executor_result(
        parent, tier_status, expected_outcome, expected_write_count, failure, fake_ble
    )
