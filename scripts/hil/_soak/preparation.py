"""Preflight and resume-state validation for guided soak runs."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from collections.abc import Callable

from ..api import HAAPIError, HAClient, HILCapabilities
from ..discovery import Device
from ..interaction import present
from ..suite_runtime import SuiteServices


@dataclass(slots=True)
class SoakPreparation:
    is_short: bool
    label: str
    scenario: Any
    parameters: dict[str, Any]
    entry_id: str
    steps: list[dict[str, Any]]
    checkpoint: Callable[[], None]
    sample_file_index: int
    segment_number: int
    baseline: HILCapabilities


def _validate_resume_steps(
    steps: list[dict[str, Any]], label: str, checkpoint: Callable[[], None]
) -> None:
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
    steps[-1]["outcome"] = "inconclusive"
    steps[-1]["restart_discontinuity"] = True
    steps[-1]["reason"] = "process restart leaves an unobserved time gap"
    checkpoint()


def _fresh_baseline(
    api: HAClient,
    args: argparse.Namespace,
    entry_id: str,
    label: str,
    services: SuiteServices,
    is_short: bool,
) -> HILCapabilities | None:
    try:
        baseline = api.hil_capabilities(entry_id)
    except HAAPIError:
        present(f"Cannot verify device status; {label.lower()} not started")
        return None
    settings_options = baseline.get("settings_options")
    if not is_short:
        if settings_options is None:
            present("Cannot verify settings keepalive; soak not started")
            return None
        if not baseline["capabilities"]["write_settings_keepalive"]:
            present(
                "Settings keepalive is not supported for this device; soak not started"
            )
            return None
    while (
        not is_short
        and settings_options is not None
        and not settings_options["keepalive_enabled"]
    ):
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
            f"Current interval: {settings_options['keepalive_interval_seconds']:g}s; "
            f"settings-stale timeout: {settings_options['stale_timeout_seconds']:g}s. "
            "Keep the interval below the timeout; shorter intervals increase BLE traffic."
        )
        if getattr(args, "allow_keepalive_disabled", False):
            present(
                "Proceeding with keepalive disabled by explicit override; a "
                "station cutoff can interrupt this soak."
            )
            break
        if args.non_interactive:
            present("Activate keepalive, then run soak-24h again.")
            return None
        try:
            services.prompt(
                "After enabling settings keepalive in Home Assistant, press Enter to check again: ",
                choices=("",),
                default="",
            )
        except KeyboardInterrupt, EOFError:
            present("Soak not started; settings keepalive is still unverified.")
            return None
        try:
            baseline = api.hil_capabilities(entry_id)
        except HAAPIError:
            present("Cannot verify settings keepalive; soak not started")
            return None
        settings_options = baseline.get("settings_options")
        if settings_options is None:
            present("Cannot verify settings keepalive; soak not started")
            return None
        if not baseline["capabilities"]["write_settings_keepalive"]:
            present(
                "Settings keepalive is not supported for this device; soak not started"
            )
            return None
    return baseline


def prepare_soak(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
    services: SuiteServices,
    resume_state: dict[str, Any] | None,
) -> SoakPreparation | None:
    """Validate continuation state and establish a fresh safe baseline."""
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
        return None

    if resume_state is not None:
        _validate_resume_steps(steps, label, checkpoint)

    sample_file_index = 1
    if steps:
        stored_index = steps[-1].get("sample_file_index", 1)
        if type(stored_index) is not int or stored_index < 1:
            raise HAAPIError("Soak checkpoint sample rotation state is invalid")
        sample_file_index = stored_index
    segment_number = 1 + max((int(step.get("segment", 0)) for step in steps), default=0)
    baseline = _fresh_baseline(api, args, entry_id, label, services, is_short)
    if baseline is None:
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
                "step_id": "soak_segment",
                "segment": segment_number,
                "outcome": "inconclusive",
                "reason": "verified fresh connected baseline unavailable",
                "restart_discontinuity": resume_state is not None,
            }
        )
        checkpoint()
        return None

    return SoakPreparation(
        is_short=is_short,
        label=label,
        scenario=scenario,
        parameters=parameters,
        entry_id=entry_id,
        steps=steps,
        checkpoint=checkpoint,
        sample_file_index=sample_file_index,
        segment_number=segment_number,
        baseline=baseline,
    )


def soak_timing(
    run_started: float, parameters: dict[str, Any], is_short: bool
) -> tuple[int, float | None]:
    """Return trace count and the bounded runtime deadline for this soak mode."""
    trace_required = (
        parameters["duration_seconds"] // parameters["trace_interval_seconds"]
    )
    runtime_deadline = (
        run_started + parameters["duration_seconds"] + 600 if is_short else None
    )
    return trace_required, runtime_deadline
