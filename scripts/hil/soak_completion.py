"""Finalize a soak segment once its declared evidence window is complete."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from typing import Any

from .interaction import present
from .soak_recording import SoakRecorder
from .suite_runtime import SuiteServices


def complete_soak_segment_if_ready(
    recorder: SoakRecorder,
    *,
    now: float,
    previous_sample_monotonic: float | None,
    parameters: dict[str, Any],
    is_short: bool,
    trace_required: int,
    services: SuiteServices,
    checkpoint: Callable[[], None],
    label: str,
) -> int | None:
    """Record the final verdict when duration and sample requirements hold."""
    if (
        recorder.active_segment is not None
        and recorder.segment_started is not None
        and now - recorder.segment_started >= parameters["duration_seconds"]
        and previous_sample_monotonic is not None
        and previous_sample_monotonic - recorder.segment_started
        >= parameters["duration_seconds"]
        and (
            not is_short
            or (
                recorder.sample_count >= parameters["minimum_samples"]
                and recorder.trace_count >= trace_required
            )
        )
    ):
        verdict = (
            services.short_stability_verdict if is_short else services.soak_verdict
        )
        outcome = verdict(
            measured_seconds=previous_sample_monotonic - recorder.segment_started,
            **(
                {"required_seconds": parameters["duration_seconds"]} if is_short else {}
            ),
            **{
                "sample_count": recorder.sample_count,
                "minimum_samples": parameters["minimum_samples"],
                "maximum_gap_seconds": recorder.maximum_gap,
                "allowed_gap_seconds": parameters["max_gap_seconds"],
                "trace_count": recorder.trace_count,
                "minimum_traces": trace_required,
                "dropped_traces": recorder.dropped_traces,
                **(
                    {"route_consistent": recorder.active_segment["route"] != "mixed"}
                    if is_short
                    else {}
                ),
            },
        )
        recorder.active_segment["measured_seconds"] = round(
            previous_sample_monotonic - recorder.segment_started, 3
        )
        recorder.active_segment["outcome"] = outcome
        recorder.active_segment["trace_complete"] = (
            recorder.trace_count >= trace_required
        )
        recorder.active_segment["ended_utc"] = services.datetime.now(UTC).isoformat()
        checkpoint()
        present(f"{label} result:", outcome)
        return 0 if outcome == "pass" else 2
    return None
