"""Tier execution dispatch and failure recovery contracts."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, cast

import pytest
from scripts.hil import cli, discovery, storage


def _save_trace(path: Path, trace: dict[str, Any]) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "trace.json").write_text(json.dumps(trace))
    (path / "events.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in trace["events"])
    )
    (path / "frames.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in trace["frames"])
    )


@pytest.mark.parametrize("include_trace", [True, False])
def test_gold_executor_dispatches_existing_suites_and_reuses_recovery_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, include_trace: bool
) -> None:
    from argparse import Namespace

    from scripts.hil import outputs, recovery, settings
    from scripts.hil.api import ReadOnlyRefreshButton
    from scripts.hil.guided import build_tier_plan

    class FakeHA:
        origin = "https://example.test"

        def hil_capabilities(self, _entry_id: str) -> dict[str, Any]:
            return capabilities

        def request_read_only_refresh(self, _button: Any) -> None:
            return None

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            command = commands[0]
            kind = command["type"]
            if kind.endswith("/start"):
                return [
                    {
                        "schema_version": 2,
                        "capture_id": "bronze-capture",
                        "ttl_seconds": 5,
                    }
                ]
            if kind == "call_service":
                return [{"context": {"id": "safe-context"}}]
            trace = {
                "capture_id": "bronze-capture",
                "events": [
                    {
                        "seq": 2,
                        "event": "write_ok",
                        "transaction_id": "status-tx",
                        "session_generation": 7,
                    },
                    {
                        "seq": 3,
                        "event": "notification_decoded",
                        "decoded_packet_types": ["StatusData"],
                        "session_generation": 7,
                    },
                ],
                "frames": [
                    {
                        "seq": 1,
                        "direction": "tx",
                        "command_type": "status_request",
                        "frame_validation": "validated_tx",
                        "transaction_id": "status-tx",
                        "session_generation": 7,
                        "hex": "a56500b10101000000",
                    }
                ],
                "complete": True,
                "dropped_events": 0,
                "dropped_frames": 0,
                "observed_route": "local_adapter",
            }
            if kind.endswith("/fetch"):
                return [trace]
            return [trace]

    api = FakeHA()
    device = discovery.Device(
        device_id="fake-device",
        model="R600",
        hardware="0.3",
        firmware="1.0",
        state_entities={},
        entry_state="loaded",
        control_entities={
            "ac_output": "switch.ac",
            "dc_output": "switch.dc",
            "light": "switch.light",
            "eco_mode": "switch.eco",
            "work_mode": "select.mode",
            "eco_timeout": "select.timeout",
            "car_charger": "switch.car",
        },
        config_entry_id="fake-entry",
        refresh_button=ReadOnlyRefreshButton(
            entity_id="button.private_refresh",
            unique_id="private_refresh",
            platform="allpowers_ble",
            device_id="fake-device",
            config_entry_id="fake-entry",
        ),
    )
    capabilities = {
        "model": "R600",
        "hardware_revision": "0.3",
        "firmware_revision": "1.0",
        "capabilities": {
            "read_telemetry": True,
            "write_output_controls": True,
            "write_settings_controls": True,
            "write_settings_keepalive": True,
            "car_charger_enabled": False,
        },
        "features": {
            "telemetry": {
                "physical_presence": "present",
                "production_authorized": False,
                "candidate_hil_eligible": False,
                "runtime_ready": True,
            },
            **{
                key: {
                    "physical_presence": "present",
                    "production_authorized": True,
                }
                for key in (
                    "ac_output",
                    "dc_output",
                    "light_output",
                    "eco_mode",
                    "work_mode",
                    "eco_timeout",
                    "car_charger",
                )
            },
        },
    }
    controls = {
        key: {"available": True, "eligible": True, "state": "off"}
        for key in (
            "ac_output",
            "dc_output",
            "light",
            "eco_mode",
            "work_mode",
            "eco_timeout",
            "car_charger",
        )
    }
    monkeypatch.setattr(cli, "_scenario_controls", lambda *_args: controls)
    plan = build_tier_plan(
        "gold", capabilities, controls, observed_route="local_adapter"
    )
    calls: list[tuple[Any, Any]] = []

    def fake_output(
        _api: Any,
        args: Any,
        _device: Any,
        _environment: Any,
        out: Path,
        _run_id: str,
        _services: Any,
    ) -> int:
        calls.append((args.suite, args.scenario_id))
        (out / "checkpoint.json").write_text(
            json.dumps({"steps": [{"outcome": "pass"}]}), encoding="utf-8"
        )
        if include_trace:
            (out / "trace.json").write_text("{}", encoding="utf-8")
        return 0

    def fake_settings(
        _api: Any, args: Any, _device: Any, out: Path, _run_id: str, _services: Any
    ) -> int:
        calls.append((args.suite, args.scenario_id))
        (out / "checkpoint.json").write_text(
            json.dumps({"steps": [{"outcome": "pass"}]}), encoding="utf-8"
        )
        if include_trace:
            (out / "trace.json").write_text("{}", encoding="utf-8")
        return 0

    def fake_recovery(
        _api: Any,
        args: Any,
        _device: Any,
        out: Path,
        _run_id: str,
        _services: Any,
        _resume: Any,
    ) -> int:
        calls.append((args.suite, args.scenario_id))
        (out / "checkpoint.json").write_text(
            json.dumps(
                {
                    "steps": [
                        {"step_id": "baseline", "outcome": "pass"},
                        {
                            "step_id": "operator_action",
                            "outcome": "pass",
                            "action": "route interruption and restoration",
                            "operator_confirmed": True,
                            "disconnect_observed": True,
                            "observed_connected": False,
                            "restoration_confirmed": True,
                        },
                        {
                            "step_id": "recovered_session",
                            "outcome": "pass",
                            "session_generation_before": 1,
                            "session_generation_after": 2,
                            "disconnect_observed": True,
                            "connected": True,
                            "status_fresh": True,
                            "fresh_status_telemetry": True,
                            "route_verified": True,
                            "trace_complete": True,
                            "physical_outcome": "yes",
                            "route": "local_adapter",
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        if include_trace:
            (out / "trace.json").write_text(
                json.dumps(
                    {
                        "complete": True,
                        "observed_route": "local_adapter",
                    }
                ),
                encoding="utf-8",
            )
        assert args.guided_reconnect_required is True
        return 0

    monkeypatch.setattr(outputs, "_execute_output_suite", fake_output)
    monkeypatch.setattr(settings, "_execute_settings_suite", fake_settings)
    monkeypatch.setattr(recovery, "_execute_recovery_suite", fake_recovery)
    from dataclasses import replace

    base_services = cli._suite_services()
    monkeypatch.setattr(
        cli,
        "_suite_services",
        lambda: replace(
            base_services,
            read_only_sample=lambda *_args: {
                "telemetry_available": {"verified": True, "value": "on"},
                "battery": {
                    "verified": True,
                    "value": 50,
                    "source": "ha_rest_entity_state",
                    "sample_age_seconds": 2,
                },
            },
            validate_trace_result=lambda *_args, **_kwargs: None,
            save_private_trace=lambda path, trace: _save_trace(path, trace),
            prompt=lambda question, **_kwargs: "RUN" if "Type RUN" in question else "1",
        ),
    )
    args = Namespace(route="local_adapter", output_root=tmp_path, non_interactive=False)
    root = storage.write_run(tmp_path, "tier-parent", {}, {})

    assert cli._execute_tier_suite(
        cast(Any, api), args, device, {}, root, "parent-run", plan, capabilities
    ) == (0 if include_trace else 2)
    assert calls.count(("recovery", None)) == (1 if include_trace else 0)
    assert ("outputs", "output_ac_cycle") in calls
    assert (("settings", "settings_eco_mode") in calls) is include_trace
    child_runs = list(tmp_path.glob("tier_*/private/session.json"))
    assert child_runs
    for session_path in child_runs:
        child_session = json.loads(session_path.read_text())
        assert re.fullmatch(r"[a-f0-9]{16}", child_session["run_id"])
        assert session_path.parent.parent.name == f"tier_{child_session['run_id']}"
    execution = json.loads((root / "tier-execution.json").read_text())
    assert execution["review_state"] == "pending"
    scenario_steps = [
        step
        for step in execution["steps"]
        if step.get("scenario_id") in {"output_ac_cycle", "settings_eco_mode"}
    ]
    assert all((step["outcome"] == "pass") is include_trace for step in scenario_steps)
    assert all(
        step["machine_evidence"]
        for step in execution["steps"]
        if step["outcome"] == "pass"
    )
    for step in execution["steps"]:
        for artifact in step.get("machine_evidence", []):
            path = (root / artifact["path"]).resolve()
            assert path.is_file()
            assert hashlib.sha256(path.read_bytes()).hexdigest() == artifact["sha256"]


def test_tier_executor_stops_after_unrestored_candidate_mutation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from argparse import Namespace

    from scripts.hil.discovery import Device
    from scripts.hil.storage import write_run

    calls: list[str] = []

    def uncertain(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(args[5])
        return {
            "step_id": args[5],
            "outcome": "inconclusive",
            "state_safe_to_continue": False,
            "reason": "restoration was not authorized; manual inspection required",
        }

    monkeypatch.setattr(cli, "_execute_experimental_output_step", uncertain)
    root = write_run(tmp_path, "stop-after-uncertain", {}, {})
    device = Device(
        device_id="fake-device",
        model="R600",
        hardware=None,
        firmware=None,
        state_entities={},
        entry_state="loaded",
        config_entry_id="fake-entry",
        control_entities={},
    )
    capabilities = {
        "features": {
            name: {
                "physical_presence": "present",
                "candidate_hil_eligible": True,
                "production_authorized": False,
            }
            for name in ("dc_output", "ac_output")
        }
    }
    plan = {
        "requested_tier": "gold",
        "steps": [{"id": "dc_output_cycle"}, {"id": "ac_output_cycle"}],
    }

    assert (
        cli._execute_tier_suite(
            cast(Any, object()),
            Namespace(route="auto", output_root=tmp_path, non_interactive=False),
            device,
            {},
            root,
            "parent-run",
            plan,
            capabilities,
        )
        == 2
    )

    execution = json.loads((root / "tier-execution.json").read_text())
    assert calls == ["dc_output_cycle"]
    assert [step["outcome"] for step in execution["steps"]] == [
        "inconclusive",
        "blocked",
    ]
    assert "not attempted" in execution["steps"][1]["reason"]


def test_tier_executor_skips_absent_and_blocks_unknown_without_ble_write(
    tmp_path: Path,
) -> None:
    from argparse import Namespace

    from scripts.hil.discovery import Device
    from scripts.hil.storage import write_run

    class FakeHA:
        def __init__(self) -> None:
            self.commands: list[dict[str, Any]] = []

        def websocket(self, commands: list[dict[str, Any]]) -> Any:
            self.commands.extend(commands)
            raise AssertionError("ineligible controls must not start a GATT trace")

    api = FakeHA()
    device = Device(
        device_id="fake-device",
        model="R1500 LITE",
        hardware="0.1",
        firmware="1.0",
        state_entities={},
        entry_state="loaded",
        config_entry_id="fake-entry",
        control_entities={"light": "switch.light", "ac_output": "switch.ac"},
    )
    root = write_run(tmp_path, "profile-eligibility", {}, {})
    capabilities = {
        "features": {
            "light_output": {"physical_presence": "absent"},
            "ac_output": {"physical_presence": "unknown"},
        }
    }

    result = cli._execute_tier_suite(
        cast(Any, api),
        Namespace(route="auto", output_root=tmp_path, non_interactive=False),
        device,
        {},
        root,
        "parent-run",
        {
            "requested_tier": "silver",
            "steps": [{"id": "light_output_cycle"}, {"id": "ac_output_cycle"}],
        },
        capabilities,
    )

    execution = json.loads((root / "tier-execution.json").read_text())
    assert result == 2
    assert [step["outcome"] for step in execution["steps"]] == [
        "not_applicable",
        "blocked",
    ]
    assert "substantiates physical absence" in execution["steps"][0]["reason"]
    assert (
        "no valid production-authorized inventory preflight"
        in execution["steps"][1]["reason"]
    )
    assert api.commands == []


def test_tier_executor_reaches_production_runner_from_r600_inventory_preflight(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from argparse import Namespace

    from custom_components.allpowers_ble.device_client.model_support import (
        ModelFeature,
        identify_model,
        model_feature_capability,
    )
    from scripts.hil.discovery import Device
    from scripts.hil.guided import build_tier_plan
    from scripts.hil.storage import write_run

    support = identify_model("R600", hardware_version="0.3", raw_hardware_version=0x03)
    capabilities = {
        "model": support.model,
        "profile": support.profile,
        "hardware_revision": "0.3",
        "firmware_revision": "1.0",
        "verified": support.verified,
        "identity_conflicted": False,
        "features": {
            feature.value: {
                "physical_presence": model_feature_capability(
                    support, feature
                ).physical_presence.value,
                "production_authorized": model_feature_capability(
                    support, feature
                ).production_authorized,
                "candidate_hil_eligible": model_feature_capability(
                    support, feature
                ).hil_candidate_eligible,
                "runtime_ready": True,
            }
            for feature in ModelFeature
        },
    }
    controls = {"ac_output": {"available": True, "eligible": True, "state": "off"}}
    inventory = cli._collect_physical_inventory_preflight(
        capabilities, controls, prompt=lambda _message, **_kwargs: "PRESENT"
    )
    plan = build_tier_plan(
        "silver",
        capabilities,
        controls,
        observed_route="local_adapter",
        inventory_preflight=inventory,
    )
    plan["steps"] = [step for step in plan["steps"] if step["id"] == "ac_output_cycle"]
    root = write_run(tmp_path, "inventory-preflight", {}, {})
    device = Device(
        device_id="fake-device",
        model="R600",
        hardware="0.3",
        firmware="1.0",
        state_entities={},
        entry_state="loaded",
        config_entry_id="fake-entry",
        control_entities={"ac_output": "switch.ac_output"},
    )
    runner_calls: list[str] = []

    def production_runner(
        _api: Any,
        _args: Any,
        _device: Any,
        _environment: Any,
        output_dir: Path,
        run_id: str,
        _services: Any,
    ) -> int:
        runner_calls.append(run_id)
        trace = output_dir / "action" / "trace.json"
        trace.parent.mkdir(parents=True)
        trace.write_text(
            json.dumps(
                {
                    "complete": True,
                    "dropped_events": 0,
                    "dropped_frames": 0,
                    "observed_route": "local_adapter",
                }
            )
        )
        (output_dir / "checkpoint.json").write_text(
            json.dumps(
                {
                    "steps": [
                        {
                            "step_id": "ac_output_cycle",
                            "outcome": "pass",
                            "trace": "action",
                            "physical_outcome": "yes",
                        }
                    ]
                }
            )
        )
        return 0

    monkeypatch.setattr("scripts.hil.outputs._execute_output_suite", production_runner)
    result = cli._execute_tier_suite(
        cast(Any, object()),
        Namespace(route="auto", output_root=tmp_path, non_interactive=False),
        device,
        {},
        root,
        "parent-run",
        plan,
        capabilities,
    )
    execution = json.loads((root / "tier-execution.json").read_text())
    assert result == 0
    assert len(runner_calls) == 1
    assert execution["steps"][0]["outcome"] == "pass"


def test_tier_blocks_later_output_after_progress_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from argparse import Namespace

    from scripts.hil.discovery import Device
    from scripts.hil.storage import write_run

    device = Device(
        device_id="fake-device",
        model="R600",
        hardware="0.3",
        firmware="1.0",
        state_entities={},
        entry_state="loaded",
        config_entry_id="fake-entry",
        control_entities={
            "ac_output": "switch.ac_output",
            "dc_output": "switch.dc_output",
        },
    )
    features = {
        name: {"physical_presence": "present", "production_authorized": True}
        for name in ("ac_output", "dc_output")
    }
    controls = {
        key: {"available": True, "eligible": True, "state": "off"}
        for key in ("ac_output", "dc_output")
    }
    monkeypatch.setattr(cli, "_scenario_controls", lambda *_args: controls)
    runner_calls: list[str] = []

    def failed_output(
        _api: Any,
        _args: Any,
        _device: Any,
        _environment: Any,
        output_dir: Path,
        _run_id: str,
        _services: Any,
    ) -> int:
        runner_calls.append(_args.scenario_id)
        (output_dir / "checkpoint.json").write_text(
            json.dumps(
                {
                    "steps": [
                        {
                            "step_id": "ac_on",
                            "outcome": "inconclusive",
                            "reason": "local output evidence could not be saved",
                        }
                    ]
                }
            )
        )
        return 2

    monkeypatch.setattr("scripts.hil.outputs._execute_output_suite", failed_output)
    root = write_run(tmp_path, "tier-output-progress-failure", {}, {})

    result = cli._execute_tier_suite(
        cast(Any, object()),
        Namespace(route="auto", output_root=tmp_path, non_interactive=False),
        device,
        {},
        root,
        "parent-run",
        {
            "requested_tier": "gold",
            "steps": [{"id": "ac_output_cycle"}, {"id": "dc_output_cycle"}],
        },
        {"features": features},
    )

    execution = json.loads((root / "tier-execution.json").read_text())
    assert result == 2
    assert runner_calls == ["output_ac_cycle"]
    assert [step["outcome"] for step in execution["steps"]] == [
        "inconclusive",
        "blocked",
    ]
    assert "not attempted" in execution["steps"][1]["reason"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("all", True),
        ("action_disconnect", False),
        ("action_disconnect", None),
        ("recovered_disconnect", False),
        ("recovered_disconnect", None),
        ("observed_connected", True),
        ("observed_connected", None),
        ("restoration_confirmed", False),
        ("restoration_confirmed", None),
    ],
)
def test_parent_basic_reconnect_requires_complete_interruption_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    field: str,
    value: bool | None,
) -> None:
    from argparse import Namespace

    from scripts.hil import recovery
    from scripts.hil.discovery import Device
    from scripts.hil.storage import write_run

    class FakeHA:
        origin = "https://example.test"

    def recovery_observation(
        _api: Any,
        args: Any,
        _device: Any,
        output_dir: Path,
        _run_id: str,
        _services: Any,
        _resume: Any,
    ) -> int:
        assert args.guided_reconnect_required is True
        action = {
            "step_id": "operator_action",
            "outcome": "pass",
            "action": "route interruption and restoration",
            "operator_confirmed": True,
            "disconnect_observed": True,
            "observed_connected": False,
            "restoration_confirmed": True,
        }
        recovered = {
            "step_id": "recovered_session",
            "outcome": "pass",
            "session_generation_before": 7,
            "session_generation_after": 8,
            "disconnect_observed": True,
            "connected": True,
            "status_fresh": True,
            "fresh_status_telemetry": True,
            "route_verified": True,
            "trace_complete": True,
            "physical_outcome": "yes",
            "route": "local_adapter",
        }
        if field == "action_disconnect":
            if value is None:
                action.pop("disconnect_observed")
            else:
                action["disconnect_observed"] = value
        elif field == "recovered_disconnect":
            if value is None:
                recovered.pop("disconnect_observed")
            else:
                recovered["disconnect_observed"] = value
        elif field in {"observed_connected", "restoration_confirmed"}:
            if value is None:
                action.pop(field)
            else:
                action[field] = value
        (output_dir / "checkpoint.json").write_text(
            json.dumps(
                {
                    "steps": [
                        {"step_id": "baseline", "outcome": "pass"},
                        action,
                        recovered,
                    ]
                }
            ),
            encoding="utf-8",
        )
        (output_dir / "trace.json").write_text(
            json.dumps({"complete": True, "observed_route": "local_adapter"}),
            encoding="utf-8",
        )
        return 0

    monkeypatch.setattr(recovery, "_execute_recovery_suite", recovery_observation)
    device = Device(
        device_id="fake-device",
        model="R600",
        hardware="0.3",
        firmware="1.0",
        state_entities={},
        entry_state="loaded",
        config_entry_id="fake-entry",
        control_entities={},
    )
    parent = write_run(tmp_path, "guided-reconnect-parent", {}, {})
    result = cli._execute_tier_suite(
        cast(Any, FakeHA()),
        Namespace(route="local_adapter", output_root=tmp_path, non_interactive=False),
        device,
        {},
        parent,
        "0123456789abcdef",
        {"requested_tier": "silver", "steps": [{"id": "basic_reconnect"}]},
        {"features": {}},
    )

    execution = json.loads((parent / "tier-execution.json").read_text())
    step = execution["steps"][0]
    if field == "all":
        assert result == 0
        assert step["outcome"] == "pass"
    else:
        assert result == 2
        assert step["outcome"] == "inconclusive"
        assert "mandatory reconnect requires" in step["reason"]
        assert "observed disconnect" in step["reason"]


def test_noninteractive_tier_read_only_failure_records_inconclusive_without_writes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from argparse import Namespace
    from types import SimpleNamespace

    from scripts.hil import outputs
    from scripts.hil.discovery import Device
    from scripts.hil.storage import write_run

    def fake_output(
        _api: Any,
        _args: Any,
        _device: Any,
        _environment: Any,
        out: Path,
        _run_id: str,
        _services: Any,
    ) -> int:
        (out / "checkpoint.json").write_text(
            json.dumps(
                {
                    "steps": [
                        {
                            "outcome": "inconclusive",
                            "reason": "no interactive authorization was given",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        (out / "trace.json").write_text("{}", encoding="utf-8")
        return 2

    monkeypatch.setattr(outputs, "_execute_output_suite", fake_output)
    base_services = cli._suite_services()
    monkeypatch.setattr(cli, "_suite_services", lambda: base_services)
    root = write_run(tmp_path, "noninteractive-tier", {}, {})
    device = Device(
        device_id="fake-device",
        model="R600",
        hardware=None,
        firmware=None,
        state_entities={},
        entry_state="loaded",
        config_entry_id="fake-entry",
        control_entities={},
    )
    plan = {
        "requested_tier": "silver",
        "steps": [{"id": "read_only_probe"}, {"id": "dc_output_cycle"}],
    }
    capabilities = {
        "features": {
            "dc_output": {
                "physical_presence": "present",
                "production_authorized": True,
            }
        }
    }

    result = cli._execute_tier_suite(
        cast(Any, SimpleNamespace(origin="https://example.test")),
        Namespace(route="local_adapter", output_root=tmp_path, non_interactive=True),
        device,
        {},
        root,
        "parent-run",
        plan,
        capabilities,
    )

    assert result == 2
    execution = json.loads((root / "tier-execution.json").read_text())
    assert execution["steps"][0]["outcome"] == "inconclusive"
    assert execution["steps"][1]["outcome"] == "inconclusive"
    assert "no interactive authorization" in execution["steps"][1]["reason"]
    assert not list(tmp_path.rglob("frames.jsonl"))
