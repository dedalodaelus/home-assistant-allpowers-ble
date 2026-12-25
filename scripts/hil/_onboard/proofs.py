"""Validated artifact and Bronze capture proof helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..tier_contract import REQUESTED_ROUTES
from .contracts import VERIFIED_ROUTES


def _bronze_sample_window_exceeded(bronze: Any) -> bool:
    """Identify a valid runner-clock sample interval longer than 60 seconds."""
    samples = bronze.get("samples") if isinstance(bronze, dict) else None
    if not isinstance(samples, list) or len(samples) != 2:
        return False
    timestamps = []
    for sample in samples:
        value = sample.get("sampled_at_utc") if isinstance(sample, dict) else None
        if not isinstance(value, str):
            return False
        try:
            timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return False
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            return False
        timestamps.append(timestamp.astimezone(UTC))
    return (timestamps[1] - timestamps[0]).total_seconds() > 60


def _bronze_sample_window_is_only_freshness_failure(bronze: Any) -> bool:
    """Check whether the 60-second runner sample interval is the sole failure."""
    if not _bronze_sample_window_exceeded(bronze):
        return False
    samples = bronze.get("samples")
    freshness = bronze.get("status_freshness")
    if (
        not isinstance(samples, list)
        or len(samples) != 2
        or not isinstance(freshness, dict)
    ):
        return False
    try:
        first_time = datetime.fromisoformat(
            samples[0]["sampled_at_utc"].replace("Z", "+00:00")
        )
    except AttributeError, KeyError, TypeError, ValueError:
        return False
    normalized_samples = [dict(samples[0]), dict(samples[1])]
    normalized_samples[1]["sampled_at_utc"] = (
        first_time + timedelta(seconds=60)
    ).isoformat()
    status_event = {
        "event": "notification_decoded",
        "capture_id": freshness.get("capture_id"),
        "session_generation": freshness.get("session_generation"),
        "seq": freshness.get("decoded_response_seq"),
        "utc": freshness.get("decoded_response_at_utc"),
        "status_measurement": freshness.get("status_measurement"),
    }
    try:
        from ..evidence import _bronze_samples_fresh

        return _bronze_samples_fresh(
            normalized_samples,
            status_evidence=freshness,
            status_event=status_event,
        )
    except ImportError, TypeError, ValueError:
        return False


def _safe_read_file(run_directory: Path, relative: str) -> bytes | None:
    root = run_directory.parent.parent.resolve()
    candidate = Path(os.path.abspath(run_directory / relative))
    try:
        parts = candidate.relative_to(root).parts
        current = root
        for part in parts:
            current = current / part
            if current.is_symlink():
                return None
        metadata = candidate.lstat()
        if not stat.S_ISREG(metadata.st_mode):
            return None
        return candidate.read_bytes()
    except OSError, ValueError:
        return None


def _verified_artifact_refs(
    execution_step: dict[str, Any], run_directory: Path
) -> list[dict[str, str]]:
    references = execution_step.get("machine_evidence")
    if not isinstance(references, list) or not references:
        return []
    valid: list[dict[str, str]] = []
    for reference in references:
        if not isinstance(reference, dict):
            continue
        relative = reference.get("path")
        digest = reference.get("sha256")
        if (
            not isinstance(relative, str)
            or not isinstance(digest, str)
            or re.fullmatch(r"[a-f0-9]{64}", digest) is None
        ):
            continue
        content = _safe_read_file(run_directory, relative)
        if content is None:
            continue
        if hashlib.sha256(content).hexdigest() != digest:
            continue
        valid.append({"path": relative, "sha256": digest})
    return valid


def _valid_tier_step_acquisition(
    run_directory: Path, step_id: str, references: list[dict[str, str]]
) -> bool:
    """Require the runner's reviewed-step artifact to prove safe restoration."""
    artifact = next(
        (
            item
            for item in references
            if Path(item["path"]).name == f"tier-{step_id}.json"
        ),
        None,
    )
    content = (
        _safe_read_file(run_directory, artifact["path"])
        if artifact is not None
        else None
    )
    try:
        evidence = json.loads(content) if content is not None else None
    except UnicodeError, ValueError:
        return False
    if not isinstance(evidence, dict) or evidence.get("step_id") != step_id:
        return False
    is_output = step_id.endswith("_output_cycle")
    actions = evidence.get("actions")
    expected_actions = 4 if is_output else 2
    if (
        evidence.get("outcome") != "pass"
        or evidence.get("restored_state") != evidence.get("initial_state")
        or evidence.get("physical_restore_outcome") != "correct"
        or not isinstance(actions, list)
        or len(actions) != expected_actions
    ):
        return False
    if is_output and (
        evidence.get("final_restore_action_index") != 3
        or evidence.get("final_restore_outcome") != "correct"
    ):
        return False
    for action in actions:
        trace_refs = action.get("trace_evidence") if isinstance(action, dict) else None
        if (
            not isinstance(action, dict)
            or action.get("outcome") != "confirmed"
            or action.get("confirmed") is not True
            or action.get("trace_valid") is not True
            or action.get("trace_complete") is not True
            or action.get("route") not in VERIFIED_ROUTES
            or action.get("trace_route") != action.get("route")
            or not isinstance(trace_refs, list)
            or not trace_refs
        ):
            return False
        for reference in trace_refs:
            if not isinstance(reference, dict):
                return False
            relative = reference.get("path")
            digest = reference.get("sha256")
            trace_content = (
                _safe_read_file(run_directory, relative)
                if isinstance(relative, str)
                else None
            )
            if (
                trace_content is None
                or not isinstance(digest, str)
                or hashlib.sha256(trace_content).hexdigest() != digest
            ):
                return False
    return True


def _valid_bronze_capture(
    run_directory: Path,
    bronze: dict[str, Any],
    *,
    run_id: str,
    routes: list[str],
    requested_route: str,
    status_exchange: Any,
) -> bool:
    probe = bronze.get("protocol_probe")
    trace_dir = probe.get("trace") if isinstance(probe, dict) else None
    if (
        not isinstance(probe, dict)
        or probe.get("outcome") != "pass"
        or probe.get("route") not in routes
        or requested_route not in REQUESTED_ROUTES
        or (requested_route != "auto" and probe.get("route") != requested_route)
        or type(probe.get("session_generation")) is not int
        or probe["session_generation"] < 1
        or not isinstance(trace_dir, str)
    ):
        return False
    try:
        from scripts.hil import qualification_validation as validation

        expected_request = validation.STATUS_REQUEST.hex()
    except ImportError, AttributeError:
        return False
    if probe.get("status_request_hex") != expected_request:
        return False
    trace_meta = _safe_read_file(run_directory, f"{trace_dir}/trace.json")
    events_bytes = _safe_read_file(run_directory, f"{trace_dir}/events.jsonl")
    frames_bytes = _safe_read_file(run_directory, f"{trace_dir}/frames.jsonl")
    expected_trace_digest = probe.get("trace_sha256")
    if (
        trace_meta is None
        or events_bytes is None
        or frames_bytes is None
        or not isinstance(expected_trace_digest, str)
        or hashlib.sha256(trace_meta).hexdigest() != expected_trace_digest
    ):
        return False
    try:
        metadata = json.loads(trace_meta)
        events = [json.loads(line) for line in events_bytes.splitlines() if line]
        frames = [json.loads(line) for line in frames_bytes.splitlines() if line]
    except UnicodeError, ValueError:
        return False
    if (
        not isinstance(metadata, dict)
        or metadata.get("run_id") != run_id
        or metadata.get("scenario_id") != "read_only_snapshot"
        or metadata.get("capture_id") != probe.get("capture_id")
        or metadata.get("complete") is not True
        or metadata.get("dropped_events") != 0
        or metadata.get("dropped_frames") != 0
        or metadata.get("observed_route") != probe.get("route")
    ):
        return False
    status_tx, write_ok, decoded, write_failed = status_exchange(events, frames)
    correlated_records = (status_tx, write_ok, decoded)
    correlated = bool(
        status_tx is not None
        and write_ok is not None
        and decoded is not None
        and not write_failed
        and all(
            record.get("capture_id", metadata["capture_id"]) == probe.get("capture_id")
            for record in correlated_records
            if isinstance(record, dict)
        )
        and status_tx.get("hex") == expected_request
        and status_tx.get("session_generation") == probe.get("session_generation")
        and status_tx.get("seq") == probe.get("status_request_seq")
        and write_ok.get("seq") == probe.get("status_write_ok_seq")
        and decoded.get("seq") == probe.get("decoded_response_seq")
    )
    if not correlated:
        return False
    freshness = bronze.get("status_freshness")
    if freshness is None:
        return True
    capture_started = [
        event for event in events if event.get("event") == "capture_started"
    ]
    capture_stopped = [
        event for event in events if event.get("event") == "capture_stopped"
    ]
    return bool(
        isinstance(freshness, dict)
        and set(freshness)
        == {
            "capture_id",
            "session_generation",
            "status_notification_count_before",
            "status_notification_count_after",
            "decoded_response_seq",
            "decoded_response_at_utc",
            "capture_started_seq",
            "capture_stopped_seq",
            "status_measurement",
        }
        and freshness.get("capture_id") == probe.get("capture_id")
        and freshness.get("session_generation") == status_tx.get("session_generation")
        and freshness.get("decoded_response_seq") == decoded.get("seq")
        and freshness.get("decoded_response_at_utc") == decoded.get("utc")
        and freshness.get("status_measurement") == decoded.get("status_measurement")
        and len(capture_started) == 1
        and len(capture_stopped) == 1
        and freshness.get("capture_started_seq") == capture_started[0].get("seq")
        and freshness.get("capture_stopped_seq") == capture_stopped[0].get("seq")
        and type(freshness.get("capture_started_seq")) is int
        and type(freshness.get("capture_stopped_seq")) is int
        and capture_started[0].get("session_generation")
        == status_tx.get("session_generation")
        and freshness["capture_started_seq"]
        < decoded["seq"]
        < freshness["capture_stopped_seq"]
        and type(freshness.get("status_notification_count_before")) is int
        and type(freshness.get("status_notification_count_after")) is int
        and 0
        <= freshness["status_notification_count_before"]
        < freshness["status_notification_count_after"]
        <= 1_000_000_000
    )
