from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
import re
from typing import Any
from scripts.hil._qualification.provenance import _capture_rows
from scripts.hil._qualification.context import resolve_root
from scripts.hil._qualification.schema import STATUS_REQUEST
from scripts.hil._qualification.proofs.frames import (
    _valid_protocol_frame,
    _valid_public_frame_capture,
)


def _has_bound_capture(
    values: Any,
    *,
    route: Any,
    revision_id: str,
    firmware_version: Any,
    run_id: Any,
    captured_at: Any,
    session_id: Any,
    build_fingerprint: Any,
    result_key: str,
    capability: bool,
    expected_verdict: str,
    repo_root: Path | None = None,
) -> bool:
    rows = _capture_rows(values, repo_root=repo_root)
    if rows is None:
        return False
    for row in rows:
        frame_hex = row.get("frame_hex")
        row_captured_at = row.get("captured_at")
        if not isinstance(row_captured_at, str):
            continue
        try:
            capture_time = datetime.fromisoformat(
                row_captured_at.replace("Z", "+00:00")
            )
            run_time = datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
        except AttributeError, ValueError:
            continue
        capture_scope = {
            "route": route,
            "revision_id": revision_id,
            "firmware_version": firmware_version,
            "run_id": run_id,
            "captured_at": captured_at,
            "session_id": session_id,
            "build_fingerprint": build_fingerprint,
        }
        if (
            not capability
            and result_key == "reconnect_failover"
            and isinstance(run_id, str)
            and run_id.startswith("archive-")
        ):
            capture_valid = _valid_public_scenario_capture(
                row,
                values,
                scope=capture_scope,
                scenario=result_key,
                repo_root=repo_root,
            )
        else:
            capture_kind = row.get("capability") if capability else row.get("scenario")
            capture_valid = bool(
                isinstance(frame_hex, str)
                and re.fullmatch(r"(?:[0-9A-Fa-f]{2}){1,256}", frame_hex) is not None
                and isinstance(capture_kind, str)
                and _valid_protocol_frame(
                    frame_hex,
                    row.get("direction"),
                    capture_kind,
                    row.get("requested_state") if capability else None,
                )
                or _valid_public_frame_capture(
                    row,
                    values,
                    scope=capture_scope,
                    feature=result_key,
                    requested_state=row.get("requested_state") if capability else None,
                    repo_root=repo_root,
                )
            )
        if (
            row.get("route") != route
            or row.get("revision_id") != revision_id
            or row.get("firmware_version") != firmware_version
            or row.get("run_id") != run_id
            or row.get("session_id") != session_id
            or row.get("build_fingerprint") != build_fingerprint
            or capture_time.tzinfo is None
            or run_time.tzinfo is None
            or capture_time.astimezone(UTC) != run_time.astimezone(UTC)
            or row.get("verdict") != expected_verdict
            or row.get("physical_outcome")
            != ("not_applicable" if expected_verdict == "not_applicable" else "pass")
            or not capture_valid
        ):
            continue
        if capability:
            if (
                row.get("capability") == result_key
                and row.get("operation_id") == result_key
                and row.get("direction")
                == ("write" if expected_verdict == "ok" else "observe")
            ):
                return True
        elif (
            row.get("scenario") == result_key
            and row.get("operation_id") == result_key
            and row.get("direction") in {"write", "notify"}
        ):
            return True
    return False


def _valid_public_scenario_capture(
    row: Any,
    evidence: Any,
    *,
    scope: dict[str, Any],
    scenario: str,
    repo_root: Path | None = None,
) -> bool:
    """Bind a reconnect row to its exact exported status-request trace and frame."""
    if scenario != "reconnect_failover" or not isinstance(row, dict):
        return False
    root = resolve_root(repo_root)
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
        bundle = json.loads((root / bundle_paths[0]).read_text(encoding="utf-8"))
        execution = json.loads((root / execution_paths[0]).read_text(encoding="utf-8"))
        trace_sha = row.get("source_trace_sha256")
        frame_sha = row.get("source_frame_sha256")
        transaction_sha = row.get("source_transaction_sha256")
        frame_seq = row.get("source_frame_seq")
        generation = row.get("session_generation")
        if (
            row.get("scenario") != scenario
            or row.get("operation_id") != scenario
            or row.get("source_step_id") != "basic_reconnect"
            or not isinstance(trace_sha, str)
            or re.fullmatch(r"[a-f0-9]{64}", trace_sha) is None
            or not isinstance(frame_sha, str)
            or re.fullmatch(r"[a-f0-9]{64}", frame_sha) is None
            or not isinstance(transaction_sha, str)
            or re.fullmatch(r"[a-f0-9]{64}", transaction_sha) is None
            or type(frame_seq) is not int
            or type(generation) is not int
            or not all(row.get(key) == value for key, value in scope.items())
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
        if not (
            trace.get("scenario_id") == "recovery_reconnect"
            and trace.get("observed_route") == scope["route"]
            and trace.get("complete") is True
            and trace.get("dropped_events") == 0
            and trace.get("dropped_frames") == 0
            and type(trace.get("frame_count")) is int
            and trace.get("frame_count") == len(trace.get("frames", []))
            and type(trace.get("event_count")) is int
            and trace.get("event_count") == len(trace.get("events", []))
        ):
            return False
        frame = next(
            (
                item
                for item in trace.get("frames", [])
                if isinstance(item, dict)
                and item.get("seq") == frame_seq
                and item.get("frame_sha256") == frame_sha
                and item.get("transaction_sha256") == transaction_sha
                and item.get("session_generation") == generation
                and item.get("direction") == "tx"
                and item.get("command_type") == "status_request"
                and item.get("frame_validation") == "validated_tx"
            ),
            None,
        )
        if frame is None or row.get("frame_hex", "").lower() != STATUS_REQUEST.hex():
            return False
        completed = any(
            isinstance(event, dict)
            and event.get("event") == "write_ok"
            and event.get("session_generation") == generation
            and event.get("observed_route") == scope["route"]
            and event.get("transaction_sha256") == transaction_sha
            and event.get("seq", 0) > frame_seq
            for event in trace.get("events", [])
        )
        if not completed:
            return False
        decoded_after_request = any(
            isinstance(event, dict)
            and event.get("event") == "notification_decoded"
            and event.get("session_generation") == generation
            and event.get("observed_route") == scope["route"]
            and "StatusData" in event.get("decoded_packet_types", [])
            and any(
                isinstance(write, dict)
                and write.get("event") == "write_ok"
                and write.get("transaction_sha256") == transaction_sha
                and write.get("session_generation") == generation
                and write.get("observed_route") == scope["route"]
                and write.get("seq", 0) > frame_seq
                and event.get("seq", 0) > write.get("seq", 0)
                for write in trace.get("events", [])
            )
            for event in trace.get("events", [])
        )
        if not decoded_after_request:
            return False
        artifact_id = trace_artifact.get("artifact_id")
        artifact_digest = trace_artifact.get("source_sha256")
        execution_step = next(
            (
                step
                for step in execution.get("steps", [])
                if isinstance(step, dict)
                and step.get("step_id") == "basic_reconnect"
                and trace_sha in step.get("machine_evidence_sha256", [])
                and any(
                    isinstance(reference, dict)
                    and reference.get("artifact_id") == artifact_id
                    and reference.get("source_sha256") == artifact_digest
                    for reference in step.get("machine_evidence", [])
                )
            ),
            None,
        )
        if execution_step is None:
            return False
        checkpoint = next(
            (
                item
                for item in artifacts
                if isinstance(item, dict)
                and isinstance(item.get("content"), dict)
                and item["content"].get("kind") == "scenario_checkpoint"
                and item["content"].get("scenario_id") == "recovery_reconnect"
                and any(
                    isinstance(reference, dict)
                    and reference.get("artifact_id") == item.get("artifact_id")
                    and reference.get("source_sha256") == item.get("source_sha256")
                    for reference in execution_step.get("machine_evidence", [])
                )
            ),
            None,
        )
        if checkpoint is None:
            return False
        recovery_steps = [
            step
            for step in checkpoint["content"].get("steps", [])
            if isinstance(step, dict) and step.get("step_id") == "recovered_session"
        ]
        if not recovery_steps:
            return False
        recovery = recovery_steps[-1]
        observation = recovery.get("observation")
        if isinstance(observation, dict) and isinstance(
            observation.get("observation"), dict
        ):
            observation = observation["observation"]
        if not (
            recovery.get("outcome") == "pass"
            and isinstance(observation, dict)
            and observation.get("session_generation_after") == generation
            and type(observation.get("session_generation_before")) is int
            and observation["session_generation_before"] != generation
            and observation.get("fresh_status_telemetry") is True
            and observation.get("trace_complete") is True
            and observation.get("route_verified") is True
            and observation.get("route") == scope["route"]
        ):
            return False
        return any(
            isinstance(step, dict)
            and step.get("step_id") == "basic_reconnect"
            and trace_sha in step.get("machine_evidence_sha256", [])
            and any(
                isinstance(reference, dict)
                and reference.get("artifact_id") == artifact_id
                and reference.get("source_sha256") == artifact_digest
                for reference in step.get("machine_evidence", [])
            )
            for step in execution.get("steps", [])
        )
    except OSError, UnicodeError, ValueError, TypeError, KeyError:
        return False


def _valid_tier_capture_row(
    row: Any,
    scope: dict[str, Any],
    feature: str,
    requested_state: Any,
    action_stage: str,
    evidence: Any = None,
    *,
    final_restoration: bool = False,
    require_source_graph: bool = False,
    repo_root: Path | None = None,
) -> bool:
    """Validate one physical write row, including its encoded target state."""
    if not isinstance(row, dict):
        return False
    return bool(
        all(row.get(key) == value for key, value in scope.items())
        and row.get("capability") == feature
        and row.get("operation_id") == feature
        and row.get("action_stage") == action_stage
        and type(row.get("requested_state")) is type(requested_state)
        and row.get("requested_state") == requested_state
        and row.get("direction") == "write"
        and row.get("verdict") == "ok"
        and row.get("physical_outcome") == "pass"
        and (
            not require_source_graph
            and isinstance(row.get("frame_hex"), str)
            and _valid_protocol_frame(
                row["frame_hex"], "write", feature, requested_state
            )
            or _valid_public_frame_capture(
                row,
                evidence,
                scope=scope,
                feature=feature,
                requested_state=requested_state,
                action_stage=action_stage,
                final_restoration=final_restoration,
                repo_root=repo_root,
            )
        )
    )
