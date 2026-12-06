"""Guided HIL soak scenario execution."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import stat
from typing import Any

from .api import HAAPIError, HAClient
from .discovery import Device
from .interaction import present
from .suite_runtime import SuiteServices
from .storage import run_root

SHORT_STABILITY_RUNTIME_MARGIN_SECONDS = 600


def _private_run_size(run_dir: Path) -> int:
    """Measure regular private files without following symlinks."""
    total = 0
    for root, directories, files in os.walk(run_dir, followlinks=False):
        root_path = Path(root)
        if root_path.is_symlink():
            raise HAAPIError("Run output must not contain symlinks")
        for name in directories:
            if (root_path / name).is_symlink():
                raise HAAPIError("Run output must not contain symlinks")
        for name in files:
            path = root_path / name
            metadata = path.lstat()
            if not stat.S_ISREG(metadata.st_mode):
                raise HAAPIError("Run output contains a non-regular file")
            total += metadata.st_size
    return total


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
    is_short = getattr(args, "suite", "soak-24h") == "stability-short"
    scenario_id = "short_stability_observation" if is_short else "soak_24h_observation"
    label = "Short stability" if is_short else "Soak"
    scenario = next(
        item for item in services.load_scenarios() if item.id == scenario_id
    )
    parameters = scenario.parameters
    entry_id = device.config_entry_id
    fingerprint = services.device_fingerprint(run_id, device, api.origin, args.route)
    steps = (
        [dict(step) for step in resume_state["steps"]]
        if resume_state is not None
        else []
    )

    def checkpoint() -> None:
        services.write_scenario_progress(
            output_dir, run_id, scenario.id, fingerprint, steps
        )

    if entry_id is None or device.entry_state != "loaded":
        steps.append(
            {
                "step_id": "soak_segment",
                "segment": len(steps) + 1,
                "outcome": "not_applicable",
                "reason": "a loaded integration entry is required",
            }
        )
        checkpoint()
        return 2

    if resume_state is not None:
        if not steps or any(step.get("step_id") != "soak_segment" for step in steps):
            raise HAAPIError("Soak checkpoint contains unknown steps")
        if any(step.get("outcome") == "pass" for step in steps):
            raise HAAPIError(f"A completed {label.lower()} run cannot be resumed")
        if any(
            type(step.get("segment")) is not int
            or step["segment"] < 1
            or type(step.get("trace_count", 0)) is not int
            or step.get("trace_count", 0) < 0
            or type(step.get("sample_file_index", 1)) is not int
            or step.get("sample_file_index", 1) < 1
            or step.get("data_limit_hit") is True
            for step in steps
        ):
            raise HAAPIError("Soak checkpoint state cannot be resumed safely")
        if steps:
            steps[-1]["outcome"] = "inconclusive"
            steps[-1]["restart_discontinuity"] = True
            steps[-1]["reason"] = "process restart leaves an unobserved time gap"
            checkpoint()

    sample_file_index = 1
    if steps:
        stored_index = steps[-1].get("sample_file_index", 1)
        if type(stored_index) is not int or stored_index < 1:
            raise HAAPIError("Soak checkpoint sample rotation state is invalid")
        sample_file_index = stored_index
    segment_number = 1 + max((int(step.get("segment", 0)) for step in steps), default=0)
    try:
        baseline = api.hil_capabilities(entry_id)
    except HAAPIError:
        present(f"Cannot verify device status; {label.lower()} not started")
        return 2

    if not is_short:
        settings_options = baseline.get("settings_options")
        if settings_options is None:
            present("Cannot verify settings keepalive; soak not started")
            return 2
        if not baseline["capabilities"]["write_settings_keepalive"]:
            present(
                "Settings keepalive is not supported for this device; soak not started"
            )
            return 2

    while (
        not is_short
        and settings_options is not None
        and not settings_options["keepalive_enabled"]
    ):
        interval = settings_options["keepalive_interval_seconds"]
        stale_timeout = settings_options["stale_timeout_seconds"]
        present(
            "Settings keepalive is disabled. The soak may be interrupted if the "
            "station powers off."
        )
        present(
            "Enable it in Home Assistant: Settings → Devices & services → "
            "Integrations → ALLPOWERS BLE → Configure → Advanced timing → "
            "Enable settings keepalive."
        )
        present(
            f"Current interval: {interval:g}s; settings-stale timeout: "
            f"{stale_timeout:g}s. Keep the interval below the timeout; shorter "
            "intervals increase BLE traffic."
        )
        if getattr(args, "allow_keepalive_disabled", False):
            present(
                "Proceeding with keepalive disabled by explicit override; a "
                "station cutoff can interrupt this soak."
            )
            break
        if args.non_interactive:
            present("Activate keepalive, then run soak-24h again.")
            return 2
        try:
            services.prompt(
                "After enabling settings keepalive in Home Assistant, press Enter to check again: ",
                choices=("",),
                default="",
            )
        except KeyboardInterrupt, EOFError:
            present("Soak not started; settings keepalive is still unverified.")
            return 2
        try:
            baseline = api.hil_capabilities(entry_id)
        except HAAPIError:
            present("Cannot verify settings keepalive; soak not started")
            return 2
        settings_options = baseline.get("settings_options")
        if settings_options is None:
            present("Cannot verify settings keepalive; soak not started")
            return 2
        if not baseline["capabilities"]["write_settings_keepalive"]:
            present(
                "Settings keepalive is not supported for this device; soak not started"
            )
            return 2

    if (
        baseline["verified"] is not True
        or baseline["identity_conflicted"]
        or baseline["connected"] is not True
        or baseline["status_fresh"] is not True
        or type(baseline["session_generation"]) is not int
    ):
        steps.append(
            {
                "step_id": "soak_segment",
                "segment": segment_number,
                "outcome": "inconclusive",
                "reason": "verified fresh connected baseline unavailable",
                "restart_discontinuity": resume_state is not None,
            }
        )
        checkpoint()
        return 2

    run_started = services.monotonic()
    segment_started: float | None = None
    previous_sample_monotonic: float | None = None
    previous_sample_utc: datetime | None = None
    sample_count = 0
    trace_count = 0
    maximum_gap = 0.0
    dropped_traces = 0
    clock_discontinuities = 0
    data_limit_hit = False
    active_segment: dict[str, Any] | None = None
    last_status_notification_count: int | None = baseline.get(
        "status_notification_count"
    )
    last_status_notification_generation: int | None = baseline["session_generation"]
    trace_required = (
        parameters["duration_seconds"] // parameters["trace_interval_seconds"]
    )
    runtime_deadline = (
        run_started
        + parameters["duration_seconds"]
        + SHORT_STABILITY_RUNTIME_MARGIN_SECONDS
        if is_short
        else None
    )

    def begin_segment(now: float, utc_now: datetime) -> None:
        nonlocal segment_started, sample_count, trace_count, maximum_gap
        nonlocal dropped_traces, clock_discontinuities, active_segment
        segment_started = now
        sample_count = 0
        trace_count = 0
        maximum_gap = 0.0
        dropped_traces = 0
        clock_discontinuities = 0
        active_segment = {
            "step_id": "soak_segment",
            "segment": segment_number,
            "outcome": "inconclusive",
            "segment_started_utc": utc_now.isoformat(),
            "measured_seconds": 0.0,
            "sample_count": 0,
            "trace_count": 0,
            "fresh_status_sample_count": 0,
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
            "maximum_gap_seconds": 0.0,
            "dropped_traces": 0,
            "clock_discontinuities": 0,
            "sample_file_index": sample_file_index,
        }
        steps.append(active_segment)
        checkpoint()

    def append_record(record: dict[str, Any]) -> bool:
        nonlocal sample_file_index, data_limit_hit
        encoded = (json.dumps(record, sort_keys=True, ensure_ascii=True) + "\n").encode(
            "utf-8"
        )
        prefix = "stability" if is_short else "soak"
        sample_path = output_dir / f"{prefix}_samples_{sample_file_index:03d}.jsonl"
        if sample_path.is_symlink():
            raise HAAPIError("Soak sample path must not be a symlink")
        current_size = sample_path.stat().st_size if sample_path.exists() else 0
        if sample_path.exists():
            metadata = sample_path.lstat()
            if (
                not stat.S_ISREG(metadata.st_mode)
                or stat.S_IMODE(metadata.st_mode) & 0o077
            ):
                raise HAAPIError("Soak sample file is not private")
        if current_size + len(encoded) > 256 * 1024:
            sample_file_index += 1
            sample_path = output_dir / f"{prefix}_samples_{sample_file_index:03d}.jsonl"
            current_size = 0
        if (
            _private_run_size(output_dir) + len(encoded) + 4096
            > parameters["max_bytes"]
        ):
            data_limit_hit = True
            return False
        fd = os.open(sample_path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "ab") as stream:
            stream.write(encoded)
            stream.flush()
        if active_segment is not None:
            active_segment["sample_file_index"] = sample_file_index
        return True

    def end_segment(reason: str, outcome: str = "inconclusive") -> None:
        nonlocal active_segment, segment_started, segment_number
        nonlocal last_status_notification_count, last_status_notification_generation
        if active_segment is not None:
            active_segment["outcome"] = outcome
            active_segment["reason"] = reason
            checkpoint()
        active_segment = None
        segment_started = None
        segment_number += 1
        if is_short:
            last_status_notification_count = None
            last_status_notification_generation = None

    if resume_state is not None:
        restart_utc = services.datetime.now(UTC)
        if not append_record(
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
            if active_segment is not None:
                active_segment["measured_seconds"] = round(
                    now - (segment_started if segment_started is not None else now), 3
                )
                active_segment["outcome"] = "inconclusive"
                active_segment["reason"] = "short observation time budget exhausted"
                active_segment["ended_utc"] = services.datetime.now(UTC).isoformat()
            else:
                steps.append(
                    {
                        "step_id": "soak_segment",
                        "segment": segment_number,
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
                maximum_gap = max(maximum_gap, gap)
                append_record(
                    {
                        "event": "sample_gap",
                        "utc": utc_now.isoformat(),
                        "gap_seconds": round(gap, 3),
                        "reason": "maximum allowed sample gap exceeded",
                    }
                )
                if active_segment is not None:
                    active_segment["maximum_gap_seconds"] = round(maximum_gap, 3)
                end_segment("maximum sample gap exceeded")
            if clock_jump:
                clock_discontinuities += 1
                append_record(
                    {
                        "event": "clock_discontinuity",
                        "utc": utc_now.isoformat(),
                        "monotonic_gap_seconds": round(gap or 0, 3),
                        "wall_gap_seconds": round(wall_gap, 3),
                    }
                )
                if active_segment is not None:
                    active_segment["clock_discontinuities"] = clock_discontinuities
                end_segment("system clock discontinuity observed")
            if (
                not healthy
                or capabilities is None
                or type(capabilities["session_generation"]) is not int
            ):
                append_record(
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
                if disconnect_observed and active_segment is not None:
                    active_segment["disconnect_observed"] = True
                end_segment(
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
                if segment_started is None:
                    begin_segment(now, utc_now)
                if active_segment is None:
                    raise HAAPIError("Soak segment state is unavailable")
                if segment_started is None:
                    raise HAAPIError("Soak segment start time is unavailable")
                if (
                    previous_sample_monotonic is not None
                    and gap is not None
                    and gap > parameters["sample_interval_seconds"] + 30
                ):
                    append_record(
                        {
                            "event": "sampling_delay",
                            "utc": utc_now.isoformat(),
                            "gap_seconds": round(gap, 3),
                        }
                    )
                generation_changed = generation != last_generation
                if generation_changed:
                    append_record(
                        {
                            "event": "session_generation_change",
                            "utc": utc_now.isoformat(),
                            "previous_generation": last_generation,
                            "session_generation": generation,
                        }
                    )
                    if is_short:
                        end_segment("GATT session generation changed")
                        begin_segment(now, utc_now)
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
                        last_status_notification_generation == generation
                    )
                    counter_went_backwards = bool(
                        type(notification_count) is int
                        and notification_count_valid
                        and same_notification_session
                        and type(last_status_notification_count) is int
                        and type(last_status_notification_count) is int
                        and notification_count < last_status_notification_count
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
                        and type(last_status_notification_count) is int
                    ):
                        notification_delta = (
                            notification_count - last_status_notification_count
                        )
                    if "status_notification_marker_available" not in active_segment:
                        active_segment["status_notification_marker_available"] = (
                            marker_available
                        )
                        active_segment["status_notifications_observed"] = (
                            notification_delta
                            if marker_available and notification_delta is not None
                            else 0
                            if marker_available
                            else None
                        )
                    elif not marker_available:
                        active_segment["status_notification_marker_available"] = False
                        active_segment["status_notifications_observed"] = None
                    elif (
                        active_segment["status_notification_marker_available"]
                        and notification_delta is not None
                    ):
                        active_segment["status_notifications_observed"] += (
                            notification_delta
                        )
                    last_status_notification_count = (
                        notification_count
                        if type(notification_count) is int and notification_count_valid
                        else None
                    )
                    last_status_notification_generation = generation
                last_generation = generation
                sample_count += 1
                if gap is not None:
                    maximum_gap = max(maximum_gap, gap)
                row = {
                    "event": "sample",
                    "utc": utc_now.isoformat(),
                    "elapsed_seconds": round(now - segment_started, 3),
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
                if not append_record(row):
                    break
                active_segment["sample_count"] = sample_count
                active_segment["fresh_status_sample_count"] = sample_count
                active_segment["measured_seconds"] = round(now - segment_started, 3)
                active_segment["maximum_gap_seconds"] = round(maximum_gap, 3)
                active_segment["last_sample_utc"] = utc_now.isoformat()
                active_segment["last_session_generation"] = capabilities[
                    "session_generation"
                ]
                checkpoint()
            next_sample = now + parameters["sample_interval_seconds"]
            previous_sample_monotonic = now
            previous_sample_utc = utc_now

        now = services.monotonic()
        if segment_started is not None and now >= next_trace:
            if active_segment is None:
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
                        active_segment["last_trace"] = f"traces/{trace_name}"
                    elif trace_ok:
                        data_limit_hit = True
                        trace_ok = False
                        trace_reason = "per-run storage cap reached before trace save"
                    append_record(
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
                if active_segment is not None:
                    active_segment["outcome"] = "inconclusive"
                    active_segment["reason"] = "soak interrupted during trace window"
                    checkpoint()
                present("Soak interrupted; private checkpoint saved")
                return 2
            except HAAPIError, OSError:
                append_record(
                    {
                        "event": "trace_window_dropped",
                        "utc": services.datetime.now(UTC).isoformat(),
                        "reason": "trace could not be validated or saved",
                    }
                )
            if not trace_ok:
                dropped_traces += 1
                if active_segment is not None:
                    active_segment["dropped_traces"] = dropped_traces
                end_segment(trace_reason)
            else:
                if trace is None:
                    raise HAAPIError("Validated soak trace is unavailable")
                trace_count += 1
                active_segment["trace_count"] = trace_count
                observed_route = trace["observed_route"]
                if active_segment["route"] == "unverified":
                    active_segment["route"] = observed_route
                elif active_segment["route"] != observed_route:
                    active_segment["route"] = "mixed"
                active_segment["route_verified"] = True
                checkpoint()
            next_trace = services.monotonic() + parameters["trace_interval_seconds"]

        now = services.monotonic()
        if data_limit_hit:
            break
        if (
            active_segment is not None
            and segment_started is not None
            and now - segment_started >= parameters["duration_seconds"]
            and previous_sample_monotonic is not None
            and previous_sample_monotonic - segment_started
            >= parameters["duration_seconds"]
            and (
                not is_short
                or (
                    sample_count >= parameters["minimum_samples"]
                    and trace_count >= trace_required
                )
            )
        ):
            verdict = (
                services.short_stability_verdict if is_short else services.soak_verdict
            )
            outcome = verdict(
                measured_seconds=previous_sample_monotonic - segment_started,
                **(
                    {"required_seconds": parameters["duration_seconds"]}
                    if is_short
                    else {}
                ),
                **{
                    "sample_count": sample_count,
                    "minimum_samples": parameters["minimum_samples"],
                    "maximum_gap_seconds": maximum_gap,
                    "allowed_gap_seconds": parameters["max_gap_seconds"],
                    "trace_count": trace_count,
                    "minimum_traces": trace_required,
                    "dropped_traces": dropped_traces,
                    **(
                        {"route_consistent": active_segment["route"] != "mixed"}
                        if is_short
                        else {}
                    ),
                },
            )
            active_segment["measured_seconds"] = round(
                previous_sample_monotonic - segment_started, 3
            )
            active_segment["outcome"] = outcome
            active_segment["trace_complete"] = trace_count >= trace_required
            active_segment["ended_utc"] = services.datetime.now(UTC).isoformat()
            checkpoint()
            present(f"{label} result:", outcome)
            return 0 if outcome == "pass" else 2

        next_event = next_sample
        if active_segment is not None:
            next_event = min(next_event, next_trace)
            duration_deadline = segment_started + parameters["duration_seconds"]
            if services.monotonic() < duration_deadline:
                next_event = min(next_event, duration_deadline)
        if is_short and runtime_deadline is not None:
            next_event = min(next_event, runtime_deadline)
        delay = max(0.1, next_event - services.monotonic())
        try:
            services.sleep(delay)
        except KeyboardInterrupt as ex:
            if active_segment is not None:
                if segment_started is None:
                    raise HAAPIError("Soak segment start time is unavailable") from ex
                active_segment["outcome"] = "inconclusive"
                active_segment["reason"] = "operator interrupted soak sampling"
                active_segment["measured_seconds"] = round(
                    services.monotonic() - segment_started, 3
                )
            checkpoint()
            present("Soak interrupted; private checkpoint saved")
            return 2

    if active_segment is not None:
        active_segment["outcome"] = "inconclusive"
        active_segment["reason"] = "per-run evidence byte cap reached"
        active_segment["data_limit_hit"] = data_limit_hit
    checkpoint()
    present(
        f"{label} stopped inconclusive; private checkpoint saved to:",
        run_root(output_dir),
    )
    return 2
