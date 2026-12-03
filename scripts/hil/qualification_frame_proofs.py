from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from scripts.hil import qualification_context


def _valid_public_frame_capture(
    row: Any,
    evidence: Any,
    *,
    scope: dict[str, Any],
    feature: str,
    requested_state: Any,
    action_stage: str | None = None,
    final_restoration: bool = False,
) -> bool:
    """Validate a payload-free capture against its imported source artifact graph."""
    if not isinstance(row, dict):
        return False
    try:
        bundle_paths = [
            value
            for value in evidence
            if isinstance(value, str) and Path(value).name == "tier-artifacts.json"
        ]
        execution_paths = [
            value
            for value in evidence
            if isinstance(value, str) and Path(value).name == "tier-execution.json"
        ]
        if len(bundle_paths) != 1 or len(execution_paths) != 1:
            return False
        bundle = json.loads(
            (qualification_context.ROOT / bundle_paths[0]).read_text(encoding="utf-8")
        )
        execution = json.loads(
            (qualification_context.ROOT / execution_paths[0]).read_text(
                encoding="utf-8"
            )
        )
        trace_sha = row.get("source_trace_sha256")
        frame_sha = row.get("source_frame_sha256")
        transaction_sha = row.get("source_transaction_sha256")
        frame_seq = row.get("source_frame_seq")
        step_id = row.get("source_step_id")
        action_index = row.get("source_action_index")
        if (
            not isinstance(trace_sha, str)
            or re.fullmatch(r"[a-f0-9]{64}", trace_sha) is None
            or not isinstance(frame_sha, str)
            or re.fullmatch(r"[a-f0-9]{64}", frame_sha) is None
            or not isinstance(transaction_sha, str)
            or re.fullmatch(r"[a-f0-9]{64}", transaction_sha) is None
            or type(frame_seq) is not int
            or type(action_index) is not int
            or action_index < 0
            or not isinstance(step_id, str)
        ):
            return False
        artifacts = bundle.get("artifacts", [])
        trace_artifact = next(
            (
                item
                for item in artifacts
                if isinstance(item, dict)
                and item.get("source_sha256") == trace_sha
                and isinstance(item.get("content"), dict)
                and item["content"].get("kind") == "gatt_trace_metadata"
            ),
            None,
        )
        if trace_artifact is None:
            return False
        trace = trace_artifact["content"]
        if (
            trace.get("complete") is not True
            or trace.get("dropped_events") != 0
            or trace.get("dropped_frames") != 0
            or trace.get("observed_route") != scope.get("route")
            or not isinstance(trace.get("frames"), list)
            or not isinstance(trace.get("events"), list)
        ):
            return False
        frame = next(
            (
                item
                for item in trace["frames"]
                if isinstance(item, dict)
                and item.get("seq") == frame_seq
                and item.get("frame_sha256") == frame_sha
                and item.get("transaction_sha256") == transaction_sha
            ),
            None,
        )
        expected_states = (
            frame.get(
                "output_states"
                if feature in {"ac_output", "dc_output", "light_output"}
                else "setting_states"
            )
            if frame
            else None
        )
        if (
            frame is None
            or frame.get("event") != "write_attempt"
            or frame.get("direction") != "tx"
            or frame.get("frame_validation") != "validated_tx"
            or frame.get("session_generation") != row.get("session_generation")
            or frame.get("command_type")
            != (
                "output_control"
                if feature in {"ac_output", "dc_output", "light_output"}
                else "settings_control"
            )
            or not isinstance(expected_states, dict)
            or expected_states.get(feature) != requested_state
            or row.get("direction") != "write"
        ):
            return False
        events = trace["events"]
        write_event = next(
            (
                item
                for item in events
                if isinstance(item, dict)
                and item.get("seq") == frame_seq
                and item.get("event") == "write_attempt"
                and item.get("transaction_sha256") == transaction_sha
            ),
            None,
        )
        generation = row.get("session_generation")
        kind = (
            "output"
            if feature in {"ac_output", "dc_output", "light_output"}
            else "settings"
        )
        submitted = [
            item
            for item in events
            if isinstance(item, dict)
            and item.get("event") == "transaction_submitted"
            and item.get("session_generation") == generation
            and item.get("transaction_kind") == kind
            and item.get("observed_route") == scope.get("route")
            and item.get("transaction_sha256") == transaction_sha
        ]
        confirmed = [
            item
            for item in events
            if isinstance(item, dict)
            and item.get("event") == "transaction_confirmed"
            and item.get("session_generation") == generation
            and item.get("observed_route") == scope.get("route")
            and item.get("transaction_sha256") == transaction_sha
            and item.get("transaction_reason") == "matching_validated_telemetry"
        ]
        if not (
            isinstance(write_event, dict)
            and write_event.get("session_generation") == generation
            and write_event.get("observed_route") == scope.get("route")
            and len(submitted) == 1
            and len(confirmed) == 1
        ):
            return False
        source_step = next(
            (
                item
                for item in artifacts
                if isinstance(item, dict)
                and isinstance(item.get("content"), dict)
                and item["content"].get("kind") == "guided_step_evidence"
                and item["content"].get("step_id") == step_id
            ),
            None,
        )
        if source_step is None:
            return False
        guided = source_step["content"]
        if not (
            guided.get("outcome") == "pass"
            and guided.get("physical_change_outcome") == "correct"
            and guided.get("physical_restore_outcome") == "correct"
        ):
            return False
        reference_exists = any(
            isinstance(step, dict)
            and step.get("step_id") == step_id
            and step.get("authorization_context") == "production"
            and step.get("authorization_context_source")
            == "runtime_production_authorized"
            and any(
                isinstance(reference, dict)
                and reference.get("artifact_id") == source_step.get("artifact_id")
                and reference.get("source_sha256") == source_step.get("source_sha256")
                for reference in step.get("machine_evidence", [])
            )
            and trace_sha in step.get("machine_evidence_sha256", [])
            for step in execution.get("steps", [])
        )
        actions = source_step["content"].get("actions", [])
        if not reference_exists or action_index >= len(actions):
            return False
        action = actions[action_index]
        transaction = action.get("transaction") if isinstance(action, dict) else None
        expected_step = {
            "ac_output": "ac_output_cycle",
            "dc_output": "dc_output_cycle",
            "light_output": "light_output_cycle",
            "eco_mode": "eco_mode_reversal",
            "work_mode": "work_mode_reversal",
            "eco_timeout": "eco_timeout_reversal",
            "car_charger": "car_charger_reversal",
        }.get(feature)
        stage_index = {"transition": 0, "restoration": 1}.get(action_stage)
        expected_guided_state = (
            ("on" if requested_state else "off")
            if feature in {"ac_output", "dc_output", "light_output"}
            and type(requested_state) is bool
            else requested_state
        )
        state_key = "target_state" if action_stage == "transition" else "initial_state"
        output_reference_valid = True
        if feature in {"ac_output", "dc_output", "light_output"}:
            if final_restoration:
                output_reference_valid = bool(
                    action_stage == "restoration"
                    and action_index == 3
                    and guided.get("final_restore_action_index") == 3
                    and guided.get("final_restore_outcome") == "correct"
                    and guided.get("initial_state")
                    == ("on" if requested_state else "off")
                )
            else:
                output_reference_valid = any(
                    isinstance(cycle, dict)
                    and cycle.get(
                        "change_action_index"
                        if action_stage == "transition"
                        else "restore_action_index"
                    )
                    == action_index
                    and cycle.get(state_key) == ("on" if requested_state else "off")
                    and cycle.get(
                        "physical_change_outcome"
                        if action_stage == "transition"
                        else "physical_restore_outcome"
                    )
                    == "correct"
                    for cycle in guided.get("output_cycles", [])
                )
        if not (
            expected_step == step_id
            and (
                output_reference_valid
                if feature in {"ac_output", "dc_output", "light_output"}
                else stage_index is None or stage_index == action_index
            )
            and (
                feature in {"ac_output", "dc_output", "light_output"}
                or guided.get(state_key) == expected_guided_state
            )
            and isinstance(action, dict)
            and trace_sha in action.get("trace_evidence_sha256", [])
            and action.get("outcome") == "confirmed"
            and action.get("confirmed") is True
            and action.get("trace_valid") is True
            and action.get("trace_complete") is True
            and action.get("route") == scope.get("route")
            and action.get("session_generation") == generation
            and isinstance(transaction, dict)
            and transaction.get("kind") == kind
            and transaction.get("session_generation") == generation
            and transaction.get("transaction_sha256") == transaction_sha
            and transaction.get("write_seq") == frame_seq
            and transaction.get("submitted_seq") == submitted[0].get("seq")
            and transaction.get("confirmed_seq") == confirmed[0].get("seq")
            and frame_seq
            < transaction.get("submitted_seq", 0)
            < transaction.get("confirmed_seq", 0)
        ):
            return False
        return action_stage is None or row.get("action_stage") == action_stage
    except OSError, UnicodeError, ValueError, TypeError, KeyError:
        return False
