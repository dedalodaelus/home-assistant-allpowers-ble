"""ECO scenario trace and protocol validation contracts."""

from __future__ import annotations

import json
import builtins
from pathlib import Path
from typing import Any, cast

import pytest
from scripts.hil import api, cli
from scripts.hil.evidence import verify_public_archive


def _archive_contents(path: Path) -> tuple[dict[str, Any], dict[str, bytes], str]:
    result = verify_public_archive(path, include_contents=True)
    assert isinstance(result, tuple)
    return result


def _traced_settings_ha(
    initial_state: str, requested_route: str, include_control_frame: bool
) -> Any:
    from datetime import UTC, datetime

    from custom_components.allpowers_ble.protocol import SettingsData, WorkMode
    from custom_components.allpowers_ble.protocol import encode_settings_control

    class TracedSettingsHA:
        origin = "https://ha.example.test"

        def __init__(self) -> None:
            self.state = initial_state
            self.capture = 0
            self.actions: list[tuple[str, str]] = []
            self.requested_route = requested_route
            self.run_id = "0123456789abcdef"
            self.scenario_id = "settings_eco_mode"

        def hil_capabilities(self, entry_id: str) -> dict[str, Any]:
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 9,
                "capabilities": {"write_settings_controls": True},
            }

        def entity_state(self, entity_id: str) -> dict[str, str]:
            assert entity_id == "switch.private_eco_mode"
            return {"state": self.state}

        def control_state(self, key: str, entity_id: str) -> dict[str, Any]:
            return api.HAClient.control_state(cast(Any, self), key, entity_id)

        def call_control(self, key: str, entity_id: str, value: str) -> None:
            self.actions.append((key, value))
            self.state = value

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            command = commands[0]
            if command["type"].endswith("/start"):
                self.capture += 1
                self.run_id = command["run_id"]
                self.scenario_id = command["scenario_id"]
                return [{"schema_version": 2, "capture_id": f"eco-{self.capture}"}]
            return [self.trace(command["capture_id"])]

        def trace(self, capture_id: str) -> dict[str, Any]:
            utc = datetime.now(UTC).isoformat()
            transaction_id = f"tx-eco-{self.capture}"
            common = {
                "schema_version": 2,
                "utc": utc,
                "run_id": self.run_id,
                "scenario_id": self.scenario_id,
                "session_generation": 9,
                "layer": "gatt_api",
                "observed_route": "local_adapter",
            }
            route_event = {
                **common,
                "seq": 1,
                "elapsed_ms": 0,
                "event": "route_observed",
                "backend_kind": "bluez",
                "evidence": "bluez_device_path",
            }
            frame = encode_settings_control(
                SettingsData(
                    eco_enabled=self.state == "on",
                    work_mode=WorkMode.MUTE,
                    car_charger_enabled=False,
                    eco_timeout_hours=2,
                    hardware_version="0.3",
                    firmware_version="1.1",
                    raw_flags=0xA1 if self.state == "on" else 0xA0,
                    raw_hardware_version=3,
                    raw_firmware_version=0x11,
                )
            )
            write_event = {
                **common,
                "seq": 2,
                "elapsed_ms": 1,
                "event": "write_attempt",
                "transaction_id": transaction_id,
                "direction": "tx",
            }
            events = [
                route_event,
                write_event,
                {
                    **common,
                    "seq": 3,
                    "elapsed_ms": 2,
                    "event": "transaction_submitted",
                    "transaction_id": transaction_id,
                    "transaction_kind": "settings",
                },
                {
                    **common,
                    "seq": 4,
                    "elapsed_ms": 3,
                    "event": "transaction_confirmed",
                    "transaction_id": transaction_id,
                    "reason": "matching_validated_telemetry",
                },
            ]
            frames = (
                [
                    {
                        **write_event,
                        "hex": frame.hex(),
                        "command_type": "settings_control",
                        "frame_validation": "validated_tx",
                    }
                ]
                if include_control_frame
                else []
            )
            return {
                "schema_version": 2,
                "capture_scope": "runtime_entry",
                "capture_id": capture_id,
                "run_id": self.run_id,
                "scenario_id": self.scenario_id,
                "requested_route": self.requested_route,
                "observed_route": "local_adapter",
                "capture_layer": "gatt_api_not_rf",
                "private_raw_bytes": True,
                "qualification_allowed": False,
                "closed": True,
                "termination_reason": "requested_stop",
                "expired": False,
                "complete": True,
                "dropped_events": 0,
                "dropped_frames": 0,
                "events": events,
                "frames": frames,
                "event_count": len(events),
                "frame_count": len(frames),
                "has_gatt_frames": bool(frames),
                "route_observations": [
                    {
                        "session_generation": 9,
                        "seq": 1,
                        "utc": utc,
                        "elapsed_ms": 0,
                        "observed_route": "local_adapter",
                        "backend_kind": "bluez",
                        "evidence": "bluez_device_path",
                        "adapter_id": "hci0",
                    }
                ],
            }

    return TracedSettingsHA()


@pytest.mark.parametrize("include_control_frame", [True, False])
@pytest.mark.parametrize("requested_route", ["auto", "active_proxy"])
@pytest.mark.parametrize("initial_state", ["off", "on"])
def test_eco_scenario_requires_real_validated_trace_and_matching_control_frame(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    include_control_frame: bool,
    requested_route: str,
    initial_state: str,
) -> None:
    from types import SimpleNamespace
    from scripts.hil.discovery import Device
    from scripts.hil.environment import build_environment, build_session
    from scripts.hil.evidence import export_archive
    from scripts.hil.storage import write_run

    api_fake = _traced_settings_ha(
        initial_state, requested_route, include_control_frame
    )
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={"eco_mode": "switch.private_eco_mode"},
        config_entry_id="entry-safe",
    )
    environment = build_environment({"version": "2026.11.3"}, None)
    session = build_session(
        run_id="0123456789abcdef",
        requested_route=requested_route,
        device=device,
        environment=environment,
        sample={},
    )
    output_dir = write_run(
        tmp_path,
        f"real-trace-{include_control_frame}-{requested_route}-{initial_state}",
        environment,
        session,
    )
    answers = iter(("1", "1", "1", "1"))
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(answers))

    result = cli._execute_settings_suite(
        cast(Any, api_fake),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False,
                route=requested_route,
                scenario_id="settings_eco_mode",
            ),
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    first_target = "on" if initial_state == "off" else "off"
    restored_actions = [
        ("eco_mode", first_target),
        ("eco_mode", initial_state),
    ]
    if include_control_frame and requested_route == "auto":
        assert result == 0
        assert api_fake.actions == restored_actions
        assert [step["outcome"] for step in checkpoint["steps"][-2:]] == [
            "pass",
            "pass",
        ]
        assert checkpoint["steps"][0]["outcome"] == "pass"
        if initial_state == "on":
            archive = export_archive(output_dir.parent, confirmed=True)
            manifest, public, _digest = _archive_contents(archive)
            scenario = json.loads(public["scenarios.json"])
            change = next(
                step for step in scenario["steps"] if step["step_id"] == "eco_mode_on"
            )
            restoration = next(
                step
                for step in scenario["steps"]
                if step["step_id"] == "restore_original"
            )
            assert manifest["qualification_status"] == "inconclusive"
            assert change["expected"] == "off"
            assert change["actual"] == "off"
            assert change["outcome"] == "pass"
            assert restoration["actual"] == "on"
            assert restoration["outcome"] == "pass"
            assert "expected `off`; observed `off`" in public["report.md"].decode()

            # Exercise the real child settings runner through the Gold tier
            # aggregator; its successful read-only preflight must not block Gold.
            api_fake.state = initial_state
            api_fake.actions.clear()
            tier_root = tmp_path / "gold-tier"
            parent_dir = write_run(
                tier_root,
                "gold-parent",
                environment,
                {"run_id": "abcdef0123456789"},
            )
            gold_answers = iter(("1", "1", "1", "1"))
            monkeypatch.setattr(builtins, "input", lambda _prompt: next(gold_answers))
            tier_result = cli._execute_tier_suite(
                cast(Any, api_fake),
                cast(
                    Any,
                    SimpleNamespace(
                        route="auto", output_root=tier_root, non_interactive=False
                    ),
                ),
                device,
                environment,
                parent_dir,
                "abcdef0123456789",
                {"requested_tier": "gold", "steps": [{"id": "eco_mode_reversal"}]},
                {
                    "features": {
                        "eco_mode": {
                            "physical_presence": "present",
                            "production_authorized": True,
                            "runtime_ready": True,
                        }
                    }
                },
            )
            tier_execution = json.loads(
                (parent_dir / "tier-execution.json").read_text()
            )
            assert tier_result == 0
            assert tier_execution["steps"][0]["outcome"] == "pass"
    else:
        assert result == 2
        assert api_fake.actions == restored_actions
        change = next(
            step for step in checkpoint["steps"] if step["step_id"] == "eco_mode_on"
        )
        restoration = next(
            step
            for step in checkpoint["steps"]
            if step["step_id"] == "restore_after_ambiguous_write"
        )
        assert change["outcome"] == "inconclusive"
        assert change["cleanup_status"] == "restoration_inconclusive"
        assert restoration["outcome"] == "inconclusive"
        if initial_state == "on":
            archive = export_archive(output_dir.parent, confirmed=True)
            _manifest, public, _digest = _archive_contents(archive)
            scenario = json.loads(public["scenarios.json"])
            public_change = next(
                step for step in scenario["steps"] if step["step_id"] == "eco_mode_on"
            )
            assert public_change["expected"] == "off"
            assert public_change["outcome"] == "inconclusive"
            assert "expected `off`" in public["report.md"].decode()


def test_public_eco_reversal_expected_value_requires_validated_reverse_edge() -> None:
    from scripts.hil.evidence import _public_observation

    legitimate = _public_observation(
        "settings_eco_mode",
        {
            "step_id": "eco_mode_on",
            "outcome": "pass",
            "expected": "off",
            "pre_state": "on",
            "post_state": "off",
        },
    )
    arbitrary = _public_observation(
        "settings_eco_mode",
        {
            "step_id": "eco_mode_on",
            "outcome": "pass",
            "expected": "off",
            "pre_state": "off",
            "post_state": "off",
        },
    )
    inconclusive_reverse = _public_observation(
        "settings_eco_mode",
        {
            "step_id": "eco_mode_on",
            "outcome": "inconclusive",
            "expected": "off",
            "pre_state": "on",
            "post_state": None,
        },
    )
    assert legitimate["expected"] == "off"
    assert inconclusive_reverse["expected"] == "off"
    assert arbitrary["expected"] == "on"


@pytest.mark.parametrize(
    ("failed_check", "failed_value"),
    [
        ("pending_transaction", True),
        ("settings_fresh", False),
        ("write_settings_controls", False),
        ("feature_denied", True),
        ("feature_absent", True),
        ("feature_not_ready", True),
        ("feature_denied_after_trace", True),
        ("feature_absent_after_trace", True),
        ("feature_not_ready_after_trace", True),
    ],
)
def test_settings_scenario_blocks_before_write_without_fresh_safe_preflight(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failed_check: str,
    failed_value: bool,
) -> None:
    from dataclasses import replace
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    base_services = cli._suite_services
    monkeypatch.setattr(
        cli,
        "_suite_services",
        lambda: replace(base_services(), prompt=lambda _message, **_kwargs: "1"),
    )

    class BlockedSettingsHA:
        origin = "https://ha.example.test"

        def __init__(self) -> None:
            self.actions: list[tuple[str, str]] = []
            self.capability_calls = 0

        def hil_capabilities(self, entry_id: str) -> dict[str, Any]:
            self.capability_calls += 1
            result: dict[str, Any] = {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 9,
                "capabilities": {"write_settings_controls": True},
            }
            if failed_check == "write_settings_controls":
                result["capabilities"][failed_check] = failed_value
            elif failed_check.startswith("feature_"):
                result["schema_version"] = 2
                after_trace = failed_check.endswith("_after_trace")
                denied = self.capability_calls >= 2 if after_trace else True
                result["features"] = {
                    "work_mode": {
                        "production_authorized": (
                            not denied or "denied" not in failed_check
                        ),
                        "physical_presence": (
                            "absent"
                            if "absent" in failed_check and denied
                            else "present"
                        ),
                        "candidate_hil_eligible": False,
                        "runtime_ready": (not ("not_ready" in failed_check and denied)),
                    }
                }
            else:
                result[failed_check] = failed_value
            return result

        def control_state(self, key: str, entity_id: str) -> dict[str, Any]:
            return {"available": True, "state": "mute", "options": ["mute", "standard"]}

        def call_control(self, key: str, entity_id: str, value: str) -> None:
            self.actions.append((key, value))

    output_dir = tmp_path / failed_check
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={"work_mode": "select.private_mode"},
        config_entry_id="entry-safe",
    )
    api_fake = BlockedSettingsHA()
    result = cli._execute_settings_suite(
        cast(Any, api_fake),
        cast(
            Any,
            SimpleNamespace(
                non_interactive=False,
                route="auto",
                scenario_id="settings_work_mode",
            ),
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    assert result == 2
    assert api_fake.actions == []
    preflight = next(
        step for step in checkpoint["steps"] if step["step_id"] == "settings_preflight"
    )
    if failed_check.endswith("_after_trace"):
        action = next(
            step
            for step in checkpoint["steps"]
            if step["step_id"] == "work_mode_standard"
        )
        assert action["outcome"] == "inconclusive"
        assert action.get("service_attempted") is not True
    else:
        assert preflight["outcome"] in {"inconclusive", "not_applicable"}
        assert preflight["reason"]
