"""Guided HIL soak scenario execution."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import stat
from typing import Any

from .api import HAAPIError, HAClient
from .discovery import Device
from .interaction import present
from .suite_runtime import SuiteServices
from .storage import run_root
from ._soak.recording import SoakRecorder, private_run_size as _private_run_size  # noqa: F401
from ._soak.completion import complete_soak_segment_if_ready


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

    if resume_state is not None:
        restart_utc = services.datetime.now(UTC)
        if not recorder.append_record(
            {
                "event": "process_restart_gap",
                "utc": restart_utc.isoformat(),
                "gap_seconds": None,
                "reason": "process restart makes the unobserved interval unknowable",
            }
        ):
            present("Soak storage cap reached before resume")
            return 2

    next_sample = run_started
    next_trace = run_started
    last_generation = baseline["session_generation"]
    trace_index = sum(step.get("trace_count", 0) for step in steps)
    while True:
        now = services.monotonic()
        if is_short and runtime_deadline is not None and now >= runtime_deadline:
            if recorder.active_segment is not None:
                recorder.active_segment["measured_seconds"] = round(
                    now
                    - (
                        recorder.segment_started
                        if recorder.segment_started is not None
                        else now
                    ),
                    3,
                )
                recorder.active_segment["outcome"] = "inconclusive"
                recorder.active_segment["reason"] = (
                    "short observation time budget exhausted"
                )
                recorder.active_segment["ended_utc"] = services.datetime.now(
                    UTC
                ).isoformat()
            else:
                steps.append(
                    {
                        "step_id": "soak_segment",
                        "segment": recorder.segment_number,
                        "outcome": "inconclusive",
                        "reason": "short observation time budget exhausted",
                        "measured_seconds": 0.0,
                        "sample_count": 0,
                        "fresh_status_sample_count": 0,
                        "trace_count": 0,
                        "maximum_gap_seconds": 0.0,
                        "dropped_traces": 0,
                        "clock_discontinuities": 0,
                        "status_notification_marker_available": False,
                        "status_notifications_observed": None,
                        "route_verified": False,
                        "trace_complete": False,
                        "route": "unverified",
                        "station_model": baseline.get("model"),
                        "station_hardware_revision": device.hardware,
                        "station_firmware_revision": device.firmware,
                        "operator_mode": (
                            "non_interactive"
                            if getattr(args, "non_interactive", False)
                            else "interactive"
                        ),
                    }
                )
            checkpoint()
            present("Short stability stopped inconclusive: time budget exhausted")
            return 2
        utc_now = services.datetime.now(UTC)
        if now >= next_sample:
            gap = (
                now - previous_sample_monotonic
                if previous_sample_monotonic is not None
                else None
            )
            clock_jump = False
            if gap is not None and previous_sample_utc is not None:
                wall_gap = (utc_now - previous_sample_utc).total_seconds()
                clock_jump = abs(wall_gap - gap) > 5
            try:
                capabilities = api.hil_capabilities(entry_id)
                snapshot = services.read_only_sample(api, device)
            except HAAPIError:
                capabilities = None
                snapshot = {}
            disconnect_observed = bool(
                capabilities is not None
                and capabilities.get("verified") is True
                and capabilities.get("connected") is False
            )
            healthy = bool(
                capabilities is not None
                and capabilities["verified"] is True
                and not capabilities["identity_conflicted"]
                and capabilities["connected"] is True
                and capabilities["status_fresh"] is True
                and type(capabilities["session_generation"]) is int
                and services.has_verified_telemetry(snapshot)
            )
            overlong_gap = gap is not None and gap > parameters["max_gap_seconds"]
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
            if clock_jump:
                recorder.clock_discontinuities += 1
                recorder.append_record(
                    {
                        "event": "clock_discontinuity",
                        "utc": utc_now.isoformat(),
                        "monotonic_gap_seconds": round(gap or 0, 3),
                        "wall_gap_seconds": round(wall_gap, 3),
                    }
                )
                if recorder.active_segment is not None:
                    recorder.active_segment["clock_discontinuities"] = (
                        recorder.clock_discontinuities
                    )
                recorder.end_segment("system clock discontinuity observed")
            if (
                not healthy
                or capabilities is None
                or type(capabilities["session_generation"]) is not int
            ):
                recorder.append_record(
                    {
                        "event": "sample_gap",
                        "utc": utc_now.isoformat(),
                        "gap_seconds": round(gap, 3) if gap is not None else None,
                        "reason": (
                            "BLE/runtime disconnect observed; physical cause unknown"
                            if disconnect_observed
                            else "runtime disconnected, unverified or stale"
                        ),
                        "session_generation": (
                            capabilities.get("session_generation")
                            if capabilities is not None
                            else None
                        ),
                    }
                )
                if disconnect_observed and recorder.active_segment is not None:
                    recorder.active_segment["disconnect_observed"] = True
                recorder.end_segment(
                    "BLE/runtime disconnect observed; physical cause unknown"
                    if disconnect_observed
                    else "fresh connected status or verified telemetry unavailable"
                )
            else:
                generation = capabilities["session_generation"]
                if is_short and overlong_gap:
                    gap = None
                    previous_sample_monotonic = None
                    previous_sample_utc = None
                if recorder.segment_started is None:
                    recorder.begin_segment(now, utc_now)
                if recorder.active_segment is None:
                    raise HAAPIError("Soak segment state is unavailable")
                if recorder.segment_started is None:
                    raise HAAPIError("Soak segment start time is unavailable")
                if (
                    previous_sample_monotonic is not None
                    and gap is not None
                    and gap > parameters["sample_interval_seconds"] + 30
                ):
                    recorder.append_record(
                        {
                            "event": "sampling_delay",
                            "utc": utc_now.isoformat(),
                            "gap_seconds": round(gap, 3),
                        }
                    )
                generation_changed = generation != last_generation
                if generation_changed:
                    recorder.append_record(
                        {
                            "event": "session_generation_change",
                            "utc": utc_now.isoformat(),
                            "previous_generation": last_generation,
                            "session_generation": generation,
                        }
                    )
                    if is_short:
                        recorder.end_segment("GATT session generation changed")
                        recorder.begin_segment(now, utc_now)
                        gap = None
                        previous_sample_monotonic = None
                        previous_sample_utc = None
                        next_trace = now
                notification_count = capabilities.get("status_notification_count")
                notification_count_valid = (
                    type(notification_count) is int
                    and 0 <= notification_count <= 1_000_000_000
                )
                if is_short:
                    same_notification_session = (
                        recorder.last_status_notification_generation == generation
                    )
                    counter_went_backwards = bool(
                        type(notification_count) is int
                        and notification_count_valid
                        and same_notification_session
                        and type(recorder.last_status_notification_count) is int
                        and type(recorder.last_status_notification_count) is int
                        and notification_count < recorder.last_status_notification_count
                    )
                    marker_available = (
                        notification_count_valid and not counter_went_backwards
                    )
                    notification_delta = None
                    if (
                        type(notification_count) is int
                        and notification_count_valid
                        and marker_available
                        and same_notification_session
                        and type(recorder.last_status_notification_count) is int
                    ):
                        notification_delta = (
                            notification_count - recorder.last_status_notification_count
                        )
                    if (
                        "status_notification_marker_available"
                        not in recorder.active_segment
                    ):
                        recorder.active_segment[
                            "status_notification_marker_available"
                        ] = marker_available
                        recorder.active_segment["status_notifications_observed"] = (
                            notification_delta
                            if marker_available and notification_delta is not None
                            else 0
                            if marker_available
                            else None
                        )
                    elif not marker_available:
                        recorder.active_segment[
                            "status_notification_marker_available"
                        ] = False
                        recorder.active_segment["status_notifications_observed"] = None
                    elif (
                        recorder.active_segment["status_notification_marker_available"]
                        and notification_delta is not None
                    ):
                        recorder.active_segment["status_notifications_observed"] += (
                            notification_delta
                        )
                    recorder.last_status_notification_count = (
                        notification_count
                        if type(notification_count) is int and notification_count_valid
                        else None
                    )
                    recorder.last_status_notification_generation = generation
                last_generation = generation
                recorder.sample_count += 1
                if gap is not None:
                    recorder.maximum_gap = max(recorder.maximum_gap, gap)
                row = {
                    "event": "sample",
                    "utc": utc_now.isoformat(),
                    "elapsed_seconds": round(now - recorder.segment_started, 3),
                    "session_generation": generation,
                    "model": capabilities["model"],
                    "profile": capabilities["profile"],
                    "status_fresh": capabilities["status_fresh"],
                    "settings_fresh": capabilities["settings_fresh"],
                    "telemetry": snapshot,
                }
                if is_short:
                    row.update(
                        {
                            "status_notification_marker_available": marker_available,
                            "status_notification_count": (
                                notification_count
                                if type(notification_count) is int
                                and notification_count_valid
                                else None
                            ),
                            "status_notifications_since_previous_poll": (
                                notification_delta
                            ),
                        }
                    )
                if not recorder.append_record(row):
                    break
                recorder.active_segment["sample_count"] = recorder.sample_count
                recorder.active_segment["fresh_status_sample_count"] = (
                    recorder.sample_count
                )
                recorder.active_segment["measured_seconds"] = round(
                    now - recorder.segment_started, 3
                )
                recorder.active_segment["maximum_gap_seconds"] = round(
                    recorder.maximum_gap, 3
                )
                recorder.active_segment["last_sample_utc"] = utc_now.isoformat()
                recorder.active_segment["last_session_generation"] = capabilities[
                    "session_generation"
                ]
                checkpoint()
            next_sample = now + parameters["sample_interval_seconds"]
            previous_sample_monotonic = now
            previous_sample_utc = utc_now

        now = services.monotonic()
        if recorder.segment_started is not None and now >= next_trace:
            if recorder.active_segment is None:
                raise HAAPIError("Soak segment state is unavailable")
            trace_ok = False
            trace_reason = "trace start or finalization failed"
            capture_id: str | None = None
            trace: dict[str, Any] | None = None
            try:
                start = api.websocket(
                    [
                        {
                            "type": "allpowers_ble/hil/start",
                            "entry_id": entry_id,
                            "run_id": run_id,
                            "scenario_id": scenario.id,
                            "requested_route": args.route,
                        }
                    ]
                )[0]
                if (
                    isinstance(start, dict)
                    and start.get("schema_version") == 2
                    and isinstance(start.get("capture_id"), str)
                    and type(start.get("ttl_seconds")) is int
                    and start["ttl_seconds"] >= parameters["trace_window_seconds"]
                ):
                    capture_id = start["capture_id"]
                    try:
                        services.sleep(parameters["trace_window_seconds"])
                    finally:
                        try:
                            trace = api.websocket(
                                [
                                    {
                                        "type": "allpowers_ble/hil/stop",
                                        "entry_id": entry_id,
                                        "capture_id": capture_id,
                                    }
                                ]
                            )[0]
                        except HAAPIError:
                            trace = api.websocket(
                                [
                                    {
                                        "type": "allpowers_ble/hil/fetch",
                                        "entry_id": entry_id,
                                        "capture_id": capture_id,
                                    }
                                ]
                            )[0]
                    services.validate_trace_result(
                        trace,
                        run_id=run_id,
                        scenario_id=scenario.id,
                        capture_id=capture_id,
                        requested_route=args.route,
                        expected_version=2,
                    )
                    if not isinstance(trace, dict):
                        raise HAAPIError("Validated soak trace is not an object")
                    trace_ok = bool(
                        trace["complete"] is True
                        and services.route_matches_request(
                            args.route, trace["observed_route"]
                        )
                    )
                    trace_reason = (
                        "trace complete" if trace_ok else "route or trace incomplete"
                    )
                    encoded_size = len(
                        json.dumps(trace, sort_keys=True, ensure_ascii=True).encode()
                    )
                    if (
                        trace_ok
                        and _private_run_size(output_dir) + encoded_size + 4096
                        <= parameters["max_bytes"]
                    ):
                        trace_index += 1
                        prefix = "stability" if is_short else "soak"
                        trace_name = f"{prefix}_trace_{trace_index:03d}"
                        trace_parent = output_dir / "traces"
                        if trace_parent.is_symlink():
                            raise HAAPIError(
                                "Private trace directory must not be a symlink"
                            )
                        trace_parent.mkdir(mode=0o700, exist_ok=True)
                        if (
                            trace_parent.is_symlink()
                            or stat.S_IMODE(trace_parent.stat().st_mode) & 0o077
                        ):
                            raise HAAPIError("Soak trace directory is not private")
                        trace_dir = trace_parent / trace_name
                        trace_dir.mkdir(mode=0o700, exist_ok=False)
                        services.save_private_trace(trace_dir, trace)
                        recorder.active_segment["last_trace"] = f"traces/{trace_name}"
                    elif trace_ok:
                        recorder.data_limit_hit = True
                        trace_ok = False
                        trace_reason = "per-run storage cap reached before trace save"
                    recorder.append_record(
                        {
                            "event": "trace_window",
                            "utc": services.datetime.now(UTC).isoformat(),
                            "capture_id_present": capture_id is not None,
                            "observed_route": trace.get("observed_route")
                            if isinstance(trace, dict)
                            else None,
                            "complete": trace.get("complete") is True
                            if isinstance(trace, dict)
                            else False,
                            "dropped_events": trace.get("dropped_events")
                            if isinstance(trace, dict)
                            else None,
                            "dropped_frames": trace.get("dropped_frames")
                            if isinstance(trace, dict)
                            else None,
                            "expired": trace.get("expired")
                            if isinstance(trace, dict)
                            else None,
                            "saved": trace_ok,
                            "reason": trace_reason,
                        }
                    )
            except KeyboardInterrupt:
                if recorder.active_segment is not None:
                    recorder.active_segment["outcome"] = "inconclusive"
                    recorder.active_segment["reason"] = (
                        "soak interrupted during trace window"
                    )
                    checkpoint()
                present("Soak interrupted; private checkpoint saved")
                return 2
            except HAAPIError, OSError:
                recorder.append_record(
                    {
                        "event": "trace_window_dropped",
                        "utc": services.datetime.now(UTC).isoformat(),
                        "reason": "trace could not be validated or saved",
                    }
                )
            if not trace_ok:
                recorder.dropped_traces += 1
                if recorder.active_segment is not None:
                    recorder.active_segment["dropped_traces"] = recorder.dropped_traces
                recorder.end_segment(trace_reason)
            else:
                if trace is None:
                    raise HAAPIError("Validated soak trace is unavailable")
                recorder.trace_count += 1
                recorder.active_segment["trace_count"] = recorder.trace_count
                observed_route = trace["observed_route"]
                if recorder.active_segment["route"] == "unverified":
                    recorder.active_segment["route"] = observed_route
                elif recorder.active_segment["route"] != observed_route:
                    recorder.active_segment["route"] = "mixed"
                recorder.active_segment["route_verified"] = True
                checkpoint()
            next_trace = services.monotonic() + parameters["trace_interval_seconds"]

        now = services.monotonic()
        if recorder.data_limit_hit:
            break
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
        if completion is not None:
            return completion

        next_event = next_sample
        if recorder.active_segment is not None:
            next_event = min(next_event, next_trace)
            duration_deadline = (
                recorder.segment_started + parameters["duration_seconds"]
            )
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
