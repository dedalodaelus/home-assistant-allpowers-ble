"""Validate cross-file capture, scenario, and transaction evidence bindings."""

from __future__ import annotations

import json
from typing import Any

from ...api import HAAPIError
from ..schema.common import _declared_public_target_expected, _load_public_json


def _validate_cross_evidence(
    data: dict[str, bytes],
    captures: dict[str, Any],
    event_rows: list[dict[str, Any]],
    frame_rows: list[dict[str, Any]],
) -> None:
    if (
        "session.json" not in data
        or "report.md" not in data
        or (captures["count"] and "frames.jsonl" not in data)
        or ("tier-execution.json" in data) != ("tier-artifacts.json" in data)
    ):
        raise HAAPIError("Required public archive members are missing")
    if "tier-execution.json" in data:
        execution = _load_public_json(data["tier-execution.json"])
        artifact_bundle = _load_public_json(data["tier-artifacts.json"])
        artifacts = {item["artifact_id"]: item for item in artifact_bundle["artifacts"]}
        referenced: dict[str, str] = {}
        for step in execution["steps"]:
            for reference in step["machine_evidence"]:
                artifact_id = reference["artifact_id"]
                if artifact_id in referenced:
                    raise HAAPIError("Duplicate public guided evidence reference")
                referenced[artifact_id] = reference["source_sha256"]
        if set(artifacts) != set(referenced) or any(
            artifacts[artifact_id]["source_sha256"] != digest
            for artifact_id, digest in referenced.items()
        ):
            raise HAAPIError("Public guided evidence binding mismatch")
    event_rows = [
        _load_public_json(line) for line in data.get("events.jsonl", b"").splitlines()
    ]
    frame_rows = [
        _load_public_json(line) for line in data.get("frames.jsonl", b"").splitlines()
    ]
    capture_rows = captures["by_capture"]
    if (
        captures["count"] != len(capture_rows)
        or captures["events"] != len(event_rows)
        or captures["frames"] != len(frame_rows)
        or captures["dropped_events"]
        != sum(row["dropped_events"] for row in capture_rows)
        or captures["dropped_frames"]
        != sum(row["dropped_frames"] for row in capture_rows)
        or captures["complete"]
        != (bool(capture_rows) and all(row["complete"] for row in capture_rows))
    ):
        raise HAAPIError("HIL archive capture counters do not match evidence")
    per_capture_counts: dict[str, int] = {}
    capture_ids = [row["capture_id"] for row in capture_rows]
    if len(capture_ids) != len(set(capture_ids)):
        raise HAAPIError("Duplicate HIL capture identity")
    declared_captures = set(capture_ids)
    event_identity_rows = [(row["capture_id"], row["seq"]) for row in event_rows]
    if len(event_identity_rows) != len(set(event_identity_rows)):
        raise HAAPIError("Duplicate HIL event reference")
    if any(
        capture_id not in declared_captures for capture_id, _ in event_identity_rows
    ):
        raise HAAPIError("HIL event references undeclared capture")
    observed_routes_by_capture: dict[str, set[str]] = {}
    for row in event_rows:
        observed_route = row["observed_route"]
        if observed_route in {"local_adapter", "active_proxy"}:
            observed_routes_by_capture.setdefault(row["capture_id"], set()).add(
                observed_route
            )
    for capture in capture_rows:
        declared_route = capture["route"]
        observed_routes = observed_routes_by_capture.get(capture["capture_id"], set())
        if declared_route in {"local_adapter", "active_proxy"} and (
            observed_routes - {declared_route}
        ):
            raise HAAPIError("HIL capture route conflicts with route observations")
    event_references = set()
    for row in event_rows:
        capture_id = row["capture_id"]
        count = per_capture_counts.get(capture_id)
        per_capture_counts[capture_id] = 1 if count is None else count + 1
        event_references.add(f"{row['capture_id']}:{row['seq']}")
    if any(
        per_capture_counts.get(row["capture_id"], 0) != row["events"]
        for row in capture_rows
    ):
        raise HAAPIError("HIL archive event references do not match captures")
    frame_counts: dict[str, int] = {}
    frames_by_reference = {}
    frame_identity_rows = [(row["capture_id"], row["seq"]) for row in frame_rows]
    if len(frame_identity_rows) != len(set(frame_identity_rows)):
        raise HAAPIError("Duplicate HIL frame reference")
    if any(
        capture_id not in declared_captures for capture_id, _ in frame_identity_rows
    ):
        raise HAAPIError("HIL frame references undeclared capture")
    for frame in frame_rows:
        if f"{frame['capture_id']}:{frame['seq']}" not in event_references:
            raise HAAPIError("HIL frame metadata has no corresponding event")
        frame_counts[frame["capture_id"]] = frame_counts.get(frame["capture_id"], 0) + 1
        frames_by_reference[(frame["capture_id"], frame["seq"])] = frame
    if any(
        frame_counts.get(row["capture_id"], 0) != row["frames"] for row in capture_rows
    ):
        raise HAAPIError("HIL archive frame counters do not match evidence")
    if "scenarios.json" in data:
        scenario_steps = json.loads(data["scenarios.json"])["steps"]
        complete_captures = {
            row["capture_id"] for row in capture_rows if row["complete"]
        }

        def verify_step_channel(refs: list[str], missing: bool) -> None:
            if any(ref not in event_references for ref in refs):
                raise HAAPIError("HIL scenario references missing event evidence")
            if not refs:
                if not missing:
                    raise HAAPIError("HIL scenario marks absent evidence complete")
                return
            rows = [
                next(
                    row
                    for row in event_rows
                    if f"{row['capture_id']}:{row['seq']}" == ref
                )
                for ref in refs
            ]
            if (
                len(rows) != 3
                or [row["event"] for row in rows]
                != [
                    "write_attempt",
                    "transaction_submitted",
                    "transaction_confirmed",
                ]
                or len({row["capture_id"] for row in rows}) != 1
                or len({row["session_generation"] for row in rows}) != 1
                or rows[1]["transaction_kind"] not in {"output", "settings"}
            ):
                raise HAAPIError(
                    "HIL step evidence does not prove a confirmed transaction"
                )
            write_frame = frames_by_reference.get(
                (rows[0]["capture_id"], rows[0]["seq"])
            )
            expected_command = (
                "output_control"
                if rows[1]["transaction_kind"] == "output"
                else "settings_control"
            )
            if (
                not isinstance(write_frame, dict)
                or write_frame.get("direction") != "tx"
                or write_frame.get("frame_validation") != "validated_tx"
                or write_frame.get("command_type") != expected_command
                or write_frame.get("session_generation")
                != rows[0]["session_generation"]
            ):
                raise HAAPIError(
                    "HIL step evidence lacks a matching validated control frame"
                )
            if not missing and any(
                row["capture_id"] not in complete_captures for row in rows
            ):
                raise HAAPIError("HIL scenario relies on incomplete capture evidence")

        for step in scenario_steps:
            target, expected = _declared_public_target_expected(
                json.loads(data["scenarios.json"])["scenario_id"],
                step["step_id"],
                step["expected"],
                step["observation"].get("pre_state"),
            )
            if step["target"] != target or step["expected"] != expected:
                raise HAAPIError(
                    "HIL scenario target or expected value disagrees with declaration"
                )
            if any(ref not in event_references for ref in step["observation_evidence"]):
                raise HAAPIError("HIL observation references missing event evidence")
            for ref in step["observation_evidence"]:
                capture_id, seq = ref.split(":", 1)
                matching = next(
                    row
                    for row in event_rows
                    if row["capture_id"] == capture_id and row["seq"] == int(seq)
                )
                if matching["event"] != "route_observed":
                    raise HAAPIError(
                        "HIL observation reference is not a route observation"
                    )
            verify_step_channel(step["evidence"], step["missing_evidence"])
            verify_step_channel(
                step["cleanup_evidence"], step["cleanup_missing_evidence"]
            )
