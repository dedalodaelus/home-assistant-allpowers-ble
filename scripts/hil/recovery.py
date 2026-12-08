"""Guided HIL recovery scenario execution."""

from __future__ import annotations

import argparse
from datetime import UTC
from pathlib import Path
from collections.abc import Callable, Mapping
from typing import Any

from .api import HAAPIError, HAClient
from .discovery import Device
from .interaction import present
from .suite_runtime import SuiteServices
from .recovery_observation import (
    _finish_physical_recovery_observation,
    _finish_vendor_action_observation,
    _observe_recovery_state,
    _record_recovery_trace,
    _route_recovered_on_same_lane as _route_recovered_on_same_lane,
    _wait_for_recovery_status_capture,
)
from .recovery_action import (
    _prepare_recovery_action,
    _print_reconnect_instructions,  # noqa: F401 - preserved helper import surface
)


def _capture_recovery_evidence(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    services: SuiteServices,
    entry_id: str,
    run_id: str,
    scenario: Any,
    observed_session: Mapping[str, Any] | None,
    guided_reconnect_required: bool,
    vendor_action: bool,
    output_dir: Path,
    observation: dict[str, Any],
    attempt: int,
    action_step: dict[str, Any],
    observed_route: str,
    recovered: Mapping[str, Any] | None,
    saw_disconnect: bool,
    checkpoint: Callable[[], None],
) -> tuple[dict[str, Any] | None, bool, bool, int | None]:
    trace: dict[str, Any] | None = None
    trace_disconnect_observed = False
    if observed_session is not None:
        observation.update(
            {
                "session_generation_after": observed_session["session_generation"],
                "connected": True,
                "status_fresh": True,
            }
        )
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
            ):
                capture_id = start["capture_id"]
                try:
                    if guided_reconnect_required:
                        refresh_button = device.refresh_button
                        if refresh_button is None:
                            raise HAAPIError(
                                "A registry-resolved status refresh button is required"
                            )
                        api.request_read_only_refresh(refresh_button)
                    if vendor_action or guided_reconnect_required:
                        ttl_seconds = start.get("ttl_seconds")
                        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 120:
                            raise HAAPIError("Invalid bounded recovery capture TTL")
                        present(
                            "Waiting for decoded status telemetry for up to",
                            ttl_seconds - 1,
                            "seconds (bounded by the trace TTL).",
                        )
                        _wait_for_recovery_status_capture(
                            api,
                            services,
                            entry_id,
                            capture_id,
                            observed_session,
                            guided_reconnect_required,
                            ttl_seconds,
                        )
                    else:
                        services.sleep(2)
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
                trace_disconnect_observed = _record_recovery_trace(
                    services,
                    output_dir,
                    trace,
                    observation,
                    attempt,
                    action_step,
                    observed_route,
                    observed_session,
                    guided_reconnect_required,
                    recovered,
                )
                saw_disconnect = saw_disconnect or trace_disconnect_observed
        except KeyboardInterrupt:
            observation["reason"] = "operator interrupted the bounded route capture"
            checkpoint()
            present("Route capture interrupted; private checkpoint saved")
            return None, False, saw_disconnect, 2
        except HAAPIError, OSError:
            observation["trace"] = "unavailable"

    return trace, trace_disconnect_observed, saw_disconnect, None


def _execute_recovery_suite(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
    services: SuiteServices,
    resume_state: dict[str, Any] | None = None,
) -> int:
    """Guide a human action and observe stable or recovered HA runtime state."""
    scenario = next(
        item for item in services.load_scenarios() if item.id == "recovery_reconnect"
    )
    entry_id = device.config_entry_id
    guided_reconnect_required = (
        getattr(args, "guided_reconnect_required", False) is True
    )
    fingerprint = services.device_fingerprint(run_id, device, api.origin, args.route)
    steps: list[dict[str, Any]] = (
        [dict(step) for step in resume_state["steps"]]
        if resume_state is not None
        else []
    )
    run_started = services.monotonic()
    resumed_with_gap = resume_state is not None

    def checkpoint() -> None:
        services.write_scenario_progress(
            output_dir, run_id, scenario.id, fingerprint, steps
        )

    def prompt(
        question: str, *, choices: tuple[str, ...] = (), default: str | None = None
    ) -> str:
        try:
            return services.prompt(question, choices=choices, default=default).strip()
        except (KeyboardInterrupt, EOFError) as ex:
            steps.append({"step_id": "interrupted", "outcome": "inconclusive"})
            checkpoint()
            raise HAAPIError(
                "Recovery run interrupted; private checkpoint saved"
            ) from ex

    if args.non_interactive or entry_id is None or device.entry_state != "loaded":
        steps.append(
            {
                "step_id": "baseline",
                "outcome": "not_applicable",
                "reason": "interactive recovery and a loaded entry are required",
            }
        )
        checkpoint()
        present("Recovery suite requires an interactive operator and loaded entry")
        return 2

    prepared = _prepare_recovery_action(
        api,
        args,
        device,
        output_dir,
        run_id,
        services,
        scenario,
        entry_id,
        guided_reconnect_required,
        fingerprint,
        steps,
        run_started,
        resume_state,
        checkpoint,
        prompt,
    )
    if prepared is None:
        return 2
    generation, observed_route, action_step = prepared
    deadline = services.monotonic() + scenario.steps[2]["timeout_seconds"]
    vendor_action = action_step.get("action") == "vendor-app contention"
    try:
        recovered, stable, saw_disconnect = _observe_recovery_state(
            api, services, entry_id, generation, action_step, vendor_action, deadline
        )
    except KeyboardInterrupt:
        steps.append(
            {
                "step_id": "recovered_session",
                "outcome": "inconclusive",
                "reason": "operator interrupted recovery observation",
            }
        )
        checkpoint()
        present("Recovery observation interrupted; private checkpoint saved")
        return 2

    attempt = 1 + sum(step.get("step_id") == "recovered_session" for step in steps)
    observation: dict[str, Any] = {
        "step_id": "recovered_session",
        "attempt": attempt,
        "outcome": "inconclusive",
        "utc": services.datetime.now(UTC).isoformat(),
        "elapsed_ms": int((services.monotonic() - run_started) * 1000),
        "session_generation_before": generation,
        "disconnect_observed": saw_disconnect,
    }
    steps.append(observation)
    observed_session = recovered or stable
    trace, trace_disconnect_observed, saw_disconnect, capture_status = (
        _capture_recovery_evidence(
            api,
            args,
            device,
            services,
            entry_id,
            run_id,
            scenario,
            observed_session,
            guided_reconnect_required,
            vendor_action,
            output_dir,
            observation,
            attempt,
            action_step,
            observed_route,
            recovered,
            saw_disconnect,
            checkpoint,
        )
    )
    if capture_status is not None:
        return capture_status

    if vendor_action:
        return _finish_vendor_action_observation(
            args,
            services,
            action_step,
            observation,
            trace,
            observed_session,
            trace_disconnect_observed,
            recovered,
            saw_disconnect,
            resumed_with_gap,
            checkpoint,
            output_dir,
        )

    return _finish_physical_recovery_observation(
        args,
        services,
        action_step,
        observation,
        trace,
        observed_route,
        recovered,
        generation,
        guided_reconnect_required,
        saw_disconnect,
        prompt,
        checkpoint,
        output_dir,
    )
