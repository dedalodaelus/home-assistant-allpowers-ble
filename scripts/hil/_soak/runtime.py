"""Soak deadlines, completion, and trace-window state transitions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ..api import HAAPIError
from ..interaction import present
from ..suite_runtime import SuiteServices
from .completion import complete_soak_segment_if_ready
from .recording import SoakRecorder


def _finish_soak_trace_window(
    recorder: SoakRecorder,
    trace: dict[str, Any] | None,
    trace_ok: bool,
    trace_reason: str,
    checkpoint: Any,
) -> None:
    if not trace_ok:
        recorder.dropped_traces += 1
        if recorder.active_segment is not None:
            recorder.active_segment["dropped_traces"] = recorder.dropped_traces
        recorder.end_segment(trace_reason)
        return
    if trace is None:
        raise HAAPIError("Validated soak trace is unavailable")
    if recorder.active_segment is None:
        raise HAAPIError("Soak segment state is unavailable")
    recorder.trace_count += 1
    recorder.active_segment["trace_count"] = recorder.trace_count
    observed_route = trace["observed_route"]
    if recorder.active_segment["route"] == "unverified":
        recorder.active_segment["route"] = observed_route
    elif recorder.active_segment["route"] != observed_route:
        recorder.active_segment["route"] = "mixed"
    recorder.active_segment["route_verified"] = True
    checkpoint()


def _wait_for_next_soak_event(
    recorder: SoakRecorder,
    parameters: dict[str, Any],
    is_short: bool,
    runtime_deadline: float | None,
    next_sample: float,
    next_trace: float,
    services: SuiteServices,
    checkpoint: Any,
) -> bool:
    next_event = next_sample
    if recorder.active_segment is not None:
        next_event = min(next_event, next_trace)
        if recorder.segment_started is None:
            raise HAAPIError("Soak segment start time is unavailable")
        duration_deadline = recorder.segment_started + parameters["duration_seconds"]
        if services.monotonic() < duration_deadline:
            next_event = min(next_event, duration_deadline)
    if is_short and runtime_deadline is not None:
        next_event = min(next_event, runtime_deadline)
    delay = max(0.1, next_event - services.monotonic())
    try:
        services.sleep(delay)
    except KeyboardInterrupt as ex:
        if recorder.active_segment is not None:
            if recorder.segment_started is None:
                raise HAAPIError("Soak segment start time is unavailable") from ex
            recorder.active_segment["outcome"] = "inconclusive"
            recorder.active_segment["reason"] = "operator interrupted soak sampling"
            recorder.active_segment["measured_seconds"] = round(
                services.monotonic() - recorder.segment_started, 3
            )
        checkpoint()
        present("Soak interrupted; private checkpoint saved")
        return True
    return False


def _record_soak_restart_gap(
    recorder: SoakRecorder,
    resume_state: dict[str, Any] | None,
    services: SuiteServices,
) -> bool:
    if resume_state is None:
        return True
    restart_utc = services.datetime.now(UTC)
    return recorder.append_record(
        {
            "event": "process_restart_gap",
            "utc": restart_utc.isoformat(),
            "gap_seconds": None,
            "reason": "process restart makes the unobserved interval unknowable",
        }
    )


def _check_soak_completion(
    recorder: SoakRecorder,
    now: float,
    previous_sample_monotonic: float | None,
    parameters: dict[str, Any],
    is_short: bool,
    trace_required: int,
    services: SuiteServices,
    checkpoint: Any,
    label: str,
) -> tuple[bool, int | None]:
    if recorder.data_limit_hit:
        return True, None
    completion = complete_soak_segment_if_ready(
        recorder,
        now=now,
        previous_sample_monotonic=previous_sample_monotonic,
        parameters=parameters,
        is_short=is_short,
        trace_required=trace_required,
        services=services,
        checkpoint=checkpoint,
        label=label,
    )
    return (completion is not None, completion)


def _record_soak_discontinuities(
    recorder: SoakRecorder,
    gap: float | None,
    previous_sample_utc: datetime | None,
    utc_now: datetime,
    max_gap_seconds: float,
) -> bool:
    overlong_gap = gap is not None and gap > max_gap_seconds
    if overlong_gap and gap is not None:
        recorder.maximum_gap = max(recorder.maximum_gap, gap)
        recorder.append_record(
            {
                "event": "sample_gap",
                "utc": utc_now.isoformat(),
                "gap_seconds": round(gap, 3),
                "reason": "maximum allowed sample gap exceeded",
            }
        )
        if recorder.active_segment is not None:
            recorder.active_segment["maximum_gap_seconds"] = round(
                recorder.maximum_gap, 3
            )
        recorder.end_segment("maximum sample gap exceeded")
    if gap is not None and previous_sample_utc is not None:
        wall_gap = (utc_now - previous_sample_utc).total_seconds()
        if abs(wall_gap - gap) > 5:
            recorder.clock_discontinuities += 1
            recorder.append_record(
                {
                    "event": "clock_discontinuity",
                    "utc": utc_now.isoformat(),
                    "monotonic_gap_seconds": round(gap, 3),
                    "wall_gap_seconds": round(wall_gap, 3),
                }
            )
            if recorder.active_segment is not None:
                recorder.active_segment["clock_discontinuities"] = (
                    recorder.clock_discontinuities
                )
            recorder.end_segment("system clock discontinuity observed")
    return overlong_gap
