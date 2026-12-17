"""Validate cross-file capture, scenario, and transaction evidence bindings."""

from __future__ import annotations

import json
from typing import Any

from ...api import HAAPIError
from ..schema.common import _declared_public_target_expected, _load_public_json
from .guided_traces import validate_guided_traces


def _validate_guided_artifact_bindings(data: dict[str, bytes]) -> None:
    if ("tier-execution.json" in data) != ("tier-artifacts.json" in data):
        raise HAAPIError("Required public archive members are missing")
    if "tier-execution.json" not in data:
        return
    execution = _load_public_json(data["tier-execution.json"])
    bundle = _load_public_json(data["tier-artifacts.json"])
    artifacts = {item["artifact_id"]: item for item in bundle["artifacts"]}
    references = {}
    for step in execution["steps"]:
        for reference in step["machine_evidence"]:
            artifact_id = reference["artifact_id"]
            if artifact_id in references:
                raise HAAPIError("Duplicate public guided evidence reference")
            references[artifact_id] = reference["source_sha256"]
    if set(artifacts) != set(references) or any(
        artifacts[artifact_id]["source_sha256"] != digest
        for artifact_id, digest in references.items()
    ):
        raise HAAPIError("Public guided evidence binding mismatch")
    validate_guided_traces(execution, artifacts)


def _load_rows(
    data: dict[str, bytes],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    events = [
        _load_public_json(line) for line in data.get("events.jsonl", b"").splitlines()
    ]
    frames = [
        _load_public_json(line) for line in data.get("frames.jsonl", b"").splitlines()
    ]
    return events, frames


def _validate_capture_counters(
    captures: dict[str, Any],
    event_rows: list[dict[str, Any]],
    frame_rows: list[dict[str, Any]],
    capture_rows: list[dict[str, Any]],
) -> None:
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


def _declared_capture_ids(capture_rows: list[dict[str, Any]]) -> set[str]:
    capture_ids = [row["capture_id"] for row in capture_rows]
    if len(capture_ids) != len(set(capture_ids)):
        raise HAAPIError("Duplicate HIL capture identity")
    return set(capture_ids)


def _validate_event_references(
    event_rows: list[dict[str, Any]], declared_captures: set[str]
) -> tuple[set[tuple[str, int]], set[str], dict[str, set[str]]]:
    identities = [(row["capture_id"], row["seq"]) for row in event_rows]
    if len(identities) != len(set(identities)):
        raise HAAPIError("Duplicate HIL event reference")
    if any(capture_id not in declared_captures for capture_id, _ in identities):
        raise HAAPIError("HIL event references undeclared capture")
    references = set()
    routes: dict[str, set[str]] = {}
    for row in event_rows:
        references.add(f"{row['capture_id']}:{row['seq']}")
        route = row["observed_route"]
        if route in {"local_adapter", "active_proxy"}:
            routes.setdefault(row["capture_id"], set()).add(route)
    return set(identities), references, routes


def _validate_capture_routes(
    capture_rows: list[dict[str, Any]], observed_routes: dict[str, set[str]]
) -> None:
    for capture in capture_rows:
        route = capture["route"]
        observed = observed_routes.get(capture["capture_id"], set())
        if route in {"local_adapter", "active_proxy"} and observed - {route}:
            raise HAAPIError("HIL capture route conflicts with route observations")


def _validate_event_counts(
    event_rows: list[dict[str, Any]], capture_rows: list[dict[str, Any]]
) -> None:
    counts: dict[str, int] = {}
    for row in event_rows:
        capture_id = row["capture_id"]
        count = counts.get(capture_id)
        counts[capture_id] = 1 if count is None else count + 1
    if any(counts.get(row["capture_id"], 0) != row["events"] for row in capture_rows):
        raise HAAPIError("HIL archive event references do not match captures")


def _validate_frame_references(
    frame_rows: list[dict[str, Any]],
    declared_captures: set[str],
    event_references: set[str],
    capture_rows: list[dict[str, Any]],
) -> dict[tuple[str, int], dict[str, Any]]:
    identities = [(row["capture_id"], row["seq"]) for row in frame_rows]
    if len(identities) != len(set(identities)):
        raise HAAPIError("Duplicate HIL frame reference")
    if any(capture_id not in declared_captures for capture_id, _ in identities):
        raise HAAPIError("HIL frame references undeclared capture")
    counts: dict[str, int] = {}
    by_reference = {}
    for frame in frame_rows:
        reference = f"{frame['capture_id']}:{frame['seq']}"
        if reference not in event_references:
            raise HAAPIError("HIL frame metadata has no corresponding event")
        capture_id = frame["capture_id"]
        counts[capture_id] = counts.get(capture_id, 0) + 1
        by_reference[(capture_id, frame["seq"])] = frame
    if any(counts.get(row["capture_id"], 0) != row["frames"] for row in capture_rows):
        raise HAAPIError("HIL archive frame counters do not match evidence")
    return by_reference


def _verify_step_channel(
    refs: list[str],
    missing: bool,
    event_references: set[str],
    event_rows: list[dict[str, Any]],
    frames_by_reference: dict[tuple[str, int], dict[str, Any]],
    complete_captures: set[str],
) -> None:
    if any(ref not in event_references for ref in refs):
        raise HAAPIError("HIL scenario references missing event evidence")
    if not refs:
        if not missing:
            raise HAAPIError("HIL scenario marks absent evidence complete")
        return
    rows = [
        next(row for row in event_rows if f"{row['capture_id']}:{row['seq']}" == ref)
        for ref in refs
    ]
    valid_transaction = (
        len(rows) == 3
        and [row["event"] for row in rows]
        == ["write_attempt", "transaction_submitted", "transaction_confirmed"]
        and len({row["capture_id"] for row in rows}) == 1
        and len({row["session_generation"] for row in rows}) == 1
        and rows[1]["transaction_kind"] in {"output", "settings"}
    )
    if not valid_transaction:
        raise HAAPIError("HIL step evidence does not prove a confirmed transaction")
    write_frame = frames_by_reference.get((rows[0]["capture_id"], rows[0]["seq"]))
    expected_command = (
        "output_control"
        if rows[1]["transaction_kind"] == "output"
        else "settings_control"
    )
    valid_frame = (
        isinstance(write_frame, dict)
        and write_frame.get("direction") == "tx"
        and write_frame.get("frame_validation") == "validated_tx"
        and write_frame.get("command_type") == expected_command
        and write_frame.get("session_generation") == rows[0]["session_generation"]
    )
    if not valid_frame:
        raise HAAPIError("HIL step evidence lacks a matching validated control frame")
    if not missing and any(row["capture_id"] not in complete_captures for row in rows):
        raise HAAPIError("HIL scenario relies on incomplete capture evidence")


def _validate_scenario_evidence(
    data: dict[str, bytes],
    capture_rows: list[dict[str, Any]],
    event_rows: list[dict[str, Any]],
    event_references: set[str],
    frames_by_reference: dict[tuple[str, int], dict[str, Any]],
) -> None:
    if "scenarios.json" not in data:
        return
    scenario = json.loads(data["scenarios.json"])
    complete_captures = {row["capture_id"] for row in capture_rows if row["complete"]}
    for step in scenario["steps"]:
        target, expected = _declared_public_target_expected(
            scenario["scenario_id"],
            step["step_id"],
            step["expected"],
            step["observation"].get("pre_state"),
        )
        if step["target"] != target or step["expected"] != expected:
            raise HAAPIError(
                "HIL scenario target or expected value disagrees with declaration"
            )
        observation_refs = step["observation_evidence"]
        if any(ref not in event_references for ref in observation_refs):
            raise HAAPIError("HIL observation references missing event evidence")
        for reference in observation_refs:
            capture_id, seq = reference.split(":", 1)
            matching = next(
                row
                for row in event_rows
                if row["capture_id"] == capture_id and row["seq"] == int(seq)
            )
            if matching["event"] != "route_observed":
                raise HAAPIError("HIL observation reference is not a route observation")
        _verify_step_channel(
            step["evidence"],
            step["missing_evidence"],
            event_references,
            event_rows,
            frames_by_reference,
            complete_captures,
        )
        _verify_step_channel(
            step["cleanup_evidence"],
            step["cleanup_missing_evidence"],
            event_references,
            event_rows,
            frames_by_reference,
            complete_captures,
        )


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
    ):
        raise HAAPIError("Required public archive members are missing")
    _validate_guided_artifact_bindings(data)
    event_rows, frame_rows = _load_rows(data)
    capture_rows = captures["by_capture"]
    _validate_capture_counters(captures, event_rows, frame_rows, capture_rows)
    declared_captures = _declared_capture_ids(capture_rows)
    _, event_references, routes = _validate_event_references(
        event_rows, declared_captures
    )
    _validate_capture_routes(capture_rows, routes)
    _validate_event_counts(event_rows, capture_rows)
    frames = _validate_frame_references(
        frame_rows, declared_captures, event_references, capture_rows
    )
    _validate_scenario_evidence(
        data, capture_rows, event_rows, event_references, frames
    )
