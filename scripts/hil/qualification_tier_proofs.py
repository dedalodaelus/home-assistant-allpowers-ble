from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import math
import re
from typing import Any
from scripts.hil.qualification_frame_proofs import _valid_public_frame_capture
from scripts.hil.qualification_capture_public import (
    _has_bound_capture,
    _valid_tier_capture_row,
)
from scripts.hil.qualification_provenance import _archive_backed_run, _capture_rows
from scripts.hil.qualification_schema import _error
from scripts.hil import qualification_context


def _tier_artifact(
    path: Any, evidence: Any, artifact_type: str, scope: dict[str, Any]
) -> dict[str, Any] | None:
    if (
        not isinstance(path, str)
        or not isinstance(evidence, list)
        or path not in evidence
    ):
        return None
    target = (qualification_context.ROOT / path).resolve()
    try:
        target.relative_to(qualification_context.ROOT)
        value = json.loads(target.read_text(encoding="utf-8"))
    except OSError, UnicodeError, ValueError:
        return None
    if not isinstance(value, dict) or value.get("artifact_type") != artifact_type:
        return None
    return (
        value
        if all(value.get(key) == expected for key, expected in scope.items())
        else None
    )


def _check_output_transitions(
    item: dict[str, Any],
    context: str,
    feature: str,
    errors: list[str],
    *,
    scope: dict[str, Any],
    require_final_restoration: bool,
    allow_legacy_tier_review: bool = False,
) -> None:
    review = item.get("physical_review")
    transitions = review.get("output_transitions") if isinstance(review, dict) else None
    if not isinstance(transitions, list) or len(transitions) != 2:
        _error(errors, f"{context} requires reviewed on and off transition evidence")
        return
    states: set[str] = set()
    for transition in transitions:
        if not isinstance(transition, dict) or transition.get("state") not in {
            "on",
            "off",
        }:
            _error(errors, f"{context} has an invalid output transition record")
            continue
        state = transition["state"]
        artifact = _tier_artifact(
            transition.get("evidence"), item.get("evidence"), "output_transition", scope
        )
        capture = transition.get("capture_evidence")
        rows = _capture_rows([capture]) if isinstance(capture, str) else None
        expected_request = state == "on"
        bound_capture = bool(
            isinstance(capture, str)
            and capture in item.get("evidence", [])
            and rows
            and _has_bound_capture(
                [capture, *item.get("evidence", [])],
                route=scope["route"],
                revision_id=scope["revision_id"],
                firmware_version=scope["firmware_version"],
                run_id=scope["run_id"],
                captured_at=scope["captured_at"],
                session_id=scope["session_id"],
                build_fingerprint=scope["build_fingerprint"],
                result_key=feature,
                capability=True,
                expected_verdict="ok",
            )
            and any(
                _valid_tier_capture_row(
                    row,
                    scope,
                    feature,
                    expected_request,
                    "transition",
                    item.get("evidence"),
                    require_source_graph=_archive_backed_run(
                        {"run_id": scope["run_id"]}
                    ),
                )
                for row in rows
            )
        )
        initial = "off" if state == "on" else "on"
        if (
            state in states
            or artifact is None
            or artifact.get("feature") != feature
            or artifact.get("requested_state") != state
            or artifact.get("observed_state") != state
            or artifact.get("initial_state") != initial
            or artifact.get("restored") is not True
            or artifact.get("restored_state") != initial
            or not bound_capture
            or not _valid_restoration_capture(
                transition.get("restoration_capture"),
                item,
                scope,
                feature,
                initial == "on",
            )
        ):
            _error(
                errors,
                f"{context} {state} transition lacks bound observation and restoration",
            )
        states.add(state)
    if states != {"on", "off"}:
        _error(errors, f"{context} requires both on and off transition evidence")
    if require_final_restoration and not _valid_final_output_restoration(
        item, feature, scope, allow_legacy_tier_review=allow_legacy_tier_review
    ):
        _error(
            errors,
            f"{context} requires independently reviewed final restoration to the original state",
        )


def _valid_final_output_restoration(
    item: dict[str, Any],
    feature: str,
    scope: dict[str, Any],
    *,
    allow_legacy_tier_review: bool = False,
) -> bool:
    """Require persisted proof of the separate final output restoration action."""
    review = item.get("physical_review")
    final = review.get("final_restoration") if isinstance(review, dict) else None
    reference_keys = {
        "trace_sha256",
        "frame_sha256",
        "frame_seq",
        "transaction_sha256",
        "session_generation",
        "source_action_index",
        "action_stage",
        "source_step_id",
        "requested_state",
    }
    legacy_final = (
        allow_legacy_tier_review
        and isinstance(final, dict)
        and "assurance" not in final
        and "assurance" not in review
        and frozenset(final)
        in {
            frozenset({"state", "capture_evidence", "frame_evidence", "confirmed"}),
            frozenset(
                {
                    "state",
                    "capture_evidence",
                    "frame_evidence",
                    "confirmed",
                    "reviewer_independent_from_operator",
                }
            ),
        }
        and (
            "reviewer_independent_from_operator" not in final
            or type(final.get("reviewer_independent_from_operator")) is bool
        )
    )
    current_final = isinstance(final, dict) and set(final) == {
        "state",
        "capture_evidence",
        "frame_evidence",
        "confirmed",
        "reviewer_independent_from_operator",
        "assurance",
    }
    if (
        not isinstance(final, dict)
        or not (current_final or legacy_final)
        or final.get("state") not in {"on", "off"}
        or final.get("confirmed") is not True
        or (
            not legacy_final
            and final.get("assurance")
            not in {"operator_attested", "independently_reviewed"}
        )
        or (
            not legacy_final
            and final.get("reviewer_independent_from_operator")
            is not (final.get("assurance") == "independently_reviewed")
        )
        or not isinstance(review, dict)
        or (not legacy_final and review.get("assurance") != final.get("assurance"))
        or not isinstance(review.get("reviewed_by"), str)
        or not review["reviewed_by"].strip()
        or not isinstance(final.get("capture_evidence"), str)
        or final["capture_evidence"] not in item.get("evidence", [])
        or not isinstance(final.get("frame_evidence"), dict)
        or set(final["frame_evidence"]) != reference_keys
    ):
        return False
    reference = final["frame_evidence"]
    requested_state = final["state"] == "on"
    if (
        reference.get("source_action_index") != 3
        or reference.get("action_stage") != "restoration"
        or reference.get("source_step_id")
        != {
            "ac_output": "ac_output_cycle",
            "dc_output": "dc_output_cycle",
            "light_output": "light_output_cycle",
        }.get(feature)
        or type(reference.get("requested_state")) is not bool
        or reference.get("requested_state") is not requested_state
        or any(
            not isinstance(reference.get(key), str)
            or re.fullmatch(r"[a-f0-9]{64}", reference[key]) is None
            for key in ("trace_sha256", "frame_sha256", "transaction_sha256")
        )
        or type(reference.get("frame_seq")) is not int
        or reference["frame_seq"] < 1
        or type(reference.get("session_generation")) is not int
        or reference["session_generation"] < 1
    ):
        return False
    rows = _capture_rows([final["capture_evidence"]])
    if not rows or len(rows) != 1:
        return False
    row = rows[0]
    if any(
        row.get(row_key) != reference.get(reference_key)
        for row_key, reference_key in {
            "source_trace_sha256": "trace_sha256",
            "source_frame_sha256": "frame_sha256",
            "source_frame_seq": "frame_seq",
            "source_transaction_sha256": "transaction_sha256",
            "session_generation": "session_generation",
            "source_action_index": "source_action_index",
            "action_stage": "action_stage",
            "source_step_id": "source_step_id",
            "requested_state": "requested_state",
        }.items()
    ):
        return False
    return bool(
        _has_bound_capture(
            [final["capture_evidence"], *item.get("evidence", [])],
            route=scope["route"],
            revision_id=scope["revision_id"],
            firmware_version=scope["firmware_version"],
            run_id=scope["run_id"],
            captured_at=scope["captured_at"],
            session_id=scope["session_id"],
            build_fingerprint=scope["build_fingerprint"],
            result_key=feature,
            capability=True,
            expected_verdict="ok",
        )
        and all(row.get(key) == value for key, value in scope.items())
        and row.get("capability") == feature
        and row.get("operation_id") == feature
        and row.get("action_stage") == "restoration"
        and type(row.get("requested_state")) is bool
        and row.get("requested_state") is requested_state
        and row.get("direction") == "write"
        and row.get("verdict") == "ok"
        and row.get("physical_outcome") == "pass"
        and _valid_public_frame_capture(
            row,
            item.get("evidence"),
            scope=scope,
            feature=feature,
            requested_state=requested_state,
            action_stage="restoration",
            final_restoration=True,
        )
    )


def _check_feature_restoration(
    item: dict[str, Any],
    context: str,
    feature: str,
    errors: list[str],
    *,
    scope: dict[str, Any],
) -> None:
    review = item.get("physical_review")
    path = review.get("restoration_evidence") if isinstance(review, dict) else None
    artifact = _tier_artifact(path, item.get("evidence"), "feature_restoration", scope)
    archive_backed = _archive_backed_run({"run_id": scope.get("run_id")})
    if not artifact or (
        artifact.get("feature") != feature
        or artifact.get("restored") is not True
        or artifact.get("pre_state") is None
        or artifact.get("restored_state") != artifact.get("pre_state")
        or not _valid_restoration_capture(
            review.get("restoration_capture") if isinstance(review, dict) else None,
            item,
            scope,
            feature,
            artifact.get("pre_state"),
            require_change=archive_backed,
        )
    ):
        _error(errors, f"{context} requires scope-bound safe-restoration evidence")


def _valid_restoration_capture(
    capture: Any,
    item: dict[str, Any],
    scope: dict[str, Any],
    feature: str,
    restored_state: Any,
    *,
    require_change: bool = False,
) -> bool:
    require_source_graph = require_change or _archive_backed_run(
        {"run_id": scope.get("run_id")}
    )
    if not isinstance(capture, str) or capture not in item.get("evidence", []):
        return False
    rows = _capture_rows([capture])
    return bool(
        rows
        and _has_bound_capture(
            [capture, *item.get("evidence", [])],
            route=scope["route"],
            revision_id=scope["revision_id"],
            firmware_version=scope["firmware_version"],
            run_id=scope["run_id"],
            captured_at=scope["captured_at"],
            session_id=scope["session_id"],
            build_fingerprint=scope["build_fingerprint"],
            result_key=feature,
            capability=True,
            expected_verdict="ok",
        )
        and any(
            _valid_tier_capture_row(
                row,
                scope,
                feature,
                restored_state,
                "restoration",
                item.get("evidence"),
                require_source_graph=require_source_graph,
            )
            for row in rows
        )
        and (
            not require_change
            or any(
                _valid_tier_capture_row(
                    row,
                    scope,
                    feature,
                    row.get("requested_state"),
                    "transition",
                    item.get("evidence"),
                    require_source_graph=True,
                )
                and type(row.get("requested_state")) is type(restored_state)
                and row.get("requested_state") != restored_state
                for row in rows
            )
        )
    )


def _valid_tier_soak(item: dict[str, Any], scope: dict[str, Any]) -> bool:
    review = item.get("physical_review")
    path = review.get("soak_artifact") if isinstance(review, dict) else None
    if not isinstance(path, str) or path not in item.get("evidence", []):
        return False
    target = (qualification_context.ROOT / path).resolve()
    try:
        target.relative_to(qualification_context.ROOT)
        rows = [
            json.loads(line)
            for line in target.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except OSError, UnicodeError, ValueError, TypeError:
        return False
    if not rows or any(not isinstance(row, dict) for row in rows):
        return False
    summaries = [row for row in rows if row.get("event") == "segment_summary"]
    if len(summaries) != 1:
        return False
    summary = summaries[0]
    if not isinstance(summary, dict) or any(
        summary.get(key) != value for key, value in scope.items()
    ):
        return False
    samples = [row for row in rows if row.get("event") == "sample"]
    traces = [row for row in rows if row.get("event") == "trace_window"]
    try:
        started = datetime.fromisoformat(
            summary["segment_started_utc"].replace("Z", "+00:00")
        )
        ended = datetime.fromisoformat(
            summary["segment_ended_utc"].replace("Z", "+00:00")
        )
    except KeyError, AttributeError, ValueError:
        return False
    elapsed = [
        row.get("elapsed_seconds")
        for row in samples
        if type(row.get("elapsed_seconds")) in (int, float)
        and math.isfinite(row.get("elapsed_seconds"))
    ]
    elapsed.sort()
    gap = summary.get("allowed_gap_seconds")
    max_gap = summary.get("maximum_gap_seconds")
    measured = summary.get("measured_seconds")
    trace_times: list[datetime] = []
    for row in traces:
        try:
            trace_time = datetime.fromisoformat(
                row.get("utc", "").replace("Z", "+00:00")
            )
        except AttributeError, ValueError:
            return False
        if trace_time.tzinfo is None:
            return False
        trace_times.append(trace_time.astimezone(UTC))
    trace_times.sort()
    return bool(
        started.tzinfo is not None
        and ended.tzinfo is not None
        and type(gap) in (int, float)
        and 0 < gap <= 600
        and type(max_gap) in (int, float)
        and math.isfinite(max_gap)
        and max_gap <= gap
        and type(measured) in (int, float)
        and math.isfinite(measured)
        and measured >= 86400
        and len(samples) >= 289
        and type(summary.get("sample_count")) is int
        and len(samples) == summary.get("sample_count")
        and len(elapsed) == len(samples)
        and elapsed[0] <= 1
        and elapsed[-1] >= 86400
        and all(b - a <= gap for a, b in zip(elapsed, elapsed[1:], strict=False))
        and all(
            row.get("status_fresh") is True
            and isinstance(row.get("telemetry"), dict)
            and any(
                isinstance(value, dict) and value.get("verified") is True
                for value in row["telemetry"].values()
            )
            for row in samples
        )
        and len(traces) >= 24
        and type(summary.get("trace_count")) is int
        and len(traces) == summary.get("trace_count")
        and type(summary.get("minimum_samples")) is int
        and summary["minimum_samples"] >= 289
        and type(summary.get("minimum_traces")) is int
        and summary["minimum_traces"] >= 24
        and all(
            row.get("saved") is True
            and row.get("complete") is True
            and row.get("capture_id_present") is True
            and row.get("observed_route") == scope["route"]
            for row in traces
        )
        and len(trace_times) == len(traces)
        and trace_times[0] >= started.astimezone(UTC)
        and trace_times[-1] <= ended.astimezone(UTC)
        and trace_times[0] - started.astimezone(UTC) <= timedelta(seconds=4500)
        and ended.astimezone(UTC) - trace_times[-1] <= timedelta(seconds=4500)
        and all(
            b - a <= timedelta(seconds=4500)
            for a, b in zip(trace_times, trace_times[1:], strict=False)
        )
        and summary.get("outcome") == "pass"
        and summary.get("resumed") is False
        and summary.get("interrupted") is False
        and summary.get("uninterrupted") is True
        and ended.astimezone(UTC) - started.astimezone(UTC) >= timedelta(seconds=86400)
        and ended.astimezone(UTC) - started.astimezone(UTC) >= timedelta(seconds=86400)
        and type(summary.get("dropped_traces")) is int
        and summary["dropped_traces"] == 0
        and type(summary.get("clock_discontinuities")) is int
        and summary["clock_discontinuities"] == 0
        and not any(
            row.get("event")
            in {"sample_gap", "clock_discontinuity", "session_generation_change"}
            for row in rows
        )
    )
