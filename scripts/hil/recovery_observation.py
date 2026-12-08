"""Observation and evidence helpers for guided HIL recovery."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from pathlib import Path
import secrets
from typing import Any

from .api import HAAPIError, HAClient
from .interaction import present
from .recovery_action import _VERIFIED_ROUTES
from .suite_runtime import SuiteServices
from .storage import run_root


def _route_recovered_on_same_lane(expected_route: str, actual_route: Any) -> bool:
    """Require a reconnect on the route verified before the manual outage."""
    return expected_route in _VERIFIED_ROUTES and actual_route == expected_route


def _has_status_refresh_exchange(
    trace: Any, *, session_generation: int, observed_route: str
) -> bool:
    """Require this capture's completed status request and later decoded reply."""
    if not isinstance(trace, dict):
        return False
    events = trace.get("events")
    frames = trace.get("frames")
    if not isinstance(events, list) or not isinstance(frames, list):
        return False
    for frame in frames:
        if not (
            isinstance(frame, dict)
            and frame.get("event") == "write_attempt"
            and frame.get("direction") == "tx"
            and frame.get("command_type") == "status_request"
            and frame.get("frame_validation") == "validated_tx"
            and frame.get("session_generation") == session_generation
            and frame.get("observed_route") == observed_route
            and isinstance(frame.get("transaction_id"), str)
        ):
            continue
        transaction_id = frame["transaction_id"]
        frame_seq = frame.get("seq", 0)
        for write in events:
            if not (
                isinstance(write, dict)
                and write.get("event") == "write_ok"
                and write.get("transaction_id") == transaction_id
                and write.get("session_generation") == session_generation
                and write.get("observed_route") == observed_route
                and write.get("seq", 0) > frame_seq
            ):
                continue
            if any(
                isinstance(event, dict)
                and event.get("event") == "notification_decoded"
                and event.get("session_generation") == session_generation
                and event.get("observed_route") == observed_route
                and event.get("seq", 0) > write.get("seq", 0)
                and isinstance(event.get("decoded_packet_types"), list)
                and "StatusData" in event["decoded_packet_types"]
                for event in events
            ):
                return True
    return False


def _finish_vendor_action_observation(
    args: argparse.Namespace,
    services: SuiteServices,
    action_step: dict[str, Any],
    observation: dict[str, Any],
    trace: dict[str, Any] | None,
    observed_session: Mapping[str, Any] | None,
    trace_disconnect_observed: bool,
    recovered: Mapping[str, Any] | None,
    saw_disconnect: bool,
    resumed_with_gap: bool,
    checkpoint: Any,
    output_dir: Path,
) -> int:
    observation["operator_app_result"] = action_step.get(
        "operator_app_result", "unable_or_unwilling"
    )
    observation["route_verified"] = bool(
        trace is not None
        and services.route_matches_request(args.route, trace.get("observed_route"))
    )
    machine_evidence_complete = bool(
        observed_session is not None
        and observation.get("fresh_status_telemetry") is True
        and not trace_disconnect_observed
        and (recovered is not None or not saw_disconnect)
        and not resumed_with_gap
        and action_step.get("operator_app_result") != "unable_or_unwilling"
        and observation["route_verified"]
        and trace is not None
        and trace.get("complete") is True
    )
    observation["outcome"] = "pass" if machine_evidence_complete else "inconclusive"
    observation["ha_observation"] = (
        ("ha_recovered" if recovered is not None else "ha_stable")
        if machine_evidence_complete
        else "inconclusive"
    )
    observation["limitation"] = (
        "operator-reported app result; HA session and fresh status are observed, "
        "but app-side causality and uninterrupted intervals outside capture are unknown"
    )
    checkpoint()
    present(
        "HA observation:",
        observation.get("ha_observation", "inconclusive"),
        observation["outcome"],
    )
    present("Scenario checkpoint saved to:", run_root(output_dir))
    return 0 if observation["outcome"] == "pass" else 2


def _finish_physical_recovery_observation(
    args: argparse.Namespace,
    services: SuiteServices,
    action_step: dict[str, Any],
    observation: dict[str, Any],
    trace: dict[str, Any] | None,
    observed_route: str,
    recovered: Mapping[str, Any] | None,
    generation: int,
    guided_reconnect_required: bool,
    saw_disconnect: bool,
    prompt: Any,
    checkpoint: Any,
    output_dir: Path,
) -> int:
    present(
        "Physical recovery outcome: 1=recovered, 2=not recovered, 3=unable to observe"
    )
    physical = prompt("Outcome [1-3]: ", choices=("1", "2", "3"), default="3")
    physical_outcome = {"1": "yes", "2": "no", "3": "unable_to_observe"}.get(physical)
    observation["physical_outcome"] = physical_outcome
    observation["route_verified"] = bool(
        trace is not None
        and (
            _route_recovered_on_same_lane(observed_route, trace.get("observed_route"))
            if action_step.get("action") == "route interruption and restoration"
            else services.route_matches_request(args.route, trace.get("observed_route"))
        )
    )
    reconnect_confirmed = bool(
        recovered is not None
        and type(recovered.get("session_generation")) is int
        and recovered["session_generation"] != generation
    )
    observation["outcome"] = services.recovery_verdict(
        telemetry_matches=(
            recovered is not None
            and (not guided_reconnect_required or reconnect_confirmed)
            and (
                not guided_reconnect_required
                or (
                    saw_disconnect
                    and observation.get("fresh_status_telemetry") is True
                    and observation.get("connected") is True
                    and observation.get("status_fresh") is True
                )
            )
        ),
        physical_outcome=physical_outcome,
        route_verified=observation["route_verified"],
        trace_complete=bool(trace is not None and trace.get("complete") is True),
    )
    observation["limitation"] = (
        "route recovery is observed after the human action; no causal actor is proven; "
        "scenario evidence does not grant build-level HIL qualification"
    )
    checkpoint()
    present("Recovery observation:", observation["outcome"])
    present("Scenario checkpoint saved to:", run_root(output_dir))
    return 0 if observation["outcome"] == "pass" else 2


def _observe_recovery_state(
    api: HAClient,
    services: SuiteServices,
    entry_id: str,
    generation: int,
    action_step: dict[str, Any],
    vendor_action: bool,
    deadline: float,
) -> tuple[Mapping[str, Any] | None, Mapping[str, Any] | None, bool]:
    saw_disconnect = bool(action_step.get("disconnect_observed") is True)
    recovered: Mapping[str, Any] | None = None
    stable: Mapping[str, Any] | None = None
    stable_since: float | None = None
    while services.monotonic() < deadline:
        try:
            current = api.hil_capabilities(entry_id)
        except HAAPIError:
            services.sleep(2)
            continue
        if current["connected"] is not True:
            saw_disconnect = True
            stable_since = None
        if (
            vendor_action
            and current["verified"] is True
            and not current["identity_conflicted"]
            and current["connected"] is True
            and current["status_fresh"] is True
            and current["session_generation"] == generation
        ):
            stable_since = stable_since or services.monotonic()
            if services.monotonic() - stable_since >= 4:
                stable = current
                break
        else:
            stable_since = None
        if (
            current["verified"] is True
            and not current["identity_conflicted"]
            and current["connected"] is True
            and current["status_fresh"] is True
            and type(current["session_generation"]) is int
            and current["session_generation"] != generation
        ):
            recovered = current
            break
        services.sleep(2)
    return recovered, stable, saw_disconnect


def _wait_for_recovery_status_capture(
    api: HAClient,
    services: SuiteServices,
    entry_id: str,
    capture_id: str,
    observed_session: Mapping[str, Any],
    guided_reconnect_required: bool,
    ttl_seconds: int,
) -> None:
    capture_deadline = services.monotonic() + ttl_seconds - 1
    while services.monotonic() < capture_deadline:
        try:
            partial = api.websocket(
                [
                    {
                        "type": "allpowers_ble/hil/fetch",
                        "entry_id": entry_id,
                        "capture_id": capture_id,
                    }
                ]
            )[0]
        except HAAPIError:
            partial = None
        events = partial.get("events") if isinstance(partial, dict) else None
        partial_route = (
            partial.get("observed_route") if isinstance(partial, dict) else "unverified"
        )
        if not isinstance(partial_route, str):
            partial_route = "unverified"
        matching_status = (
            _has_status_refresh_exchange(
                partial,
                session_generation=observed_session["session_generation"],
                observed_route=partial_route,
            )
            if guided_reconnect_required
            else isinstance(events, list)
            and any(
                isinstance(event, dict)
                and event.get("event") == "notification_decoded"
                and event.get("session_generation")
                == observed_session["session_generation"]
                and isinstance(event.get("decoded_packet_types"), list)
                and "StatusData" in event["decoded_packet_types"]
                for event in events
            )
        )
        if matching_status:
            return
        remaining = capture_deadline - services.monotonic()
        if remaining > 0:
            services.sleep(min(2, remaining))


def _record_recovery_trace(
    services: SuiteServices,
    output_dir: Path,
    trace: dict[str, Any],
    observation: dict[str, Any],
    attempt: int,
    action_step: dict[str, Any],
    observed_route: str,
    observed_session: Mapping[str, Any],
    guided_reconnect_required: bool,
    recovered: Mapping[str, Any] | None,
) -> bool:
    trace_name = f"recovery_route_{attempt:02d}_{secrets.token_hex(4)}"
    traces_dir = output_dir / "traces"
    if traces_dir.is_symlink():
        raise HAAPIError("Private trace directory must not be a symlink")
    traces_dir.mkdir(mode=0o700, exist_ok=True)
    if not traces_dir.is_dir() or traces_dir.is_symlink():
        raise HAAPIError("Invalid private trace directory")
    trace_dir = traces_dir / trace_name
    trace_dir.mkdir(mode=0o700, exist_ok=False)
    services.save_private_trace(trace_dir, trace)
    observation["trace"] = f"traces/{trace_name}"
    observation["route"] = trace.get("observed_route")
    observation["trace_complete"] = trace.get("complete") is True
    if action_step.get("action") == "route interruption and restoration":
        observation["route_matches_pre_action"] = _route_recovered_on_same_lane(
            observed_route, trace.get("observed_route")
        )
        if not observation["route_matches_pre_action"]:
            present(
                "Observed reconnect route:", trace.get("observed_route", "unverified")
            )
            present(
                "This does not establish recovery on the route verified before the action."
            )
    events = trace.get("events")
    disconnect_observed = bool(
        isinstance(events, list)
        and any(
            isinstance(event, dict)
            and event.get("event") in {"disconnect", "disconnected"}
            for event in events
        )
    )
    if disconnect_observed:
        observation["disconnect_observed"] = True
        if recovered is None:
            observation["ha_observation"] = "inconclusive"
    observation["fresh_status_telemetry"] = (
        _has_status_refresh_exchange(
            trace,
            session_generation=observed_session["session_generation"],
            observed_route=trace.get("observed_route", "unverified"),
        )
        if guided_reconnect_required
        else bool(
            isinstance(events, list)
            and any(
                isinstance(event, dict)
                and event.get("event") == "notification_decoded"
                and event.get("session_generation")
                == observed_session["session_generation"]
                and isinstance(event.get("decoded_packet_types"), list)
                and "StatusData" in event["decoded_packet_types"]
                for event in events
            )
        )
    )
    return disconnect_observed
