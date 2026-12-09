"""Guided HIL soak scenario execution."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .api import HAAPIError, HAClient
from .discovery import Device
from .interaction import present
from .suite_runtime import SuiteServices
from .storage import run_root
from ._soak.recording import SoakRecorder
from ._soak.trace import _run_soak_trace_window
from ._soak.samples import (
    _end_unhealthy_soak_sample,
    _record_healthy_soak_sample,
    _read_soak_sample,
    _stop_short_soak_at_deadline,
)
from ._soak.runtime import (
    _check_soak_completion,
    _finish_soak_trace_window,
    _record_soak_discontinuities,
    _record_soak_restart_gap,
    _wait_for_next_soak_event,
)


def _execute_soak_suite(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
    services: SuiteServices,
    resume_state: dict[str, Any] | None = None,
) -> int:
    """Collect capped, read-only stability evidence for one declared duration."""
    from ._soak.preparation import prepare_soak, soak_timing

    preparation = prepare_soak(
        api, args, device, output_dir, run_id, services, resume_state
    )
    if preparation is None:
        return 2
    is_short = preparation.is_short
    label = preparation.label
    scenario = preparation.scenario
    parameters = preparation.parameters
    entry_id = preparation.entry_id
    steps = preparation.steps
    checkpoint = preparation.checkpoint
    sample_file_index = preparation.sample_file_index
    segment_number = preparation.segment_number
    baseline = preparation.baseline

    run_started = services.monotonic()
    recorder = SoakRecorder(
        args=args,
        parameters=parameters,
        output_dir=output_dir,
        is_short=is_short,
        segment_number=segment_number,
        steps=steps,
        checkpoint=checkpoint,
        baseline=baseline,
        device=device,
        sample_file_index=sample_file_index,
    )
    previous_sample_monotonic: float | None = None
    previous_sample_utc: datetime | None = None
    trace_required, runtime_deadline = soak_timing(run_started, parameters, is_short)

    if not _record_soak_restart_gap(recorder, resume_state, services):
        present("Soak storage cap reached before resume")
        return 2

    next_sample = run_started
    next_trace = run_started
    last_generation = baseline["session_generation"]
    if type(last_generation) is not int:
        raise HAAPIError("Soak baseline session generation is unavailable")
    trace_index = sum(step.get("trace_count", 0) for step in steps)
    while True:
        now = services.monotonic()
        if _stop_short_soak_at_deadline(
            recorder,
            now,
            runtime_deadline,
            is_short,
            services,
            steps,
            baseline,
            device,
            args,
            checkpoint,
        ):
            return 2
        utc_now = services.datetime.now(UTC)
        if now >= next_sample:
            gap = (
                now - previous_sample_monotonic
                if previous_sample_monotonic is not None
                else None
            )
            capabilities, snapshot = _read_soak_sample(api, services, entry_id, device)
            _record_soak_discontinuities(
                recorder,
                gap,
                previous_sample_utc,
                utc_now,
                parameters["max_gap_seconds"],
            )
            if not _end_unhealthy_soak_sample(
                recorder, services, capabilities, snapshot, utc_now, gap
            ):
                assert capabilities is not None
                (
                    sample_saved,
                    last_generation,
                    gap,
                    previous_sample_monotonic,
                    next_trace,
                ) = _record_healthy_soak_sample(
                    recorder,
                    capabilities,
                    snapshot,
                    now,
                    utc_now,
                    gap,
                    previous_sample_monotonic,
                    previous_sample_utc,
                    last_generation,
                    next_trace,
                    is_short,
                    parameters,
                    checkpoint,
                )
                if not sample_saved:
                    break
            next_sample = now + parameters["sample_interval_seconds"]
            previous_sample_monotonic = now
            previous_sample_utc = utc_now

        now = services.monotonic()
        if recorder.segment_started is not None and now >= next_trace:
            if recorder.active_segment is None:
                raise HAAPIError("Soak segment state is unavailable")
            trace, trace_ok, trace_reason, trace_index, interrupted = (
                _run_soak_trace_window(
                    api,
                    args,
                    services,
                    recorder,
                    entry_id,
                    run_id,
                    scenario.id,
                    output_dir,
                    parameters,
                    is_short,
                    trace_index,
                    checkpoint,
                )
            )
            if interrupted:
                return 2
            _finish_soak_trace_window(
                recorder, trace, trace_ok, trace_reason, checkpoint
            )
            next_trace = services.monotonic() + parameters["trace_interval_seconds"]

        now = services.monotonic()
        should_stop, completion = _check_soak_completion(
            recorder,
            now,
            previous_sample_monotonic,
            parameters,
            is_short,
            trace_required,
            services,
            checkpoint,
            label,
        )
        if should_stop and completion is not None:
            return completion
        if should_stop:
            break

        if _wait_for_next_soak_event(
            recorder,
            parameters,
            is_short,
            runtime_deadline,
            next_sample,
            next_trace,
            services,
            checkpoint,
        ):
            return 2

    if recorder.active_segment is not None:
        recorder.active_segment["outcome"] = "inconclusive"
        recorder.active_segment["reason"] = "per-run evidence byte cap reached"
        recorder.active_segment["data_limit_hit"] = recorder.data_limit_hit
    checkpoint()
    present(
        f"{label} stopped inconclusive; private checkpoint saved to:",
        run_root(output_dir),
    )
    return 2
