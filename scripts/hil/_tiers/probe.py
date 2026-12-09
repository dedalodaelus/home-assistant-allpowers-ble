"""Read-only Bronze observation and connected-route evidence collection."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import UTC
import hashlib
import math
from pathlib import Path
from typing import Any

from ..api import HAAPIError, HAClient
from ..discovery import Device
from ..suite_runtime import SuiteServices
from .runtime import BronzeProbeOutcome, TierExecutionServices
from .probe_evidence import (
    _build_refreshed_tier_plan,
    _confirm_refreshed_tier_plan,
    _initial_bronze_sample_state,
    _noninteractive_probe_result,
    _persist_refreshed_tier_plan,
    _record_bronze_observation,
    _wait_for_bronze_status_exchange,
)


def _capture_loaded_bronze_probe(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
    services: SuiteServices,
    tier_services: TierExecutionServices,
    state: dict[str, Any],
) -> dict[str, Any]:
    entry_id = device.config_entry_id
    refresh_button = device.refresh_button
    if entry_id is None or refresh_button is None:
        raise HAAPIError("A selected config entry and refresh button are required")
    second_sample = state["second_sample"]
    second_sampled_at = state["second_sampled_at"]
    status_marker_before = state["status_marker_before"]
    status_marker_after = state["status_marker_after"]
    protocol_probe = state["protocol_probe"]
    decoded_status_event = state["decoded_status_event"]
    capture_events = state["capture_events"]
    capture_id = None
    failure_stage = "capture_start"
    status_marker_before = tier_services.bronze_status_marker(api, entry_id)
    try:
        started = api.websocket(
            [
                {
                    "type": "allpowers_ble/hil/start",
                    "entry_id": entry_id,
                    "run_id": run_id,
                    "scenario_id": "read_only_snapshot",
                    "requested_route": args.route,
                }
            ]
        )[0]
        if (
            isinstance(started, dict)
            and started.get("schema_version") == 2
            and isinstance(started.get("capture_id"), str)
            and type(started.get("ttl_seconds")) is int
            and started["ttl_seconds"] >= 2
        ):
            capture_id = started["capture_id"]
            failure_stage = "refresh"
            api.request_read_only_refresh(refresh_button)
            failure_stage = "capture"
            wait_budget = min(12.0, started["ttl_seconds"] - 1.0)
            deadline = services.monotonic() + wait_budget
            maximum_polls = min(25, math.ceil(wait_budget / 0.5) + 1)
            _wait_for_bronze_status_exchange(
                api,
                tier_services,
                services,
                entry_id,
                capture_id,
                deadline,
                maximum_polls,
            )
            stop_command = {
                "type": "allpowers_ble/hil/stop",
                "entry_id": entry_id,
                "capture_id": capture_id,
            }
            try:
                trace = api.websocket([stop_command])[0]
            except HAAPIError:
                trace = api.websocket(
                    [{**stop_command, "type": "allpowers_ble/hil/fetch"}]
                )[0]
            services.validate_trace_result(
                trace,
                run_id=run_id,
                scenario_id="read_only_snapshot",
                capture_id=capture_id,
                requested_route=args.route,
                expected_version=2,
            )
            events = trace.get("events", [])
            capture_events = events
            frames = trace.get("frames", [])
            status_tx, status_write_ok, decoded, write_failed = (
                tier_services.bronze_status_exchange(events, frames)
            )
            decoded_status_event = decoded
            status_marker_after = tier_services.bronze_status_marker(
                api, device.config_entry_id
            )
            # The sealed capture is causally between the two REST
            # reads. This avoids comparing Home Assistant's UTC
            # clock with the HIL runner's clock.
            second_sample = services.read_only_sample(api, device)
            second_sampled_at = services.datetime.now(UTC).isoformat()
            route = trace.get("observed_route")
            protocol_verified = bool(
                trace.get("complete") is True
                and trace.get("dropped_events", 0) == 0
                and trace.get("dropped_frames", 0) == 0
                and route in {"local_adapter", "active_proxy"}
                and services.route_matches_request(args.route, route)
                and status_tx is not None
                and status_write_ok is not None
                and decoded is not None
                and not write_failed
                and not any(
                    event.get("event") == "disconnected"
                    and event.get("session_generation")
                    == status_tx.get("session_generation")
                    and event.get("seq", 0) > status_tx.get("seq", 0)
                    for event in events
                )
            )
            trace_dir = output_dir / "traces" / "bronze_read_only"
            trace_dir.parent.mkdir(mode=0o700, exist_ok=True)
            trace_dir.mkdir(mode=0o700, exist_ok=False)
            services.save_private_trace(trace_dir, trace)
            protocol_probe = {
                "outcome": "pass" if protocol_verified else "inconclusive",
                "capture_id": trace.get("capture_id"),
                "trace": str(trace_dir.relative_to(output_dir)),
                "trace_sha256": hashlib.sha256(
                    (trace_dir / "trace.json").read_bytes()
                ).hexdigest(),
                "route": route
                if route in {"local_adapter", "active_proxy"}
                else "unverified",
                "session_generation": status_tx.get("session_generation")
                if status_tx
                else None,
                "status_request_seq": status_tx.get("seq") if status_tx else None,
                "status_write_ok_seq": status_write_ok.get("seq")
                if status_write_ok
                else None,
                "decoded_response_seq": decoded.get("seq") if decoded else None,
                "status_request_hex": status_tx.get("hex") if status_tx else None,
            }
            failure_stage = "complete"
        else:
            second_sample = services.read_only_sample(api, device)
            second_sampled_at = services.datetime.now(UTC).isoformat()
            status_marker_after = tier_services.bronze_status_marker(
                api, device.config_entry_id
            )
    except HAAPIError, OSError, TypeError, ValueError, KeyError:
        second_sample = {}
        protocol_probe = {
            "outcome": "inconclusive",
            "stage": failure_stage,
            "reason": (
                "refresh_failed" if failure_stage == "refresh" else "capture_incomplete"
            ),
        }
        if capture_id is not None:
            try:
                api.websocket(
                    [
                        {
                            "type": "allpowers_ble/hil/stop",
                            "entry_id": device.config_entry_id,
                            "capture_id": capture_id,
                        }
                    ]
                )
            except HAAPIError:
                pass
    state.update(
        second_sample=second_sample,
        second_sampled_at=second_sampled_at,
        status_marker_before=status_marker_before,
        status_marker_after=status_marker_after,
        protocol_probe=protocol_probe,
        decoded_status_event=decoded_status_event,
        capture_events=capture_events,
    )
    return state


def execute_bronze_read_only_probe(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
    plan: dict[str, Any],
    capabilities: Mapping[str, Any] | None,
    features: dict[str, Any],
    runtime_controls: dict[str, Any],
    plan_steps: list[dict[str, Any]],
    execution: dict[str, Any],
    overall: int,
    services: SuiteServices,
    tier_services: TierExecutionServices,
    step_id: str,
) -> BronzeProbeOutcome:
    noninteractive = _noninteractive_probe_result(
        args, execution, capabilities, features, runtime_controls, step_id
    )
    if noninteractive is not None:
        return noninteractive
    (
        first_sample,
        first_sampled_at,
        status_marker_before,
        status_marker_after,
        second_sampled_at,
        second_sample,
        protocol_probe,
        decoded_status_event,
        capture_events,
    ) = _initial_bronze_sample_state(api, device, services)
    if (
        device.entry_state == "loaded"
        and device.config_entry_id is not None
        and device.refresh_button is not None
    ):
        state = _capture_loaded_bronze_probe(
            api,
            args,
            device,
            output_dir,
            run_id,
            services,
            tier_services,
            {
                "second_sample": second_sample,
                "second_sampled_at": second_sampled_at,
                "status_marker_before": status_marker_before,
                "status_marker_after": status_marker_after,
                "protocol_probe": protocol_probe,
                "decoded_status_event": decoded_status_event,
                "capture_events": capture_events,
            },
        )
        second_sample = state["second_sample"]
        second_sampled_at = state["second_sampled_at"]
        status_marker_before = state["status_marker_before"]
        status_marker_after = state["status_marker_after"]
        protocol_probe = state["protocol_probe"]
        decoded_status_event = state["decoded_status_event"]
        capture_events = state["capture_events"]
    elif (
        device.entry_state == "loaded"
        and device.config_entry_id is not None
        and device.refresh_button is None
    ):
        protocol_probe = {
            "outcome": "inconclusive",
            "stage": "refresh",
            "reason": "refresh_unavailable",
        }
    else:
        services.sleep(1)
        try:
            second_sample = services.read_only_sample(api, device)
            second_sampled_at = services.datetime.now(UTC).isoformat()
            if device.config_entry_id is not None:
                status_marker_after = tier_services.bronze_status_marker(
                    api, device.config_entry_id
                )
        except HAAPIError:
            second_sampled_at = services.datetime.now(UTC).isoformat()
            second_sample = {}
    bronze_pass = _record_bronze_observation(
        step_id,
        first_sample,
        first_sampled_at,
        second_sample,
        second_sampled_at,
        status_marker_before,
        status_marker_after,
        decoded_status_event,
        capture_events,
        protocol_probe,
        services,
        tier_services,
        output_dir,
        execution,
    )
    if plan.get("requested_tier") in {"silver", "gold"}:
        (
            observed_route,
            refreshed_capabilities,
            refreshed_controls,
            features,
            requested_tier,
            build_provenance,
            inventory_preflight,
            refreshed_plan,
            output_steps,
        ) = _build_refreshed_tier_plan(
            api,
            args,
            device,
            plan,
            protocol_probe,
            bronze_pass,
            services,
            tier_services,
        )
        runtime_controls = refreshed_controls
        refreshed_plan, execution_tier, overall = _confirm_refreshed_tier_plan(
            args,
            services,
            tier_services,
            refreshed_capabilities,
            refreshed_controls,
            observed_route,
            build_provenance,
            inventory_preflight,
            refreshed_plan,
            output_steps,
            requested_tier,
            execution.get("execution_tier", requested_tier),
            overall,
        )
        execution["execution_tier"] = execution_tier
        features = _persist_refreshed_tier_plan(
            output_dir,
            refreshed_plan,
            refreshed_capabilities,
            refreshed_controls,
            plan_steps,
        )
    if not bronze_pass:
        overall = 2
    return BronzeProbeOutcome(
        overall=overall,
        capabilities=capabilities,
        features=features,
        runtime_controls=runtime_controls,
    )
