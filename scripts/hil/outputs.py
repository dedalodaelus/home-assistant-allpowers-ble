"""Guided HIL outputs scenario execution."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

from .api import HAAPIError, HAClient
from .capabilities import feature_write_authorized
from .discovery import Device
from .interaction import present
from .output_capture import stop_output_capture
from .output_restoration import _restore_output_state
from .scenarios import Scenario
from .suite_runtime import SuiteServices
from .storage import run_root


def _output_preflight_is_safe(
    caps: Mapping[str, Any],
    state: Mapping[str, Any],
    generation: Any,
    key: str,
    desired: str,
    entity_id: str | None,
    freshness_key: str,
    capability_key: str,
) -> bool:
    return (
        caps["verified"] is True
        and not caps["identity_conflicted"]
        and caps["connected"] is True
        and not caps["pending_transaction"]
        and caps[freshness_key] is True
        and type(generation) is int
        and feature_write_authorized(caps, key, capability_key)
        and not (
            key == "car_charger"
            and caps["capabilities"]["car_charger_enabled"] is not True
        )
        and state.get("available") is True
        and entity_id is not None
        and state.get("state") == ("off" if desired == "on" else "on")
    )


def _select_output_scenario(services: SuiteServices, requested: str) -> Scenario | None:
    return next(
        (
            item
            for item in services.load_scenarios()
            if item.id == requested and item.suite == "outputs"
        ),
        None,
    )


def _submit_and_observe_output(
    api: HAClient,
    services: SuiteServices,
    entry_id: str,
    key: str,
    entity_id: str,
    desired: str,
    generation: int,
    freshness_key: str,
    timeout_seconds: float,
    row: dict[str, Any],
    checkpoint: Callable[[], None],
) -> tuple[bool, Mapping[str, Any] | None, dict[str, Any]]:
    action_submitted = False
    observed_caps: Mapping[str, Any] | None = None
    post: dict[str, Any] = {"available": False, "state": None}
    row["service_attempted"] = True
    try:
        api.call_control(key, entity_id, desired)
        action_submitted = True
    except HAAPIError:
        row["service_call"] = "unacknowledged; no retry performed"
    finally:
        deadline = services.monotonic() + timeout_seconds
        while services.monotonic() < deadline:
            try:
                observed_caps = api.hil_capabilities(entry_id)
                post = api.control_state(key, entity_id)
            except HAAPIError:
                row["telemetry"] = "unavailable during bounded observation"
                break
            if (
                observed_caps.get("session_generation") != generation
                or observed_caps.get("connected") is not True
            ):
                break
            if (
                observed_caps.get(freshness_key) is True
                and post.get("available") is True
                and post.get("state") == desired
            ):
                break
            services.sleep(min(1, max(0, deadline - services.monotonic())))
        row.update(
            {
                "post_state": post.get("state"),
                "post_state_available": post.get("available") is True,
                "post_state_fresh": (
                    observed_caps is not None
                    and observed_caps.get(freshness_key) is True
                ),
                "post_state_generation": (
                    observed_caps.get("session_generation")
                    if observed_caps is not None
                    else None
                ),
                "post_state_pending_transaction": (
                    observed_caps.get("pending_transaction")
                    if observed_caps is not None
                    else None
                ),
            }
        )
        checkpoint()
    return action_submitted, observed_caps, post


def _execute_started_output_capture(
    api: HAClient,
    services: SuiteServices,
    entry_id: str,
    key: str,
    entity_id: str,
    desired: str,
    generation: int,
    freshness_key: str,
    capability_key: str,
    timeout_seconds: float,
    capture_id: str,
    state: Mapping[str, Any],
    row: dict[str, Any],
    checkpoint: Callable[[], None],
) -> tuple[bool, Mapping[str, Any] | None, dict[str, Any], dict[str, Any]] | None:
    """Recheck, submit and observe under one unconditional capture cleanup."""
    action_submitted = False
    observed_caps: Mapping[str, Any] | None = None
    post: dict[str, Any] = {"available": False, "state": None}
    trace: dict[str, Any] | None = None
    blocked = False
    try:
        try:
            recheck_caps = api.hil_capabilities(entry_id)
            recheck_state = api.control_state(key, entity_id)
        except HAAPIError:
            row["reason"] = "live pre-write recheck unavailable after authorization"
            blocked = True
        if not blocked and (
            recheck_caps.get("verified") is not True
            or recheck_caps.get("identity_conflicted")
            or recheck_caps.get("connected") is not True
            or recheck_caps.get("pending_transaction")
            or recheck_caps.get(freshness_key) is not True
            or recheck_caps.get("session_generation") != generation
            or not feature_write_authorized(recheck_caps, key, capability_key)
            or (
                key == "car_charger"
                and recheck_caps.get("capabilities", {}).get("car_charger_enabled")
                is not True
            )
            or not recheck_state.get("available")
            or recheck_state.get("state") != state["state"]
        ):
            row["reason"] = "live pre-write recheck failed after authorization"
            blocked = True
        if not blocked:
            action_submitted, observed_caps, post = _submit_and_observe_output(
                api,
                services,
                entry_id,
                key,
                entity_id,
                desired,
                generation,
                freshness_key,
                timeout_seconds,
                row,
                checkpoint,
            )
    finally:
        trace = stop_output_capture(api, entry_id, capture_id, row, "trace_stop_failed")
    if blocked:
        checkpoint()
        present(
            "Step stopped: live pre-write evidence unavailable"
            if row["reason"].endswith("unavailable after authorization")
            else "Step stopped: live pre-write state changed"
        )
        return None
    if trace is None:
        trace = api.websocket(
            [
                {
                    "type": "allpowers_ble/hil/fetch",
                    "entry_id": entry_id,
                    "capture_id": capture_id,
                }
            ]
        )[0]
    return action_submitted, observed_caps, post, trace


def _authorize_and_start_output_trace(
    api: HAClient,
    args: argparse.Namespace,
    services: SuiteServices,
    entry_id: str,
    run_id: str,
    scenario: Any,
    index: int,
    key: str,
    desired: Any,
    state: Mapping[str, Any],
    generation: int,
    row: dict[str, Any],
    checkpoint: Callable[[], None],
) -> str | None:
    present(f"Step {index}: {key} {state['state']} → {desired}")
    control_label = key.replace("_", " ")
    present(
        f"Confirm only if the station is attended and {control_label} "
        "is safe to change."
    )
    if (
        services.prompt(
            "Type 1 to authorize this single action: ", choices=("1",)
        ).strip()
        != "1"
    ):
        row["outcome"] = "skipped"
        row["reason"] = "authorization not granted"
        checkpoint()
        return None
    row["pre_state"] = state["state"]
    row["session_generation"] = generation
    row["authorized"] = True
    try:
        capture = api.websocket(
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
    except HAAPIError:
        row["prewrite_trace_failed"] = True
        raise
    if (
        not isinstance(capture, dict)
        or capture.get("schema_version") != 2
        or not isinstance(capture.get("capture_id"), str)
    ):
        row["reason"] = "trace start was not validated"
        checkpoint()
        return None
    return capture["capture_id"]


def _record_output_trace_result(
    api: HAClient,
    args: argparse.Namespace,
    scenario: Any,
    output_dir: Path,
    entry_id: str,
    run_id: str,
    declaration: Mapping[str, Any],
    capture_id: str,
    trace: dict[str, Any],
    key: str,
    freshness_key: str,
    settings_control: bool,
    generation: int,
    desired: Any,
    state: Mapping[str, Any],
    action_submitted: bool,
    observed_caps: Mapping[str, Any] | None,
    post: dict[str, Any],
    row: dict[str, Any],
    services: SuiteServices,
    checkpoint: Callable[[], None],
) -> None:
    services.validate_trace_result(
        trace,
        run_id=run_id,
        scenario_id=scenario.id,
        capture_id=capture_id,
        requested_route=args.route,
        expected_version=2,
    )
    trace_dir = output_dir / "traces" / declaration["id"]
    trace_dir.parent.mkdir(mode=0o700, exist_ok=True)
    trace_dir.mkdir(mode=0o700, exist_ok=False)
    services.save_private_trace(trace_dir, trace)
    row["trace"] = f"traces/{declaration['id']}"
    tx = services.correlate_transaction(
        trace,
        expected_generation=generation,
        kind="settings" if settings_control else "output",
    )
    row["transaction"] = tx
    after_caps = observed_caps or api.hil_capabilities(entry_id)
    physical = services.prompt(
        "Physical outcome: 1=yes, 2=no, 3=unable to observe: ",
        choices=("1", "2", "3"),
        default="3",
    ).strip()
    physical_outcome = {"1": "yes", "2": "no", "3": "unable_to_observe"}.get(physical)
    route_verified = services.route_matches_request(
        args.route, trace.get("observed_route")
    )
    telemetry_matches = (
        after_caps.get("session_generation") == generation
        and after_caps.get(freshness_key) is True
        and after_caps.get("pending_transaction") is False
        and post.get("available") is True
        and post.get("state") == desired
    )
    row.update(
        {
            "post_state": post.get("state"),
            "physical_outcome": physical_outcome,
            "route": trace.get("observed_route"),
            "causal_limit": "device transaction IDs are unavailable; convergence is not causal proof",
        }
    )
    row["outcome"] = services.verdict(
        telemetry_matches=telemetry_matches,
        telemetry_contradictory=post.get("available") is True
        and post.get("state") not in (desired, state["state"]),
        physical_outcome=physical_outcome,
        route_verified=route_verified,
        trace_complete=trace.get("complete") is True,
        action_submitted=action_submitted,
        transaction_confirmed=tx is not None,
    )
    checkpoint()
    present("Step outcome:", row["outcome"])


def _execute_output_suite(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    environment: dict[str, Any],
    output_dir: Path,
    run_id: str,
    services: SuiteServices,
) -> int:
    """Run the bounded AC cycle, requiring separate consent for each write."""
    requested_scenario = getattr(args, "scenario_id", None) or "output_ac_cycle"
    scenario = _select_output_scenario(services, requested_scenario)
    if scenario is None:
        raise HAAPIError("Unknown output scenario")
    entry_id = device.config_entry_id
    steps: list[dict[str, Any]] = []
    fingerprint = services.device_fingerprint(run_id, device, api.origin, args.route)

    def checkpoint() -> None:
        services.write_scenario_progress(
            output_dir, run_id, scenario.id, fingerprint, steps
        )

    if args.non_interactive or entry_id is None or device.entry_state != "loaded":
        steps.append(
            {
                "scenario_id": scenario.id,
                "step_id": "output_preflight",
                "outcome": "not_applicable",
                "reason": "interactive authorization or loaded entry unavailable",
            }
        )
        checkpoint()
        present(
            "Output scenario blocked: interactive authorization and a loaded entry are required"
        )
        return 2

    present("Scenario:", scenario.title)
    present("Device:", device.model)
    for index, declaration in enumerate(scenario.steps, start=1):
        key = declaration["target"]
        desired = declaration["expected"]
        if not isinstance(key, str):
            steps.append(
                {
                    "step_id": declaration["id"],
                    "outcome": "not_applicable",
                    "reason": "output control target is unavailable",
                }
            )
            checkpoint()
            return 2
        settings_control = key in {"eco_mode", "car_charger"}
        freshness_key = "settings_fresh" if settings_control else "status_fresh"
        capability_key = (
            "write_settings_controls" if settings_control else "write_output_controls"
        )
        entity_id = device.control_entities.get(key)
        row: dict[str, Any] = {
            "step_id": declaration["id"],
            "target": key,
            "expected": desired,
            "outcome": "inconclusive",
        }
        steps.append(row)
        try:
            caps: Mapping[str, Any] = api.hil_capabilities(entry_id)
            generation = caps.get("session_generation")
            state = (
                api.control_state(key, entity_id) if entity_id else {"available": False}
            )
            if not _output_preflight_is_safe(
                caps,
                state,
                generation,
                key,
                desired,
                entity_id,
                freshness_key,
                capability_key,
            ):
                row["reason"] = "live capability or expected pre-state check failed"
                checkpoint()
                present("Step", index, "blocked by live preflight")
                break
            entity_id = cast(str, entity_id)
            generation = cast(int, generation)
            capture_id = _authorize_and_start_output_trace(
                api,
                args,
                services,
                entry_id,
                run_id,
                scenario,
                index,
                key,
                desired,
                state,
                generation,
                row,
                checkpoint,
            )
            if capture_id is None:
                break
            capture_result = _execute_started_output_capture(
                api,
                services,
                entry_id,
                key,
                entity_id,
                desired,
                generation,
                freshness_key,
                capability_key,
                declaration["timeout_seconds"],
                capture_id,
                state,
                row,
                checkpoint,
            )
            if capture_result is None:
                break
            action_submitted, observed_caps, post, trace = capture_result
            _record_output_trace_result(
                api,
                args,
                scenario,
                output_dir,
                entry_id,
                run_id,
                declaration,
                capture_id,
                trace,
                key,
                freshness_key,
                settings_control,
                generation,
                desired,
                state,
                action_submitted,
                observed_caps,
                post,
                row,
                services,
                checkpoint,
            )
            if row["outcome"] != "pass":
                break
        except HAAPIError, OSError, EOFError, KeyboardInterrupt:
            if not str(row.get("reason", "")).startswith("live pre-write recheck"):
                row["reason"] = (
                    "operation interrupted or evidence incomplete; no automatic retry"
                )
            checkpoint()
            present(
                "Step inconclusive; inspect the station and restore it manually if needed"
            )
            break
    return _finish_output_suite(
        api,
        args,
        device,
        scenario,
        output_dir,
        run_id,
        steps,
        entry_id,
        services,
        checkpoint,
    )


def _finish_output_suite(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    scenario: Scenario,
    output_dir: Path,
    run_id: str,
    steps: list[dict[str, Any]],
    entry_id: str,
    services: SuiteServices,
    checkpoint: Any,
) -> int:
    if (
        _restore_output_state(
            api,
            args,
            device,
            scenario,
            output_dir,
            run_id,
            steps,
            entry_id,
            services,
            checkpoint,
        )
        == 2
    ):
        return 2
    restoration_passed = bool(steps and steps[-1].get("cleanup_outcome") == "pass")
    if (len(steps) < len(scenario.steps) and not restoration_passed) or (
        steps and steps[-1].get("outcome") != "pass"
    ):
        if not restoration_passed:
            present(
                "Check the output physically and restore its intended state manually if needed."
            )
    present("Private scenario results saved to:", run_root(output_dir))
    return (
        0
        if len(steps) == len(scenario.steps)
        and all(s.get("outcome") == "pass" for s in steps)
        else 2
    )
