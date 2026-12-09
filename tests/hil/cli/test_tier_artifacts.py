"""Tier artifact construction and validation contracts."""

from __future__ import annotations
import hashlib
import json
from pathlib import Path
from typing import Any
import pytest
from scripts.hil import cli


@pytest.mark.parametrize(
    ("feature", "final_restore"),
    [
        ("ac_output", "yes"),
        ("dc_output", "yes"),
        ("light_output", "yes"),
        ("light_output", "no"),
    ],
)
def test_standard_tier_step_artifact_binds_output_actions(
    tmp_path: Path, feature: str, final_restore: str
) -> None:
    parent = tmp_path / "parent" / "private"
    child = tmp_path / "tier_0123456789abcdef" / "private"
    parent.mkdir(parents=True)
    rows: list[dict[str, Any]] = []
    for step_id, target, pre, post in (
        ("ac_on", "on", "off", "on"),
        ("ac_off", "off", "on", "off"),
        ("ac_on_second", "on", "off", "on"),
        ("ac_final_off", "off", "on", "off"),
    ):
        trace_name = f"traces/{step_id}"
        trace_dir = child / trace_name
        trace_dir.mkdir(parents=True)
        transaction_id = f"{step_id}-transaction"
        (trace_dir / "trace.json").write_text(
            json.dumps(
                {
                    "complete": True,
                    "dropped_events": 0,
                    "dropped_frames": 0,
                    "observed_route": "local_adapter",
                }
            )
        )
        events = [
            {
                "seq": seq,
                "event": event,
                "transaction_id": transaction_id,
                "transaction_kind": "output",
                "session_generation": 7,
                "observed_route": "local_adapter",
                **(
                    {"reason": "matching_validated_telemetry"}
                    if event == "transaction_confirmed"
                    else {}
                ),
            }
            for seq, event in (
                (1, "write_attempt"),
                (2, "transaction_submitted"),
                (3, "transaction_confirmed"),
            )
        ]
        frames = [
            {
                "seq": 1,
                "event": "write_attempt",
                "direction": "tx",
                "command_type": "output_control",
                "frame_validation": "validated_tx",
                "session_generation": 7,
                "transaction_id": transaction_id,
            }
        ]
        for filename, trace_rows in (
            ("events.jsonl", events),
            ("frames.jsonl", frames),
        ):
            (trace_dir / filename).write_text(
                "".join(json.dumps(item) + "\n" for item in trace_rows)
            )
        rows.append(
            {
                "target": "light" if feature == "light_output" else feature,
                "outcome": "pass",
                "trace": trace_name,
                "session_generation": 7,
                "route": "local_adapter",
                "transaction": {
                    "transaction_id": transaction_id,
                    "write_seq": 1,
                    "submitted_seq": 2,
                    "confirmed_seq": 3,
                    "session_generation": 7,
                    "kind": "output",
                    "command_type": "output_control",
                },
                "pre_state": pre,
                "expected": target,
                "post_state": post,
                "physical_outcome": (
                    final_restore if step_id == "ac_final_off" else "yes"
                ),
            }
        )
    result = cli._reviewable_tier_step_artifact(
        parent_private=parent,
        child_private=child,
        step_id=f"{feature}_cycle",
        feature=feature,
        checkpoint_rows=rows,
    )
    assert result is not None
    assert result["outcome"] == ("pass" if final_restore == "yes" else "inconclusive")
    assert result["initial_state"] == "off"
    assert result["target_state"] == "on"
    assert result["restored_state"] == "off"
    assert [action["outcome"] for action in result["actions"]] == ["confirmed"] * 4
    assert [
        (cycle["initial_state"], cycle["target_state"])
        for cycle in result["output_cycles"]
    ] == [("off", "on"), ("on", "off")]
    assert result["final_restore_action_index"] == 3
    assert all(
        action["trace_evidence"][0]["path"].startswith("../../tier_")
        for action in result["actions"]
    )
    if feature == "light_output":
        from scripts.hil.onboard import _valid_tier_step_acquisition

        artifact_path = parent / "tier-light_output_cycle.json"
        artifact_path.write_text(json.dumps(result), encoding="utf-8")
        references = [
            {
                "path": artifact_path.name,
                "sha256": hashlib.sha256(artifact_path.read_bytes()).hexdigest(),
            }
        ]
        assert _valid_tier_step_acquisition(
            parent, "light_output_cycle", references
        ) is (final_restore == "yes")
        if final_restore == "yes":
            from scripts.hil.onboard import assess_run_gate

            plan_device = {
                "model": "R600",
                "hardware_revision": "0.3",
                "firmware_revision": "0.2",
                "build_provenance": {"build_match": "verified"},
            }
            plan_steps = [
                {
                    "id": "read_only_probe",
                    "feature": "telemetry",
                    "action": "read_only",
                    "eligibility": "eligible",
                    "required_evidence": ["fresh telemetry", "physical plausibility"],
                },
                {
                    "id": "physical_plausibility_observation",
                    "feature": "telemetry",
                    "action": "manual",
                    "eligibility": "eligible",
                    "required_evidence": [
                        "separate operator observation",
                        "fresh telemetry context",
                    ],
                },
                *[
                    {
                        "id": f"{name}_cycle",
                        "feature": name,
                        "action": "write",
                        "eligibility": (
                            "pending_authorization"
                            if name == "light_output"
                            else "blocked"
                        ),
                        "required_evidence": [],
                    }
                    for name in ("ac_output", "dc_output", "light_output")
                ],
                {
                    "id": "basic_reconnect",
                    "feature": "telemetry",
                    "action": "manual",
                    "eligibility": "blocked",
                    "required_evidence": [],
                },
                {
                    "id": "minimum_output_requirement",
                    "feature": "output",
                    "action": "requirement",
                    "eligibility": "blocked",
                    "required_evidence": [],
                },
            ]
            scope = {
                "model": {"value": "R600", "verified": True},
                "hardware_version": {"value": "0.3", "verified": True},
                "firmware_version": {"value": "0.2", "verified": True},
            }
            (parent / "session.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "run_id": "light-gate-run",
                        "device": scope,
                        "route": {"requested": "auto"},
                        "integration_build": {"build_match": "verified"},
                        "test_plan": {
                            "requested_tier": "silver",
                            "device": plan_device,
                            "steps": plan_steps,
                        },
                    }
                ),
                encoding="utf-8",
            )
            (parent / "environment.json").write_text(
                json.dumps({"integration": {"build_match": "verified"}}),
                encoding="utf-8",
            )
            (parent / "tier-execution.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "run_id": "light-gate-run",
                        "requested_tier": "silver",
                        "execution_tier": "silver",
                        "device": {
                            "model": "R600",
                            "hardware_revision": "0.3",
                            "firmware_revision": "0.2",
                        },
                        "requested_route": "auto",
                        "verified_routes": ["local_adapter"],
                        "steps": [
                            {
                                "step_id": "light_output_cycle",
                                "outcome": "pass",
                                "observed_routes": ["local_adapter"],
                                "state_safe_to_continue": True,
                                "machine_evidence": references,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            blockers = assess_run_gate(parent, run_result=0, requested_tier="silver")
            assert not any(item["step_id"] == "light_output_cycle" for item in blockers)


@pytest.mark.parametrize("feature", ["ac_output", "light_output"])
def test_standard_tier_step_artifact_rejects_missing_restoration_trace(
    tmp_path: Path, feature: str
) -> None:
    parent = tmp_path / "parent" / "private"
    child = tmp_path / "tier_0123456789abcdef" / "private"
    parent.mkdir(parents=True)
    rows: list[dict[str, Any]] = []
    for step_id, expected, pre, post in (
        ("ac_on", "on", "off", "on"),
        ("ac_off", "off", "on", "off"),
        ("ac_on_second", "on", "off", "on"),
        ("ac_final_off", "off", "on", "off"),
    ):
        trace_name = f"traces/{step_id}"
        trace_dir = child / trace_name
        trace_dir.mkdir(parents=True)
        transaction_id = f"{step_id}-transaction"
        (trace_dir / "trace.json").write_text(
            json.dumps(
                {
                    "complete": True,
                    "dropped_events": 0,
                    "dropped_frames": 0,
                    "observed_route": "local_adapter",
                }
            ),
            encoding="utf-8",
        )
        events = [
            {
                "seq": seq,
                "event": event,
                "transaction_id": transaction_id,
                "transaction_kind": "output",
                "session_generation": 7,
                "observed_route": "local_adapter",
                **(
                    {"reason": "matching_validated_telemetry"}
                    if event == "transaction_confirmed"
                    else {}
                ),
            }
            for seq, event in (
                (1, "write_attempt"),
                (2, "transaction_submitted"),
                (3, "transaction_confirmed"),
            )
        ]
        frames = [
            {
                "seq": 1,
                "event": "write_attempt",
                "direction": "tx",
                "command_type": "output_control",
                "frame_validation": "validated_tx",
                "session_generation": 7,
                "transaction_id": transaction_id,
            }
        ]
        (trace_dir / "events.jsonl").write_text(
            "".join(json.dumps(item) + "\n" for item in events), encoding="utf-8"
        )
        (trace_dir / "frames.jsonl").write_text(
            "".join(json.dumps(item) + "\n" for item in frames), encoding="utf-8"
        )
        rows.append(
            {
                "target": "light" if feature == "light_output" else feature,
                "outcome": "pass",
                "trace": trace_name,
                "session_generation": 7,
                "route": "local_adapter",
                "transaction": {
                    "transaction_id": transaction_id,
                    "write_seq": 1,
                    "submitted_seq": 2,
                    "confirmed_seq": 3,
                    "session_generation": 7,
                    "kind": "output",
                    "command_type": "output_control",
                },
                "pre_state": pre,
                "expected": expected,
                "post_state": post,
                "physical_outcome": "yes",
            }
        )
    (child / rows[-1]["trace"] / "events.jsonl").unlink()
    result = cli._reviewable_tier_step_artifact(
        parent_private=parent,
        child_private=child,
        step_id=f"{feature}_cycle",
        feature=feature,
        checkpoint_rows=rows,
    )
    assert result is None
    assert all(
        (child / row["trace"] / filename).is_file()
        for row in rows[:-1]
        for filename in ("trace.json", "events.jsonl", "frames.jsonl")
    )
    assert not (child / rows[-1]["trace"] / "events.jsonl").exists()

    from scripts.hil.onboard import _valid_tier_step_acquisition

    assert not _valid_tier_step_acquisition(parent, f"{feature}_cycle", [])
