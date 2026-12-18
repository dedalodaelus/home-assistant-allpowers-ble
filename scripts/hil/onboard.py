"""Fail-closed assessment of guided evidence before onboarding handoff."""

from __future__ import annotations

import json
from pathlib import Path
import stat
from typing import Any

from ._onboard.proofs import (
    _bronze_sample_window_exceeded,  # noqa: F401 - re-exported for callers and assessment module
    _bronze_sample_window_is_only_freshness_failure,  # noqa: F401 - re-exported for callers and assessment module
    _safe_read_file,  # noqa: F401 - re-exported for callers and assessment module
    _verified_artifact_refs,  # noqa: F401 - re-exported for callers and assessment module
    _valid_tier_step_acquisition,  # noqa: F401 - re-exported for callers and assessment module
    _valid_bronze_capture,  # noqa: F401 - re-exported for callers and assessment module
)


from .tier_contract import REQUESTED_ROUTES
from ._onboard.contracts import (
    BRONZE_REQUIRED_STEP_CONTRACTS,
    PASS_OUTCOMES,  # noqa: F401 - re-exported for callers and assessment module
    TIER_OPTIONAL_ABSENCE_FEATURES,  # noqa: F401 - re-exported for callers and assessment module
    TIER_REQUIRED_STEP_IDS,
    VERIFIED_ROUTES,
)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        metadata = path.lstat()
        if not stat.S_ISREG(metadata.st_mode) or path.is_symlink():
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except OSError, UnicodeError, ValueError:
        return None
    return value if isinstance(value, dict) else None


def _finding(step_id: str, outcome: str, reason: str, evidence: Path) -> dict[str, str]:
    return {
        "step_id": step_id,
        "outcome": outcome,
        "reason": reason,
        "evidence": str(evidence),
    }


def _load_gate_evidence(
    run_directory: Path, run_result: int
) -> tuple[
    list[dict[str, str]],
    dict[str, Any] | None,
    dict[str, Any] | None,
    dict[str, Any] | None,
    Path,
    Path,
]:
    blockers: list[dict[str, str]] = []
    session_path = run_directory / "session.json"
    execution_path = run_directory / "tier-execution.json"
    if run_result != 0:
        blockers.append(
            _finding(
                "runner",
                str(run_result),
                "guided runner returned a nonzero status",
                execution_path,
            )
        )
    session = _read_json(session_path)
    execution = _read_json(execution_path)
    environment = _read_json(run_directory / "environment.json")
    if session is None:
        blockers.append(
            _finding(
                "session",
                "missing_or_invalid",
                "session evidence is unavailable",
                session_path,
            )
        )
    if execution is None:
        blockers.append(
            _finding(
                "tier_execution",
                "missing_or_invalid",
                "tier execution evidence is unavailable or malformed",
                execution_path,
            )
        )
    return blockers, session, execution, environment, session_path, execution_path


def _validate_run_identity_scope(
    session: dict[str, Any],
    execution: dict[str, Any],
    environment: dict[str, Any] | None,
    blockers: list[dict[str, str]],
    session_path: Path,
    execution_path: Path,
) -> dict[str, Any] | None:
    if execution.get("run_id") != session.get("run_id"):
        blockers.append(
            _finding(
                "session_binding",
                "mismatch",
                "tier evidence does not match the current run session",
                session_path,
            )
        )
    if execution.get("schema_version") != 1 or session.get("schema_version") != 1:
        blockers.append(
            _finding(
                "evidence_schema",
                "unsupported",
                "session or tier execution schema version is not supported",
                execution_path,
            )
        )
    session_device = session.get("device")
    execution_device = execution.get("device")
    plan = session.get("test_plan")
    plan_device = plan.get("device") if isinstance(plan, dict) else None
    expected_scope = (
        ("model", "model", "model"),
        ("hardware_version", "hardware_revision", "hardware_version"),
        ("firmware_version", "firmware_revision", "firmware_version"),
    )
    scope_verified = (
        isinstance(session_device, dict)
        and isinstance(execution_device, dict)
        and isinstance(plan_device, dict)
    )
    if scope_verified:
        assert isinstance(session_device, dict)
        assert isinstance(execution_device, dict)
        assert isinstance(plan_device, dict)
        for session_key, plan_key, execution_key in expected_scope:
            fact = session_device.get(session_key)
            if (
                not isinstance(fact, dict)
                or fact.get("verified") is not True
                or not isinstance(fact.get("value"), str)
                or fact.get("value") != plan_device.get(plan_key)
                or fact.get("value") != execution_device.get(execution_key)
            ):
                scope_verified = False
                break
    if not scope_verified:
        blockers.append(
            _finding(
                "device_scope",
                "unverified_or_mismatched",
                "verified model, hardware revision, and firmware do not match the selected execution scope",
                session_path,
            )
        )
    provenance = (
        plan_device.get("build_provenance") if isinstance(plan_device, dict) else None
    )
    session_build = session.get("integration_build")
    environment_integration = (
        environment.get("integration") if isinstance(environment, dict) else None
    )
    if (
        not isinstance(provenance, dict)
        or provenance.get("build_match") != "verified"
        or not isinstance(session_build, dict)
        or session_build.get("build_match") != "verified"
        or not isinstance(environment_integration, dict)
        or environment_integration.get("build_match") != "verified"
    ):
        blockers.append(
            _finding(
                "build_verification",
                "unverified",
                "installed integration build does not match the verified checkout",
                session_path,
            )
        )
    return plan if isinstance(plan, dict) else None


def _validate_tier_route_scope(
    session: dict[str, Any],
    execution: dict[str, Any],
    plan: dict[str, Any] | None,
    requested_tier: str,
    blockers: list[dict[str, str]],
    execution_path: Path,
) -> tuple[Any, Any]:
    if requested_tier not in TIER_REQUIRED_STEP_IDS:
        blockers.append(
            _finding(
                "independent_review",
                "unsupported",
                "Platinum remains blocked because the public contract cannot verify continuous 24-hour evidence",
                execution_path,
            )
        )
    actual_requested = execution.get("requested_tier")
    actual_executed = execution.get("execution_tier")
    plan_requested = plan.get("requested_tier") if plan is not None else None
    if (
        actual_requested != requested_tier
        or plan_requested != requested_tier
        or actual_executed != requested_tier
    ):
        blockers.append(
            _finding(
                "tier_scope",
                f"requested={actual_requested}, executed={actual_executed}",
                "requested and executed tiers do not match the selected target",
                execution_path,
            )
        )
    routes = execution.get("verified_routes")
    if (
        not isinstance(routes, list)
        or not routes
        or any(
            not isinstance(route, str) or route not in VERIFIED_ROUTES
            for route in routes
        )
        or len(set(routes)) != 1
    ):
        blockers.append(
            _finding(
                "observed_route",
                "unverified",
                "no single supported connected BLE route is verified",
                execution_path,
            )
        )
    requested_route = execution.get("requested_route")
    route_mismatch = (
        not isinstance(requested_route, str)
        or requested_route not in REQUESTED_ROUTES
        or isinstance(routes, list)
        and requested_route != "auto"
        and any(route != requested_route for route in routes)
    )
    session_route = session.get("route")
    if (
        route_mismatch
        or not isinstance(session_route, dict)
        or session_route.get("requested") != requested_route
    ):
        blockers.append(
            _finding(
                "requested_route",
                str(requested_route or "missing"),
                "requested route does not match the run session or observed route",
                execution_path,
            )
        )
    return routes, requested_route


def assess_run_gate(
    run_directory: Path,
    *,
    run_result: int,
    requested_tier: str,
    status_exchange: Any = None,
) -> list[dict[str, str]]:
    """Return objective blockers; an empty list means eligible for review only."""
    (
        blockers,
        session,
        execution,
        environment,
        session_path,
        execution_path,
    ) = _load_gate_evidence(run_directory, run_result)
    if session is None or execution is None:
        return blockers

    plan = _validate_run_identity_scope(
        session, execution, environment, blockers, session_path, execution_path
    )
    routes, requested_route = _validate_tier_route_scope(
        session, execution, plan, requested_tier, blockers, execution_path
    )

    plan_steps = plan.get("steps") if isinstance(plan, dict) else None
    execution_steps = execution.get("steps")
    if not isinstance(plan_steps, list):
        blockers.append(
            _finding(
                "required_steps",
                "missing_or_invalid",
                "planned step list is missing",
                execution_path,
            )
        )
        for step_id in TIER_REQUIRED_STEP_IDS.get(
            requested_tier, TIER_REQUIRED_STEP_IDS["bronze"]
        ):
            blockers.append(
                _finding(
                    step_id,
                    "missing_plan_step",
                    "mandatory Bronze step cannot be verified without a stored plan",
                    session_path,
                )
            )
        return blockers
    if not isinstance(execution_steps, list):
        blockers.append(
            _finding(
                "required_steps",
                "missing_or_invalid",
                "executed step list is missing",
                execution_path,
            )
        )
        execution_steps = []

    by_id: dict[str, list[dict[str, Any]]] = {}
    for row in execution_steps:
        if isinstance(row, dict) and isinstance(row.get("step_id"), str):
            by_id.setdefault(row["step_id"], []).append(row)
            if row.get("state_safe_to_continue") is False:
                blockers.append(
                    _finding(
                        row["step_id"],
                        "unsafe_restoration",
                        "execution evidence reports that the physical state is not safe to continue",
                        execution_path,
                    )
                )
    planned_by_id: dict[str, list[dict[str, Any]]] = {}
    for planned in plan_steps:
        if isinstance(planned, dict) and isinstance(planned.get("id"), str):
            planned_by_id.setdefault(planned["id"], []).append(planned)
    for step_id in TIER_REQUIRED_STEP_IDS.get(requested_tier, set()) - set(
        BRONZE_REQUIRED_STEP_CONTRACTS
    ):
        if len(planned_by_id.get(step_id, [])) != 1:
            blockers.append(
                _finding(
                    step_id,
                    "missing_or_ambiguous_plan_step",
                    f"mandatory {requested_tier.title()} step is absent or duplicated in the stored plan",
                    session_path,
                )
            )
    for step_id, contract in BRONZE_REQUIRED_STEP_CONTRACTS.items():
        matching = planned_by_id.get(step_id, [])
        if len(matching) != 1:
            blockers.append(
                _finding(
                    step_id,
                    "missing_or_ambiguous_plan_step",
                    "mandatory Bronze step is absent or duplicated in the stored plan",
                    session_path,
                )
            )
            continue
        planned = matching[0]
        if (
            planned.get("feature") != contract["feature"]
            or planned.get("action") != contract["action"]
            or planned.get("required_evidence") != list(contract["required_evidence"])
            or planned.get("eligibility") != "eligible"
        ):
            blockers.append(
                _finding(
                    step_id,
                    str(planned.get("eligibility", "missing")),
                    "mandatory Bronze step does not match its required eligible contract",
                    session_path,
                )
            )
    from ._onboard.step_assessment import assess_planned_steps

    return assess_planned_steps(
        run_directory,
        blockers=blockers,
        by_id=by_id,
        execution=execution,
        execution_path=execution_path,
        plan_steps=plan_steps,
        requested_route=requested_route,
        requested_tier=requested_tier,
        routes=routes,
        session=session,
        session_path=session_path,
        status_exchange=status_exchange,
    )
