"""Bounded HIL trace capture and persistence for soak runs."""

from __future__ import annotations

import argparse
from datetime import UTC
import json
from pathlib import Path
import stat
from typing import Any

from ..api import HAAPIError, HAClient
from ..interaction import present
from ..suite_runtime import SuiteServices
from .recording import SoakRecorder, private_run_size as _private_run_size


def _capture_soak_trace_window(
    api: HAClient,
    args: argparse.Namespace,
    services: SuiteServices,
    recorder: SoakRecorder,
    entry_id: str,
    run_id: str,
    scenario_id: str,
    output_dir: Path,
    parameters: dict[str, Any],
    is_short: bool,
    trace_index: int,
) -> tuple[dict[str, Any] | None, bool, str, int]:
    """Capture, validate, and privately save one bounded trace window."""
    trace_ok = False
    trace_reason = "trace start or finalization failed"
    capture_id: str | None = None
    trace: dict[str, Any] | None = None
    start = api.websocket(
        [
            {
                "type": "allpowers_ble/hil/start",
                "entry_id": entry_id,
                "run_id": run_id,
                "scenario_id": scenario_id,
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
            scenario_id=scenario_id,
            capture_id=capture_id,
            requested_route=args.route,
            expected_version=2,
        )
        if not isinstance(trace, dict):
            raise HAAPIError("Validated soak trace is not an object")
        trace_ok = bool(
            trace["complete"] is True
            and services.route_matches_request(args.route, trace["observed_route"])
        )
        trace_reason = "trace complete" if trace_ok else "route or trace incomplete"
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
                raise HAAPIError("Private trace directory must not be a symlink")
            trace_parent.mkdir(mode=0o700, exist_ok=True)
            if (
                trace_parent.is_symlink()
                or stat.S_IMODE(trace_parent.stat().st_mode) & 0o077
            ):
                raise HAAPIError("Soak trace directory is not private")
            trace_dir = trace_parent / trace_name
            trace_dir.mkdir(mode=0o700, exist_ok=False)
            services.save_private_trace(trace_dir, trace)
            if recorder.active_segment is None:
                raise HAAPIError("Soak segment state is unavailable")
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
            "expired": trace.get("expired") if isinstance(trace, dict) else None,
            "saved": trace_ok,
            "reason": trace_reason,
        }
    )
    return trace, trace_ok, trace_reason, trace_index


def _run_soak_trace_window(
    api: HAClient,
    args: argparse.Namespace,
    services: SuiteServices,
    recorder: SoakRecorder,
    entry_id: str,
    run_id: str,
    scenario_id: str,
    output_dir: Path,
    parameters: dict[str, Any],
    is_short: bool,
    trace_index: int,
    checkpoint: Any,
) -> tuple[dict[str, Any] | None, bool, str, int, bool]:
    try:
        trace, trace_ok, trace_reason, trace_index = _capture_soak_trace_window(
            api,
            args,
            services,
            recorder,
            entry_id,
            run_id,
            scenario_id,
            output_dir,
            parameters,
            is_short,
            trace_index,
        )
    except KeyboardInterrupt:
        if recorder.active_segment is not None:
            recorder.active_segment["outcome"] = "inconclusive"
            recorder.active_segment["reason"] = "soak interrupted during trace window"
            checkpoint()
        present("Soak interrupted; private checkpoint saved")
        return None, False, "trace capture interrupted", trace_index, True
    except HAAPIError, OSError:
        recorder.append_record(
            {
                "event": "trace_window_dropped",
                "utc": services.datetime.now(UTC).isoformat(),
                "reason": "trace could not be validated or saved",
            }
        )
        return None, False, "trace start or finalization failed", trace_index, False
    return trace, trace_ok, trace_reason, trace_index, False
