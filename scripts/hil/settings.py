"""Guided HIL settings scenario execution."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .api import HAAPIError, HAClient
from .settings_write import _execute_settings_write
from .capabilities import feature_write_authorized
from .discovery import Device
from .interaction import present
from .suite_runtime import SuiteServices


def _restore_after_ambiguous_settings_write(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
    scenario: Any,
    key: str,
    entity_id: str,
    initial: str,
    first_target: str,
    session_generation: int,
    entry_id: str,
    caps: Mapping[str, Any],
    change: dict[str, Any],
    checkpoint_step: Any,
    services: SuiteServices,
) -> int | None:
    if change.get("outcome") != "pass":
        # A service response can be lost after the setting changed. Offer one
        # separately authorized, traced restoration only when fresh state and
        # a clear transaction slot still prove that the changed value is live.
        if change.get("service_attempted") is True:
            change["cleanup_status"] = "checking_live_state"
            checkpoint_step(change)
            cleanup_caps: Mapping[str, Any]
            try:
                cleanup_caps = api.hil_capabilities(entry_id)
                cleanup_state = api.control_state(key, entity_id)
            except HAAPIError:
                cleanup_caps = {}
                cleanup_state = {"available": False, "state": None}
            can_restore = (
                cleanup_caps.get("verified") is True
                and cleanup_caps.get("identity_conflicted") is False
                and cleanup_caps.get("connected") is True
                and cleanup_caps.get("status_fresh") is True
                and cleanup_caps.get("settings_fresh") is True
                and cleanup_caps.get("pending_transaction") is False
                and cleanup_caps.get("session_generation") == caps["session_generation"]
                and feature_write_authorized(
                    cleanup_caps, key, "write_settings_controls"
                )
                and cleanup_state.get("available") is True
            )
            if can_restore and cleanup_state.get("state") == initial:
                change["cleanup_status"] = "original_state_confirmed_no_restore_needed"
                checkpoint_step(change)
            elif can_restore and cleanup_state.get("state") == first_target:
                change["cleanup_status"] = "awaiting_restoration_authorization"
                checkpoint_step(change)
                change["cleanup_authorization"] = "pending"
                checkpoint_step(change)
                try:
                    cleanup_authorized = (
                        services.prompt(
                            f"Fresh telemetry confirms {key} changed despite incomplete "
                            f"evidence. Type 1 to authorize one traced restoration to "
                            f"{initial}: ",
                            choices=("1",),
                        ).strip()
                        == "1"
                    )
                except EOFError, KeyboardInterrupt:
                    cleanup_authorized = False
                if cleanup_authorized:
                    change["cleanup_authorization"] = "granted"
                    change["cleanup_status"] = "restoration_authorized"
                    checkpoint_step(change)
                    restoration = _execute_settings_write(
                        api,
                        args,
                        device,
                        output_dir,
                        run_id,
                        scenario,
                        key,
                        entity_id,
                        initial,
                        first_target,
                        session_generation,
                        "restore_after_ambiguous_write",
                        checkpoint_step,
                        services,
                    )
                    change["cleanup_status"] = (
                        "restoration_confirmed"
                        if restoration.get("outcome") == "pass"
                        else "restoration_inconclusive"
                    )
                    checkpoint_step(change)
                    if restoration.get("outcome") == "pass":
                        present(
                            "Ambiguous settings action was restored; the original "
                            "scenario remains inconclusive"
                        )
                else:
                    change["cleanup_authorization"] = "declined"
                    change["cleanup_status"] = "restoration_authorization_declined"
                    checkpoint_step(change)
            else:
                change["cleanup_status"] = "manual_inspection_required"
                change["cleanup_reason"] = (
                    "fresh same-session state did not prove the original or "
                    "requested value with no transaction pending"
                )
                checkpoint_step(change)
        present("Settings change inconclusive; inspect and restore manually if needed")
        return 2
    return None


def _settings_preflight_reasons(
    caps: Mapping[str, Any], state: Mapping[str, Any], key: str
) -> tuple[list[str], bool]:
    reasons: list[str] = []
    if caps.get("verified") is not True:
        reasons.append("installed integration identity is not verified")
    if caps.get("identity_conflicted") is not False:
        reasons.append("device identity is conflicting or unavailable")
    if caps.get("connected") is not True:
        reasons.append("device is not connected")
    if caps.get("pending_transaction") is not False:
        reasons.append("a BLE transaction is pending")
    if caps.get("status_fresh") is not True or caps.get("settings_fresh") is not True:
        reasons.append(
            "settings/status telemetry is missing or stale; refresh telemetry"
        )
    if type(caps.get("session_generation")) is not int:
        reasons.append("same-session generation evidence is unavailable")
    if state.get("available") is not True:
        reasons.append(
            "control is unavailable; verify the entity is enabled and settings are fresh"
        )
    capability_ok = feature_write_authorized(caps, key, "write_settings_controls")
    runtime_unavailable = False
    if caps.get("schema_version") == 2:
        feature_facts = caps.get("features")
        feature_record = (
            feature_facts.get(key) if isinstance(feature_facts, dict) else None
        )
        unsupported_capability = isinstance(feature_record, dict) and (
            feature_record.get("production_authorized") is False
            or feature_record.get("physical_presence") == "absent"
        )
        runtime_unavailable = (
            isinstance(feature_record, dict)
            and feature_record.get("production_authorized") is True
            and feature_record.get("physical_presence") == "present"
            and feature_record.get("runtime_ready") is False
        )
    else:
        reported_capabilities = caps.get("capabilities")
        unsupported_capability = (
            isinstance(reported_capabilities, dict)
            and "write_settings_controls" in reported_capabilities
            and reported_capabilities.get("write_settings_controls") is False
        )
    if not capability_ok:
        if runtime_unavailable:
            reasons.append(
                "settings control is supported but not runtime-ready; refresh telemetry and retry"
            )
        elif unsupported_capability:
            reasons.append(
                "settings write capability is explicitly unsupported or unauthorized"
            )
        else:
            reasons.append("settings write capability is unavailable or unverified")
    return reasons, unsupported_capability


def _resolve_settings_transition(
    key: str,
    target: Any,
    entity_id: str | None,
    caps: Mapping[str, Any],
    state: Mapping[str, Any],
    preflight: dict[str, Any],
    checkpoint: Any,
    services: SuiteServices,
) -> tuple[Any, Any, int] | int:
    initial_value = state.get("state")
    if entity_id is None or not isinstance(initial_value, str):
        preflight["reason"] = "control entity or current setting is unavailable"
        checkpoint()
        present("Settings preflight blocked:", preflight["reason"])
        return 2
    session_generation = caps.get("session_generation")
    if type(session_generation) is not int:
        preflight["reason"] = "same-session generation evidence is unavailable"
        checkpoint()
        present("Settings preflight blocked:", preflight["reason"])
        return 2
    initial = initial_value
    first_target = target
    if initial == target:
        if key == "eco_mode":
            options = state.get("options")
            reverse = "off" if target == "on" else "on"
            if not isinstance(options, list) or reverse not in options:
                preflight.update(
                    {
                        "current_value": initial,
                        "first_transition": None,
                        "restoration_value": initial,
                        "outcome": "skipped",
                        "reason": f"ECO is already {initial}; safe reversal requires the supported option {reverse}",
                    }
                )
                checkpoint()
                present(f"Settings preflight skipped: {preflight['reason']}")
                return 2
            first_target = reverse
        else:
            preflight.update(
                {
                    "current_value": initial,
                    "first_transition": None,
                    "restoration_value": initial,
                    "outcome": "skipped",
                    "reason": f"{key} is already {initial}; no safe alternative is declared; change it to a supported value other than {target} and rerun",
                }
            )
            checkpoint()
            present(f"Settings preflight skipped: {preflight['reason']}")
            return 2
    if not services.control_value_available(key, state, first_target):
        preflight.update(
            {
                "current_value": initial,
                "first_transition": first_target,
                "restoration_value": initial,
                "outcome": "not_applicable",
                "reason": f"requested transition {first_target} is not among the control's supported values",
            }
        )
        checkpoint()
        present(f"Settings preflight blocked: {preflight['reason']}")
        return 2
    preflight.update(
        {
            "current_value": initial,
            "first_transition": first_target,
            "restoration_value": initial,
            "outcome": "pass",
        }
    )
    checkpoint()
    return initial, first_target, session_generation


def _execute_settings_suite(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
    services: SuiteServices,
) -> int:
    """Run one explicitly selected setting and offer a guarded restoration."""
    scenario_id = getattr(args, "scenario_id", None)
    scenario = next(
        (
            item
            for item in services.load_scenarios()
            if item.id == scenario_id and item.suite == "settings"
        ),
        None,
    )
    if scenario is None:
        raise HAAPIError("Select a declared settings scenario with --scenario-id")
    entry_id = device.config_entry_id
    fingerprint = services.device_fingerprint(run_id, device, api.origin, args.route)
    steps: list[dict[str, Any]] = []

    def checkpoint() -> None:
        services.write_scenario_progress(
            output_dir, run_id, scenario.id, fingerprint, steps
        )

    def checkpoint_step(row: dict[str, Any]) -> None:
        if not any(existing is row for existing in steps):
            steps.append(row)
        checkpoint()

    if args.non_interactive or entry_id is None or device.entry_state != "loaded":
        steps.append(
            {
                "step_id": "settings_preflight",
                "outcome": "not_applicable",
                "reason": "interactive authorization or loaded entry unavailable",
            }
        )
        checkpoint()
        return 2
    declaration = scenario.steps[0]
    key = declaration["target"]
    if not isinstance(key, str):
        present("Settings preflight blocked: control target is unavailable")
        return 2
    entity_id = device.control_entities.get(key)
    caps: Mapping[str, Any]
    try:
        caps = api.hil_capabilities(entry_id)
        state = api.control_state(key, entity_id) if entity_id else {"available": False}
    except HAAPIError:
        caps = {}
        state = {"available": False, "state": None, "options": []}
    target = declaration["expected"]
    preflight: dict[str, Any] = {
        "step_id": "settings_preflight",
        "target": key,
        "requested_value": target,
        "current_value": (
            state.get("state") if state.get("available") is True else "unavailable"
        ),
        "first_transition": target,
        "restoration_value": (
            state.get("state") if state.get("available") is True else "unavailable"
        ),
        "outcome": "inconclusive",
    }
    steps.append(preflight)
    checkpoint()
    reasons, unsupported_capability = _settings_preflight_reasons(caps, state, key)
    if reasons:
        preflight.update({"reason": "; ".join(reasons)})
        if unsupported_capability:
            preflight["outcome"] = "not_applicable"
        checkpoint()
        present(
            f"Preflight {key}: current={preflight['current_value']}, "
            f"requested={target}, first transition={preflight['first_transition']}, "
            f"restoration={preflight['restoration_value']}"
        )
        present(f"Settings preflight blocked: {preflight['reason']}")
        return 2
    resolved = _resolve_settings_transition(
        key, target, entity_id, caps, state, preflight, checkpoint, services
    )
    if isinstance(resolved, int):
        return resolved
    assert entity_id is not None
    initial, first_target, session_generation = resolved
    present(f"Setting scenario: {scenario.title}")
    present(
        f"Preflight {key}: current={initial}, requested={target}, "
        f"first transition={first_target}, restoration={initial}"
    )
    try:
        authorized = services.prompt(
            f"Type 1 to authorize the single settings change {initial} -> {first_target}: ",
            choices=("1",),
        ).strip()
    except EOFError, KeyboardInterrupt:
        authorized = ""
    if authorized != "1":
        preflight["authorization"] = "declined"
        preflight["outcome"] = "skipped"
        preflight["reason"] = (
            "first settings write authorization declined; no write attempted"
        )
        checkpoint()
        present(preflight["reason"])
        return 2
    preflight["authorization"] = "granted"
    checkpoint()
    change = _execute_settings_write(
        api,
        args,
        device,
        output_dir,
        run_id,
        scenario,
        key,
        entity_id,
        first_target,
        initial,
        session_generation,
        declaration["id"],
        checkpoint_step,
        services,
    )
    ambiguous_result = _restore_after_ambiguous_settings_write(
        api,
        args,
        device,
        output_dir,
        run_id,
        scenario,
        key,
        entity_id,
        initial,
        first_target,
        session_generation,
        entry_id,
        caps,
        change,
        checkpoint_step,
        services,
    )
    if ambiguous_result is not None:
        return ambiguous_result
    preflight["restoration_authorization"] = "pending"
    checkpoint()
    try:
        restore_authorized = services.prompt(
            "Type 1 to authorize restoring the original setting: ", choices=("1",)
        ).strip()
    except EOFError, KeyboardInterrupt:
        restore_authorized = ""
    if restore_authorized != "1":
        preflight["restoration_authorization"] = "declined"
        checkpoint()
        steps.append(
            {
                "step_id": "restore_original",
                "target": key,
                "expected": initial,
                "outcome": "skipped",
                "reason": "restoration not authorized; manual restoration may be needed",
            }
        )
        checkpoint()
        present("Restore the original setting manually when safe")
        return 2
    preflight["restoration_authorization"] = "granted"
    checkpoint()
    restoration = _execute_settings_write(
        api,
        args,
        device,
        output_dir,
        run_id,
        scenario,
        key,
        entity_id,
        initial,
        first_target,
        session_generation,
        "restore_original",
        checkpoint_step,
        services,
    )
    if restoration.get("outcome") != "pass":
        present("Setting restoration inconclusive; inspect and restore manually")
        return 2
    present("Setting changed and restored with fresh same-session evidence")
    return 0
