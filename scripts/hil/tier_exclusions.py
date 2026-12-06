"""Fresh preflight and operator exclusion flow for ineligible tier steps."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any

from .api import HAAPIError, HAClient
from .discovery import Device, find_devices
from .tier_runtime import ExclusionOutcome, TierExecutionServices


def execute_excluded_step(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    environment: dict[str, Any],
    output_dir: Path,
    run_id: str,
    plan: dict[str, Any],
    planned: dict[str, Any],
    step_id: str,
    capabilities: Mapping[str, Any] | None,
    features: dict[str, Any],
    runtime_controls: dict[str, Any],
    overall: int,
    execution: dict[str, Any],
    tier_services: TierExecutionServices,
) -> ExclusionOutcome:
    from .guided import build_tier_plan

    current_capabilities = None
    current_controls = dict(runtime_controls)
    current_step = {
        **planned,
        "action": "write",
        "eligibility": "blocked",
        "safe_disable_proof": None,
        "reasons": ["fresh exclusion preflight could not be established"],
    }
    try:
        registry_reader = getattr(api, "discovery", None)
        capability_reader = getattr(api, "hil_capabilities", None)
        if (
            device.config_entry_id is None
            or not callable(registry_reader)
            or not callable(capability_reader)
        ):
            raise HAAPIError("Entry-scoped capability refresh is unavailable")
        entities, registry_devices, _manifest, entries = registry_reader()
        current_devices = find_devices(entities, registry_devices, entries)
        matching_devices = [
            current_device
            for current_device in current_devices
            if current_device.device_id == device.device_id
            and current_device.config_entry_id == device.config_entry_id
        ]
        if len(matching_devices) != 1:
            raise HAAPIError("Selected device registry mapping is no longer unique")
        current_device = matching_devices[0]
        current_capabilities = capability_reader(device.config_entry_id)
        current_controls = tier_services.scenario_controls(
            api, current_device, current_capabilities
        )
        plan_device = plan.get("device", {})
        current_plan = build_tier_plan(
            plan.get("requested_tier", "gold"),
            current_capabilities,
            current_controls,
            observed_route=(
                plan_device.get("verified_route")
                if isinstance(plan_device, dict)
                else None
            ),
            build_provenance=(
                plan_device.get("build_provenance", {})
                if isinstance(plan_device, dict)
                else {}
            ),
            inventory_preflight=plan.get("physical_inventory_preflight"),
        )
        current_step = next(
            step
            for step in current_plan["steps"]
            if step.get("id") == "car_charger_reversal"
        )
    except HAAPIError, StopIteration:
        current_capabilities = None
        current_controls = dict(runtime_controls)
        current_car_control = current_controls.get("car_charger")
        if isinstance(current_car_control, dict):
            current_controls["car_charger"] = {
                **current_car_control,
                "available": False,
                "availability_verified": False,
                "eligible": False,
            }
    capabilities = current_capabilities
    runtime_controls = current_controls
    features = (
        capabilities.get("features", {}) if isinstance(capabilities, dict) else {}
    )
    capability_flags = (
        capabilities.get("capabilities", {}) if isinstance(capabilities, dict) else {}
    )
    control = runtime_controls.get("car_charger")
    facts = features.get("car_charger", {}) if isinstance(features, dict) else {}
    from .guided import capability_identity_matches_session

    try:
        saved_session = json.loads(
            (output_dir / "session.json").read_text(encoding="utf-8")
        )
    except OSError, UnicodeError, ValueError:
        saved_session = None
    identity_matches = capability_identity_matches_session(
        current_capabilities, saved_session, selected_device=device
    )
    if not identity_matches:
        current_step = {
            **current_step,
            "action": "write",
            "eligibility": "blocked",
            "safe_disable_proof": None,
            "reasons": [
                "verified capability identity differs from the selected run scope"
            ],
        }
    refreshed_exclusion = bool(
        identity_matches
        and current_step.get("action") == "exclude"
        and current_step.get("eligibility") == "review_required"
        and current_step.get("safe_disable_proof")
        == {
            "runtime_option_enabled": False,
            "normal_control_available": False,
        }
    )
    snapshot_saved = tier_services.persist_exclusion_snapshot(
        output_dir,
        capabilities=current_capabilities,
        controls=current_controls,
        planned_step=current_step,
    )
    if (
        step_id == "car_charger_reversal"
        and planned.get("feature") == "car_charger"
        and refreshed_exclusion
        and snapshot_saved
        and isinstance(capabilities, dict)
        and isinstance(capability_flags, dict)
        and capabilities.get("schema_version") == 2
        and capabilities.get("verified") is True
        and capabilities.get("identity_conflicted") is False
        and capabilities.get("connected") is True
        and capabilities.get("settings_fresh") is True
        and capabilities.get("pending_transaction") is False
        and type(capabilities.get("session_generation")) is int
        and capabilities["session_generation"] >= 1
        and capability_flags.get("car_charger_enabled") is False
        and isinstance(control, dict)
        and control.get("available") is False
        and control.get("availability_verified") is True
        and isinstance(facts, dict)
        and facts.get("runtime_ready") is True
        and facts.get("physical_presence") == "unknown"
    ):
        execution["steps"].append(
            {
                "step_id": step_id,
                "outcome": "pending_review",
                "reason": "optional control is safely disabled; pending explicit reviewed exclusion",
                "safe_disable_proof": {
                    "runtime_option_enabled": False,
                    "normal_control_available": False,
                },
                "machine_evidence_sha256": [],
                "machine_evidence": [],
            }
        )
    else:
        execution["steps"].append(
            {
                "step_id": step_id,
                "outcome": "blocked",
                "reason": "optional-control exclusion proof is unavailable",
            }
        )
        overall = 2
    return ExclusionOutcome(
        overall=overall,
        capabilities=capabilities,
        features=features,
        runtime_controls=runtime_controls,
    )
