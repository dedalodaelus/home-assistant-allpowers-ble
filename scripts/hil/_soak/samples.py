"""Read-only sample validation and recording for soak runs."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from typing import Any

from ..api import HAAPIError, HAClient
from ..discovery import Device
from ..interaction import present
from ..suite_runtime import SuiteServices
from .recording import SoakRecorder


def _read_soak_sample(
    api: HAClient, services: SuiteServices, entry_id: str, device: Device
) -> tuple[Any | None, dict[str, Any]]:
    try:
        return api.hil_capabilities(entry_id), services.read_only_sample(api, device)
    except HAAPIError:
        return None, {}


def _stop_short_soak_at_deadline(
    recorder: SoakRecorder,
    now: float,
    runtime_deadline: float | None,
    is_short: bool,
    services: SuiteServices,
    steps: list[dict[str, Any]],
    baseline: Any,
    device: Device,
    args: argparse.Namespace,
    checkpoint: Any,
) -> bool:
    if not is_short or runtime_deadline is None or now < runtime_deadline:
        return False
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
        recorder.active_segment["reason"] = "short observation time budget exhausted"
        recorder.active_segment["ended_utc"] = services.datetime.now(UTC).isoformat()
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
    return True


def _update_status_notification_markers(
    recorder: SoakRecorder,
    capabilities: dict[str, Any],
    generation: int,
) -> tuple[bool, int | None, int | None, bool]:
    notification_count_raw = capabilities.get("status_notification_count")
    notification_count_valid = (
        type(notification_count_raw) is int
        and 0 <= notification_count_raw <= 1_000_000_000
    )
    notification_count: int | None = (
        notification_count_raw if notification_count_valid else None
    )
    same_session = recorder.last_status_notification_generation == generation
    counter_went_backwards = bool(
        notification_count_valid
        and same_session
        and type(recorder.last_status_notification_count) is int
        and notification_count is not None
        and notification_count < recorder.last_status_notification_count
    )
    marker_available = notification_count_valid and not counter_went_backwards
    notification_delta = None
    if (
        marker_available
        and same_session
        and notification_count is not None
        and type(recorder.last_status_notification_count) is int
    ):
        notification_delta = (
            notification_count - recorder.last_status_notification_count
        )
    segment = recorder.active_segment
    if segment is None:
        raise HAAPIError("Soak segment state is unavailable")
    if "status_notification_marker_available" not in segment:
        segment["status_notification_marker_available"] = marker_available
        segment["status_notifications_observed"] = (
            notification_delta
            if marker_available and notification_delta is not None
            else 0
            if marker_available
            else None
        )
    elif not marker_available:
        segment["status_notification_marker_available"] = False
        segment["status_notifications_observed"] = None
    elif (
        segment["status_notification_marker_available"]
        and notification_delta is not None
    ):
        segment["status_notifications_observed"] += notification_delta
    recorder.last_status_notification_count = (
        notification_count if notification_count_valid else None
    )
    recorder.last_status_notification_generation = generation
    return (
        marker_available,
        notification_delta,
        notification_count,
        notification_count_valid,
    )


def _end_unhealthy_soak_sample(
    recorder: SoakRecorder,
    services: SuiteServices,
    capabilities: Any | None,
    snapshot: dict[str, Any],
    utc_now: datetime,
    gap: float | None,
) -> bool:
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
    if (
        healthy
        and capabilities is not None
        and type(capabilities["session_generation"]) is int
    ):
        return False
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
    return True


def _record_healthy_soak_sample(
    recorder: SoakRecorder,
    capabilities: Any,
    snapshot: dict[str, Any],
    now: float,
    utc_now: datetime,
    gap: float | None,
    previous_sample_monotonic: float | None,
    previous_sample_utc: datetime | None,
    last_generation: int,
    next_trace: float,
    is_short: bool,
    parameters: dict[str, Any],
    checkpoint: Any,
) -> tuple[bool, int, float | None, float | None, float]:
    generation = capabilities["session_generation"]
    if is_short and gap is not None and gap > parameters["max_gap_seconds"]:
        gap = None
        previous_sample_monotonic = None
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
    if generation != last_generation:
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
            next_trace = now
    marker_available = True
    notification_delta: int | None = None
    notification_count = capabilities.get("status_notification_count")
    notification_count_valid = (
        type(notification_count) is int and 0 <= notification_count <= 1_000_000_000
    )
    if is_short:
        (
            marker_available,
            notification_delta,
            notification_count,
            notification_count_valid,
        ) = _update_status_notification_markers(recorder, capabilities, generation)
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
                    if type(notification_count) is int and notification_count_valid
                    else None
                ),
                "status_notifications_since_previous_poll": notification_delta,
            }
        )
    if not recorder.append_record(row):
        return False, generation, gap, previous_sample_monotonic, next_trace
    segment = recorder.active_segment
    if segment is None:
        raise HAAPIError("Soak segment state is unavailable")
    segment["sample_count"] = recorder.sample_count
    segment["fresh_status_sample_count"] = recorder.sample_count
    segment["measured_seconds"] = round(now - recorder.segment_started, 3)
    segment["maximum_gap_seconds"] = round(recorder.maximum_gap, 3)
    segment["last_sample_utc"] = utc_now.isoformat()
    segment["last_session_generation"] = generation
    checkpoint()
    return True, generation, gap, previous_sample_monotonic, next_trace
