"""Prepare and persist the attended recovery action before observation."""

from __future__ import annotations

import argparse
from datetime import UTC
from pathlib import Path
from typing import Any
from collections.abc import Callable

from .api import HAAPIError, HAClient
from .discovery import Device
from .interaction import present
from .scenarios import Scenario
from .suite_runtime import SuiteServices

_VERIFIED_ROUTES = {"local_adapter", "active_proxy"}


def _print_reconnect_instructions(observed_route: str) -> None:
    """Explain a safe manual interruption for the currently observed route."""
    present("Manual BLE reconnect test (observed route: " + observed_route + ")")
    present(
        "Goal: interrupt HA's connection to this station, then restore the same route."
    )
    if observed_route == "active_proxy":
        present(
            "Temporarily make the connected ESPHome Bluetooth Proxy unavailable "
            "(for example, power-cycle the proxy), restore it, and verify HA "
            "reconnects through active_proxy. Do not turn off the station or "
            "toggle its Bluetooth as a substitute for a proxy outage."
        )
    elif observed_route == "local_adapter":
        present("Physical USB removal is not required for a local_adapter test.")
        present(
            "On the Linux/BlueZ system that owns HA's adapter, use "
            "bluetoothctl list, then select <controller-address> and show. "
            "Run power off, wait for HA to detect the disconnect, then power on."
        )
        present(
            "This disrupts every device using that controller. For HA Container "
            "it is usually the host; for a VM use the guest that owns the passed- "
            "through controller. These commands may not be available in HA OS "
            "or arbitrary SSH add-ons. If you cannot control the HA adapter "
            "safely, skip."
        )
    else:
        present(
            "The connected route is not verified. Use only a route-neutral "
            "interruption that you can safely observe and restore; do not infer "
            "a route from --route or scanner availability. Otherwise skip."
        )


def _prepare_recovery_action(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
    services: SuiteServices,
    scenario: Scenario,
    entry_id: str,
    guided_reconnect_required: bool,
    fingerprint: str,
    steps: list[dict[str, Any]],
    run_started: float,
    resume_state: dict[str, Any] | None,
    checkpoint: Callable[[], None],
    prompt: Callable[..., str],
) -> tuple[int, str, dict[str, Any]] | None:
    """Validate/resume the checkpoint and persist the operator's recovery action."""
    if resume_state is None:
        try:
            baseline = api.hil_capabilities(entry_id)
        except HAAPIError:
            steps.append(
                {
                    "step_id": "baseline",
                    "outcome": "inconclusive",
                    "reason": "runtime capability snapshot unavailable",
                }
            )
            checkpoint()
            return None
        if (
            baseline["verified"] is not True
            or baseline["identity_conflicted"]
            or baseline["connected"] is not True
            or baseline["status_fresh"] is not True
            or type(baseline["session_generation"]) is not int
        ):
            steps.append(
                {
                    "step_id": "baseline",
                    "outcome": "not_applicable",
                    "reason": "verified connected fresh baseline is unavailable",
                }
            )
            checkpoint()
            present("Recovery suite blocked: no verified, connected, fresh baseline")
            return None
        generation = baseline["session_generation"]
        observed_route = baseline.get("observed_route", "unverified")
        steps.append(
            {
                "step_id": "baseline",
                "outcome": "pass",
                "session_generation": generation,
                "observed_route": observed_route,
                "connected": True,
                "status_fresh": True,
                "utc": services.datetime.now(UTC).isoformat(),
                "elapsed_ms": int((services.monotonic() - run_started) * 1000),
            }
        )
        checkpoint()
    else:
        baseline_steps = [step for step in steps if step.get("step_id") == "baseline"]
        action_steps = [
            step for step in steps if step.get("step_id") == "operator_action"
        ]
        baseline_step = baseline_steps[0] if len(baseline_steps) == 1 else None
        action_step = action_steps[0] if len(action_steps) == 1 else None
        previous_observations = [
            step for step in steps if step.get("step_id") == "recovered_session"
        ]
        if (
            any(
                step.get("step_id")
                not in {
                    "baseline",
                    "operator_action",
                    "recovered_session",
                    "interrupted",
                    "resume",
                }
                for step in steps
            )
            or baseline_step is None
            or baseline_step.get("outcome") != "pass"
            or type(baseline_step.get("session_generation")) is not int
            or baseline_step["session_generation"] < 1
            or action_step is None
            or action_step.get("outcome") != "pass"
            or not isinstance(action_step.get("action"), str)
            or action_step["action"]
            not in {
                "route interruption and restoration",
                "vendor-app contention",
                "Home Assistant or integration reload/upgrade",
            }
            or action_step.get("operator_confirmed") is not True
            or action_step.get("action") == "route interruption and restoration"
            and (
                action_step.get("disconnect_observed") is not True
                or action_step.get("restoration_confirmed") is not True
            )
            or guided_reconnect_required
            and action_step.get("action") != "route interruption and restoration"
            or any(
                step.get("outcome") != "inconclusive" for step in previous_observations
            )
        ):
            raise HAAPIError("Checkpoint is not safely resumable")
        generation = baseline_step["session_generation"]
        observed_route = baseline_step.get("observed_route", "unverified")
        if observed_route not in {*_VERIFIED_ROUTES, "unverified"}:
            observed_route = "unverified"
        steps.append(
            {
                "step_id": "resume",
                "outcome": "inconclusive",
                "utc": services.datetime.now(UTC).isoformat(),
                "elapsed_ms": int((services.monotonic() - run_started) * 1000),
                "clock_discontinuity": True,
                "reason": "process restart creates an unobserved interval",
            }
        )
        checkpoint()

    if resume_state is None:
        present("Select the manual recovery action you will perform:")
        if guided_reconnect_required:
            _print_reconnect_instructions(observed_route)
            present("  1. Interrupt and restore the selected BLE route")
            choices = {"1": "route interruption and restoration"}
            prompt_text = "Action [1], or 0 to skip: "
        else:
            _print_reconnect_instructions(observed_route)
            present("  1. Interrupt and restore the selected BLE route")
            present("  2. Use vendor-app contention, then close the app")
            present("  3. Reload or upgrade Home Assistant / the integration")
            choices = {
                "1": "route interruption and restoration",
                "2": "vendor-app contention",
                "3": "Home Assistant or integration reload/upgrade",
            }
            prompt_text = "Action [1-3], or 0 to skip: "
        choice = prompt(prompt_text, choices=tuple(choices) + ("0",), default="0")
        action = choices.get(choice)
        if action is None:
            steps.append(
                {
                    "step_id": "operator_action",
                    "outcome": "skipped",
                    "reason": "operator declined or selected no action",
                }
            )
            checkpoint()
            return None
        present("The runner will not perform this action. Keep the station attended.")
        if action == "route interruption and restoration":
            present(
                "This tests the Home Assistant-to-station BLE route. It does not "
                "test a device Bluetooth toggle or an HA reload. A failover to "
                "another route does not prove recovery of the original route."
            )
            present(
                "First interrupt the selected route and leave it unavailable. "
                "The runner will poll Home Assistant for an explicit disconnected "
                "snapshot before asking you to restore it."
            )
            if (
                prompt(
                    "Type 1 when the route is interrupted and remains down: ",
                    choices=("1",),
                )
                != "1"
            ):
                steps.append(
                    {
                        "step_id": "operator_action",
                        "outcome": "skipped",
                        "action": action,
                        "reason": "operator did not confirm the interruption phase",
                    }
                )
                checkpoint()
                return None
            disconnect_deadline = (
                services.monotonic() + scenario.steps[2]["timeout_seconds"]
            )
            disconnect_observed = False
            try:
                while services.monotonic() < disconnect_deadline:
                    try:
                        snapshot = api.hil_capabilities(entry_id)
                    except HAAPIError:
                        snapshot = None
                    if (
                        isinstance(snapshot, dict)
                        and snapshot.get("connected") is False
                    ):
                        disconnect_observed = True
                        break
                    remaining = disconnect_deadline - services.monotonic()
                    if remaining > 0:
                        services.sleep(min(2, remaining))
            except KeyboardInterrupt:
                steps.append(
                    {
                        "step_id": "operator_action",
                        "outcome": "inconclusive",
                        "action": action,
                        "operator_confirmed": False,
                        "disconnect_observed": False,
                        "reason": "operator interrupted the bounded outage observation",
                    }
                )
                checkpoint()
                present("Outage observation interrupted; private checkpoint saved")
                return None
            if not disconnect_observed:
                steps.append(
                    {
                        "step_id": "operator_action",
                        "outcome": "inconclusive",
                        "action": action,
                        "operator_confirmed": False,
                        "disconnect_observed": False,
                        "reason": (
                            "Home Assistant did not report an explicit disconnected "
                            "state before the bounded interruption wait expired; "
                            "keep the route state safe and rerun only after it is restored"
                        ),
                        "utc": services.datetime.now(UTC).isoformat(),
                        "elapsed_ms": int((services.monotonic() - run_started) * 1000),
                    }
                )
                checkpoint()
                present(
                    "Inconclusive: no explicit HA disconnected snapshot was observed; "
                    "restore the route safely; the interruption is not qualified."
                )
                return None
            action_step = {
                "step_id": "operator_action",
                "outcome": "inconclusive",
                "action": action,
                "operator_confirmed": False,
                "disconnect_observed": True,
                "interruption_observed": True,
                "observed_connected": False,
                "utc": services.datetime.now(UTC).isoformat(),
                "elapsed_ms": int((services.monotonic() - run_started) * 1000),
            }
            steps.append(action_step)
            checkpoint()
            if (
                prompt("Type 1 after restoring the same BLE route: ", choices=("1",))
                != "1"
            ):
                action_step["reason"] = "operator did not confirm route restoration"
                checkpoint()
                return None
            action_step["outcome"] = "pass"
            action_step["operator_confirmed"] = True
            action_step["restoration_confirmed"] = True
            checkpoint()
        elif (
            prompt(
                "Type 1 after you have completed the selected action: ",
                choices=("1",),
            )
            != "1"
        ):
            steps.append(
                {
                    "step_id": "operator_action",
                    "outcome": "skipped",
                    "action": action,
                    "reason": "operator did not confirm completion",
                }
            )
            checkpoint()
            return None
        if action != "route interruption and restoration":
            action_step = {
                "step_id": "operator_action",
                "outcome": "pass",
                "action": action,
                "operator_confirmed": True,
                "utc": services.datetime.now(UTC).isoformat(),
                "elapsed_ms": int((services.monotonic() - run_started) * 1000),
            }
        if action_step is None:
            raise HAAPIError("Recovery action checkpoint is unavailable")
        if action == "vendor-app contention":
            present(
                "Report only what happened in the official app; no recording is requested."
            )
            present("  1. Could not connect")
            present("  2. Connected")
            present("  3. Unable or unwilling to test")
            app_result = prompt("App result [1-3]: ", choices=("1", "2", "3"))
            action_step["operator_app_result"] = {
                "1": "could_not_connect",
                "2": "connected",
                "3": "unable_or_unwilling",
            }.get(app_result, "unable_or_unwilling")
        if action != "route interruption and restoration":
            steps.append(action_step)
        checkpoint()
    else:
        present("Resuming observation only; no operator action will be repeated.")

    if action_step is None:
        raise HAAPIError("Recovery action checkpoint is unavailable")
    return generation, observed_route, action_step
