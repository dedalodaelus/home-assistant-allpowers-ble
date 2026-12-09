"""Canonical uninterrupted-soak proof validation and normalization."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import math
from pathlib import Path
from typing import Any

from scripts.hil._qualification.context import resolve_root


def _finite_number(value: Any) -> int | float | None:
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    return value


def _valid_tier_soak(
    item: dict[str, Any], scope: dict[str, Any], repo_root: Path | None = None
) -> bool:
    review = item.get("physical_review")
    path = review.get("soak_artifact") if isinstance(review, dict) else None
    if not isinstance(path, str) or path not in item.get("evidence", []):
        return False
    root = resolve_root(repo_root)
    target = (root / path).resolve()
    try:
        target.relative_to(root)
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
    elapsed: list[int | float] = []
    for row in samples:
        value = row.get("elapsed_seconds")
        finite_value = _finite_number(value)
        if finite_value is None:
            return False
        elapsed.append(finite_value)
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
    gap_value = _finite_number(gap)
    maximum_gap = _finite_number(max_gap)
    measured_seconds = _finite_number(measured)
    if gap_value is None:
        return False
    if maximum_gap is None:
        return False
    if measured_seconds is None:
        return False
    return bool(
        started.tzinfo is not None
        and ended.tzinfo is not None
        and 0 < gap_value <= 600
        and math.isfinite(maximum_gap)
        and maximum_gap <= gap_value
        and math.isfinite(measured_seconds)
        and measured_seconds >= 86400
        and len(samples) >= 289
        and type(summary.get("sample_count")) is int
        and len(samples) == summary.get("sample_count")
        and len(elapsed) == len(samples)
        and elapsed[0] <= 1
        and elapsed[-1] >= 86400
        and all(b - a <= gap_value for a, b in zip(elapsed, elapsed[1:], strict=False))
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


def normalize_soak_evidence(
    scope: dict[str, Any],
    checkpoint: dict[str, Any],
    sample_rows: list[dict[str, Any]],
    trace_windows: list[dict[str, Any]],
    saved_traces: list[dict[str, Any]],
    *,
    allowed_gap_seconds: int = 600,
) -> list[dict[str, Any]]:
    """Normalize a completed runner checkpoint and its private soak files."""
    steps = checkpoint.get("steps")
    if (
        checkpoint.get("schema_version") != 2
        or checkpoint.get("scenario_id") != "soak_24h_observation"
        or not isinstance(steps, list)
        or len(steps) != 1
    ):
        raise ValueError("soak checkpoint must contain one uninterrupted segment")
    step = steps[0]
    if (
        not isinstance(step, dict)
        or step.get("step_id") != "soak_segment"
        or step.get("outcome") != "pass"
        or step.get("restart_discontinuity") is True
        or step.get("data_limit_hit") is True
        or step.get("dropped_traces") != 0
        or step.get("clock_discontinuities") != 0
    ):
        raise ValueError("soak checkpoint does not prove a clean passing segment")
    started = datetime.fromisoformat(step["segment_started_utc"].replace("Z", "+00:00"))
    ended = datetime.fromisoformat(step["ended_utc"].replace("Z", "+00:00"))
    if started.tzinfo is None or ended.tzinfo is None:
        raise ValueError("soak checkpoint timestamps must include a timezone")
    duration = (ended.astimezone(UTC) - started.astimezone(UTC)).total_seconds()
    samples = [row for row in sample_rows if row.get("event") == "sample"]
    windows = [row for row in trace_windows if row.get("event") == "trace_window"]
    elapsed_values = [row.get("elapsed_seconds") for row in samples]
    elapsed: list[int | float] = []
    for value in elapsed_values:
        finite_value = _finite_number(value)
        if finite_value is None:
            raise ValueError("soak checkpoint contains an invalid elapsed timestamp")
        elapsed.append(finite_value)
    if (
        duration < 86400
        or step.get("measured_seconds", 0) < 86400
        or step.get("sample_count") != len(samples)
        or step.get("trace_count") != len(windows)
        or len(samples) < 289
        or len(windows) < 24
        or any(
            row.get("event")
            in {
                "process_restart_gap",
                "session_generation_change",
                "clock_discontinuity",
                "trace_window_dropped",
            }
            for row in [*sample_rows, *trace_windows]
        )
        or any(
            later - earlier > allowed_gap_seconds
            for earlier, later in zip(elapsed, elapsed[1:], strict=False)
        )
        or len(saved_traces) != len(windows)
        or any(
            row.get("saved") is not True
            or row.get("complete") is not True
            or row.get("capture_id_present") is not True
            or row.get("observed_route") != scope["route"]
            for row in windows
        )
        or any(
            trace.get("complete") is not True
            or trace.get("observed_route") != scope["route"]
            or not isinstance(trace.get("capture_id"), str)
            or not trace["capture_id"]
            for trace in saved_traces
        )
    ):
        raise ValueError("runner files do not substantiate the passing soak checkpoint")
    scoped_samples = []
    for row in samples:
        if (
            row.get("status_fresh") is not True
            or not isinstance(row.get("telemetry"), dict)
            or not any(
                isinstance(value, dict) and value.get("verified") is True
                for value in row["telemetry"].values()
            )
        ):
            raise ValueError("soak contains a stale or unverified telemetry sample")
        scoped_samples.append({**scope, **row})
    scoped_windows = [{**scope, **window} for window in windows]
    summary = {
        **scope,
        "event": "segment_summary",
        "segment_started_utc": started.isoformat(),
        "segment_ended_utc": ended.isoformat(),
        "measured_seconds": duration,
        "sample_count": len(scoped_samples),
        "minimum_samples": 289,
        "trace_count": len(scoped_windows),
        "minimum_traces": 24,
        "maximum_gap_seconds": step.get("maximum_gap_seconds"),
        "allowed_gap_seconds": allowed_gap_seconds,
        "dropped_traces": 0,
        "clock_discontinuities": 0,
        "outcome": "pass",
        "resumed": False,
        "interrupted": False,
        "uninterrupted": True,
    }
    return [summary, *scoped_samples, *scoped_windows]
