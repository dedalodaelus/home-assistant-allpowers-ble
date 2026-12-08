"""Guided tier plan orchestration across read-only and scenario steps."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import hashlib
from pathlib import Path
from typing import Any

from ..api import HAClient
from ..discovery import Device
from ..interaction import present
from ..scenarios import load_scenarios
from ..storage import write_run
from .exclusions import execute_excluded_step
from .probe import execute_bronze_read_only_probe
from .runtime import TierExecutionServices

_STEP_SCENARIOS = {
    "ac_output_cycle": ("outputs", "output_ac_cycle", "ac_output"),
    "dc_output_cycle": ("outputs", "output_dc_cycle", "dc_output"),
    "light_output_cycle": ("outputs", "output_light_cycle", "light_output"),
    "eco_mode_reversal": ("settings", "settings_eco_mode", "eco_mode"),
    "work_mode_reversal": ("settings", "settings_work_mode", "work_mode"),
    "eco_timeout_reversal": ("settings", "settings_eco_timeout", "eco_timeout"),
    "car_charger_reversal": ("outputs", "output_car_charger_cycle", "car_charger"),
}


def _new_tier_execution(
    args: argparse.Namespace,
    device: Device,
    plan: dict[str, Any],
    run_id: str,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "run_id": run_id,
        "requested_tier": plan["requested_tier"],
        "execution_tier": plan["requested_tier"],
        "requested_route": args.route,
        "device": {
            "model": device.model,
            "hardware_version": device.hardware,
            "firmware_version": device.firmware,
        },
        "build_provenance": plan.get("device", {}).get("build_provenance", {})
        if isinstance(plan.get("device"), dict)
        else {},
        "review_state": "pending",
        "steps": [],
    }


def _save_tier_execution(
    output_dir: Path,
    execution: dict[str, Any],
) -> None:
    import json

    target = output_dir / "tier-execution.json"
    execution["verified_routes"] = sorted(
        {
            route
            for step in execution["steps"]
            for route in step.get("observed_routes", [])
            if route in {"local_adapter", "active_proxy"}
        }
    )
    target.write_text(
        json.dumps(execution, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    target.chmod(0o600)
    present("Guided execution saved to:", target)
    present(
        "Requested tier is not an attained qualification; independent review remains pending."
    )


def _blocked_plan_reason(
    planned: dict[str, Any], args: argparse.Namespace, stop_reason: str | None
) -> tuple[str, bool] | None:
    if stop_reason is not None:
        return (
            f"not attempted because an earlier step stopped execution: {stop_reason}",
            False,
        )
    action = planned.get("action")
    if (
        getattr(args, "onboarding", False)
        and action in {"write", "manual"}
        and planned.get("eligibility")
        not in (
            {"eligible", "pending_authorization"} if action == "write" else {"eligible"}
        )
    ):
        return (
            "; ".join(planned.get("reasons", []))
            or "the refreshed plan does not authorize this step",
            True,
        )
    return None


def _reconnect_step_confirmed(
    rows: list[Any],
    verified_routes: set[str],
) -> bool:
    action_row: dict[str, Any] = next(
        (row for row in rows if row.get("step_id") == "operator_action"), {}
    )
    reconnect_row: dict[str, Any] = next(
        (row for row in rows if row.get("step_id") == "recovered_session"), {}
    )
    before_generation = reconnect_row.get("session_generation_before")
    after_generation = reconnect_row.get("session_generation_after")
    return bool(
        action_row.get("action") == "route interruption and restoration"
        and action_row.get("operator_confirmed") is True
        and action_row.get("disconnect_observed") is True
        and action_row.get("observed_connected") is False
        and action_row.get("restoration_confirmed") is True
        and type(before_generation) is int
        and type(after_generation) is int
        and after_generation != before_generation
        and reconnect_row.get("connected") is True
        and reconnect_row.get("disconnect_observed") is True
        and reconnect_row.get("status_fresh") is True
        and reconnect_row.get("fresh_status_telemetry") is True
        and reconnect_row.get("route_verified") is True
        and reconnect_row.get("trace_complete") is True
        and reconnect_row.get("physical_outcome") == "yes"
        and reconnect_row.get("route") in verified_routes
    )


def _scenario_machine_evidence(
    child_root: Path, evidence_paths: list[str], child_run_id: str
) -> list[dict[str, str]]:
    return [
        {
            "path": f"../../tier_{child_run_id}/private/{item}",
            "sha256": hashlib.sha256((child_root / item).read_bytes()).hexdigest(),
        }
        for item in evidence_paths
    ]


def _execute_scenario_step(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    environment: dict[str, Any],
    output_dir: Path,
    run_id: str,
    step_id: str,
    suite: str,
    scenario_id: str,
    feature: str,
    facts: dict[str, Any],
    services: Any,
    tier_services: TierExecutionServices,
    execution: dict[str, Any],
    recovery_completed: bool,
    recovery_evidence_run: str | None,
    stop_reason: str | None,
    overall: int,
) -> tuple[int, bool, str | None, str | None]:
    import copy
    import json
    import secrets

    from ..outputs import _execute_output_suite
    from ..recovery import _execute_recovery_suite
    from ..settings import _execute_settings_suite

    # Checkpoints and trace validators require the same 16-hex run IDs
    # used by standalone scenario runs.
    child_run_id = secrets.token_hex(8)
    child_session = {
        "run_id": child_run_id,
        "parent_tier_run_id": run_id,
        "tier_step_id": step_id,
        "requested_route": args.route,
        "device": {
            "model": device.model,
            "hardware_version": device.hardware,
            "firmware_version": device.firmware,
        },
    }
    child_root = write_run(
        args.output_root,
        f"tier_{child_run_id}",
        environment,
        child_session,
    )
    child_args = copy.copy(args)
    child_args.suite = suite
    child_args.scenario_id = scenario_id if suite != "recovery" else None
    child_args.resume = None
    child_args.guided_reconnect_required = step_id == "basic_reconnect"
    if suite == "outputs":
        status = _execute_output_suite(
            api, child_args, device, environment, child_root, child_run_id, services
        )
    elif suite == "settings":
        status = _execute_settings_suite(
            api, child_args, device, child_root, child_run_id, services
        )
    else:
        status = _execute_recovery_suite(
            api, child_args, device, child_root, child_run_id, services, None
        )
        recovery_completed = True
    try:
        checkpoint = json.loads(
            (child_root / "checkpoint.json").read_text(encoding="utf-8")
        )
        rows = checkpoint.get("steps", [])
    except OSError, ValueError:
        rows = []
    evidence_paths = sorted(
        {
            str(path.relative_to(child_root))
            for path in child_root.rglob("*")
            if path.is_file()
            and (path.name == "trace.json" or path.name == "checkpoint.json")
        }
    )
    verified_routes: set[str] = set()
    for evidence_path in evidence_paths:
        if Path(evidence_path).name != "trace.json":
            continue
        try:
            trace_metadata = json.loads(
                (child_root / evidence_path).read_text(encoding="utf-8")
            )
        except OSError, UnicodeError, ValueError:
            continue
        route = trace_metadata.get("observed_route")
        if (
            trace_metadata.get("complete") is True
            and route in {"local_adapter", "active_proxy"}
            and services.route_matches_request(args.route, route)
        ):
            verified_routes.add(route)
    passed = (
        status == 0
        and bool(rows)
        and any(Path(item).name == "trace.json" for item in evidence_paths)
        and all(row.get("outcome") == "pass" for row in rows)
    )
    review_evidence_path: Path | None = None
    if (
        passed
        and isinstance(facts, dict)
        and facts.get("production_authorized") is True
    ):
        review_artifact = tier_services.reviewable_tier_step_artifact(
            parent_private=output_dir,
            child_private=child_root,
            step_id=step_id,
            feature=feature,
            checkpoint_rows=rows,
        )
        if review_artifact is not None:
            review_evidence_path = output_dir / f"tier-{step_id}.json"
            review_evidence_path.write_text(
                json.dumps(review_artifact, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            review_evidence_path.chmod(0o600)
    reconnect_reason = None
    if passed and step_id == "basic_reconnect":
        if not _reconnect_step_confirmed(rows, verified_routes):
            passed = False
            reconnect_reason = (
                "mandatory reconnect requires a confirmed route interruption, "
                "observed disconnect, confirmed restoration, "
                "changed session generation, fresh status, "
                "verified route, and positive physical confirmation"
            )
    failed = next((row for row in rows if row.get("outcome") != "pass"), None)
    failed_reason = failed.get("reason") if isinstance(failed, dict) else None
    step_reason = reconnect_reason or (
        failed_reason.strip()
        if isinstance(failed_reason, str) and failed_reason.strip()
        else "guided scenario did not complete with confirmed evidence"
    )
    machine_evidence = _scenario_machine_evidence(
        child_root, evidence_paths, child_run_id
    )
    if review_evidence_path is not None:
        machine_evidence.append(
            {
                "path": review_evidence_path.name,
                "sha256": hashlib.sha256(review_evidence_path.read_bytes()).hexdigest(),
            }
        )
    execution["steps"].append(
        {
            "step_id": step_id,
            "scenario_id": scenario_id,
            "outcome": "pass" if passed else "inconclusive",
            **({} if passed else {"reason": step_reason}),
            "observed_routes": sorted(verified_routes),
            "human_review": "pending",
            **(
                {
                    "authorization_context": "production",
                    "authorization_context_source": "runtime_production_authorized",
                }
                if isinstance(facts, dict)
                and facts.get("production_authorized") is True
                else {}
            ),
            "machine_evidence": machine_evidence,
            "evidence_run": f"../../tier_{child_run_id}/private",
        }
    )
    if suite == "recovery":
        recovery_evidence_run = f"../../tier_{child_run_id}/private"
    if not passed:
        overall = 2
        stop_reason = step_reason
    return overall, recovery_completed, recovery_evidence_run, stop_reason


def _execute_candidate_step(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    output_dir: Path,
    run_id: str,
    step_id: str,
    feature: str,
    facts: dict[str, Any],
    services: Any,
    tier_services: TierExecutionServices,
    execution: dict[str, Any],
    overall: int,
) -> tuple[int, str | None]:
    if (
        feature in {"ac_output", "dc_output", "light_output"}
        and facts.get("candidate_hil_eligible") is True
    ):
        result = tier_services.execute_experimental_output_step(
            api, args, device, output_dir, run_id, step_id, feature, services
        )
        result["authorization_context"] = "experimental_hil"
        result["authorization_context_source"] = "experimental_hil_grant"
        execution["steps"].append(result)
        if result.get("outcome") != "pass":
            overall = 2
        stop_reason = None
        if (
            result.get("outcome") != "pass"
            or result.get("state_safe_to_continue") is False
        ):
            reason = result.get("reason")
            stop_reason = (
                reason.strip()
                if isinstance(reason, str) and reason.strip()
                else "candidate was denied or did not complete with confirmed restoration"
            )
        return overall, stop_reason
    execution["steps"].append(
        {
            "step_id": step_id,
            "outcome": "blocked",
            "reason": "production capability absent; experimental grant execution unavailable for this control",
        }
    )
    return 2, None


def run_tier_suite(
    api: HAClient,
    args: argparse.Namespace,
    device: Device,
    environment: dict[str, Any],
    output_dir: Path,
    run_id: str,
    plan: dict[str, Any],
    capabilities: Mapping[str, Any] | None,
    tier_services: TierExecutionServices,
) -> int:
    """Dispatch applicable guided steps through the existing scenario runners."""

    services = tier_services.suite_services_factory()
    runtime_controls = tier_services.scenario_controls(api, device, capabilities)
    features = (
        capabilities.get("features", {}) if isinstance(capabilities, dict) else {}
    )
    declarations = {item.id: item for item in load_scenarios()}
    execution = _new_tier_execution(args, device, plan, run_id)
    overall = 0
    recovery_completed = False
    recovery_evidence_run: str | None = None
    stop_reason: str | None = None
    plan_steps = plan["steps"]
    for planned in plan_steps:
        step_id = planned["id"]
        facts: dict[str, Any] = {}
        blocked = _blocked_plan_reason(planned, args, stop_reason)
        if blocked is not None:
            reason, hard_failure = blocked
            execution["steps"].append(
                {
                    "step_id": step_id,
                    "outcome": "blocked",
                    "reason": reason,
                }
            )
            if hard_failure:
                overall = 2
            continue
        if step_id == "read_only_probe":
            probe_result = execute_bronze_read_only_probe(
                api,
                args,
                device,
                output_dir,
                run_id,
                plan,
                capabilities,
                features,
                runtime_controls,
                plan_steps,
                execution,
                overall,
                services,
                tier_services,
                step_id,
            )
            overall = probe_result.overall
            capabilities = probe_result.capabilities
            features = probe_result.features
            runtime_controls = probe_result.runtime_controls
            continue
        if step_id == "physical_plausibility_observation":
            continue
        if step_id == "minimum_output_requirement":
            execution["steps"].append(
                {
                    "step_id": step_id,
                    "outcome": "pending_review",
                    "reason": "minimum output qualification is computed after evidence import and independent review",
                    "human_review": "pending",
                }
            )
            continue
        if step_id == "guarded_recovery" and recovery_completed:
            execution["steps"].append(
                {
                    "step_id": step_id,
                    "scenario_id": "recovery_reconnect",
                    "outcome": "shared_evidence",
                    "evidence_run": recovery_evidence_run,
                }
            )
            continue
        if planned.get("action") == "exclude":
            exclusion_result = execute_excluded_step(
                api,
                args,
                device,
                environment,
                output_dir,
                run_id,
                plan,
                planned,
                step_id,
                capabilities,
                features,
                runtime_controls,
                overall,
                execution,
                tier_services,
            )
            overall = exclusion_result.overall
            capabilities = exclusion_result.capabilities
            features = exclusion_result.features
            runtime_controls = exclusion_result.runtime_controls
            continue
        if step_id in {"basic_reconnect", "guarded_recovery"}:
            scenario_id = "recovery_reconnect"
            suite = "recovery"
            feature = "telemetry"
        else:
            mapping = _STEP_SCENARIOS.get(step_id)
            if mapping is None:
                continue
            suite, scenario_id, feature = mapping
            facts = features.get(feature, {}) if isinstance(features, dict) else {}
            if isinstance(facts, dict) and facts.get("physical_presence") == "absent":
                execution["steps"].append(
                    {
                        "step_id": step_id,
                        "outcome": "not_applicable",
                        "reason": "reviewed profile substantiates physical absence",
                    }
                )
                continue
            if not isinstance(facts, dict) or not (
                facts.get("physical_presence") == "present"
                or (
                    facts.get("physical_presence") == "unknown"
                    and facts.get("production_authorized") is True
                    and planned.get("inventory_preflight")
                    == "operator_inspected_present"
                    and isinstance(plan.get("physical_inventory_preflight"), dict)
                    and plan["physical_inventory_preflight"].get("source")
                    == "operator_physical_inspection"
                )
            ):
                execution["steps"].append(
                    {
                        "step_id": step_id,
                        "outcome": "blocked",
                        "reason": "physical presence is unknown and no valid production-authorized inventory preflight is recorded",
                    }
                )
                overall = 2
                continue
            if facts.get("production_authorized") is not True:
                overall, stop_reason = _execute_candidate_step(
                    api,
                    args,
                    device,
                    output_dir,
                    run_id,
                    step_id,
                    feature,
                    facts,
                    services,
                    tier_services,
                    execution,
                    overall,
                )
                continue
        declaration = declarations.get(scenario_id)
        if declaration is None:
            execution["steps"].append(
                {
                    "step_id": step_id,
                    "outcome": "blocked",
                    "reason": "reviewed scenario declaration missing",
                }
            )
            overall = 2
            continue
        overall, recovery_completed, recovery_evidence_run, stop_reason = (
            _execute_scenario_step(
                api,
                args,
                device,
                environment,
                output_dir,
                run_id,
                step_id,
                suite,
                scenario_id,
                feature,
                facts,
                services,
                tier_services,
                execution,
                recovery_completed,
                recovery_evidence_run,
                stop_reason,
                overall,
            )
        )
    _save_tier_execution(output_dir, execution)
    return overall
