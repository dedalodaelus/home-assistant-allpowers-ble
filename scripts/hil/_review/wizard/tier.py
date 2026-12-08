"""Interactive Silver/Gold review workflow."""

from __future__ import annotations

from . import support as _wizard
from .reviewer import _reviewer_identity


def _collect_physical_cycle_decisions(
    reviewable: list[tuple[str, dict[str, _wizard.Any]]],
    final_restorations: dict[str, dict[str, _wizard.Any]],
) -> list[dict[str, _wizard.Any]]:
    decisions: list[dict[str, _wizard.Any]] = []
    for feature, cycle in reviewable:
        _wizard.present(
            f"Physical evidence for {feature}: {cycle['step_id']}, "
            f"{cycle['initial_state']} → {cycle['target_state']} → "
            f"{cycle['initial_state']}"
        )
        _wizard.present(
            "  Change trace SHA-256 references: "
            + (", ".join(cycle["change_trace_sha256"]) or "none")
        )
        for label in ("change", "restore"):
            reference = cycle.get(f"{label}_frame_evidence")
            if isinstance(reference, dict):
                _wizard.present(
                    f"  {label.title()} frame: trace {reference['trace_sha256']}, "
                    f"seq {reference['frame_seq']}, "
                    f"frame SHA-256 {reference['frame_sha256']}, "
                    f"session generation {reference['session_generation']}"
                )
        production_authorization_confirmed = _wizard._confirm(
            "  Did you verify this used the production authorization path, "
            "not a temporary HIL grant? [no/yes] (default no): "
        )
        change_confirmed = _wizard._confirm(
            f"  Did you physically observe {feature} change to "
            f"{cycle['target_state']}? [no/yes] (default no): "
        )
        restore_confirmed = _wizard._confirm(
            f"  Did you physically observe {feature} restore to "
            f"{cycle['initial_state']}? [no/yes] (default no): "
        )
        decisions.append(
            {
                **cycle,
                "production_authorization_confirmed": production_authorization_confirmed,
                "physical_change_confirmed": change_confirmed,
                "physical_restoration_confirmed": restore_confirmed,
                "final_restoration_confirmed": (
                    restore_confirmed
                    if feature not in {"ac_output", "dc_output", "light_output"}
                    else False
                ),
            }
        )
    reviewed_output_steps = sorted(
        {
            decision["step_id"]
            for decision in decisions
            if _wizard._FEATURE_STEPS.get(decision["step_id"])
            in {"ac_output", "dc_output", "light_output"}
            and _wizard._FEATURE_STEPS[decision["step_id"]] in final_restorations
        }
    )
    for step_id in reviewed_output_steps:
        feature = _wizard._FEATURE_STEPS[step_id]
        final = final_restorations[feature]
        reference = final["frame_evidence"]
        final_state = "on" if reference["requested_state"] else "off"
        _wizard.present(
            f"Final physical restoration for {feature}: action 4 returns to "
            f"the original {final_state} state."
        )
        _wizard.present(
            f"  Final frame: trace {reference['trace_sha256']}, seq "
            f"{reference['frame_seq']}, frame SHA-256 "
            f"{reference['frame_sha256']}, session generation "
            f"{reference['session_generation']}"
        )
        final_confirmed = _wizard._confirm(
            "  Did you physically confirm the unit returned "
            "to its original safe state after this final action? "
            "[no/yes] (default no): "
        )
        for decision in decisions:
            if decision["step_id"] == step_id:
                decision["final_restoration_confirmed"] = final_confirmed
    return decisions


def _collect_other_physical_decisions(
    reconnect_candidate: dict[str, _wizard.Any] | None,
    absence_candidates: list[dict[str, _wizard.Any]],
    exclusion_candidates: list[dict[str, _wizard.Any]],
) -> tuple[
    list[dict[str, _wizard.Any]],
    list[dict[str, _wizard.Any]],
    list[dict[str, _wizard.Any]],
]:
    scenario_decisions: list[dict[str, _wizard.Any]] = []
    absence_decisions: list[dict[str, _wizard.Any]] = []
    exclusion_decisions: list[dict[str, _wizard.Any]] = []
    if reconnect_candidate is not None:
        _wizard.present(
            "Physical reconnect evidence: source step basic_reconnect, "
            f"trace {reconnect_candidate['trace_sha256']}, frame "
            f"{reconnect_candidate['frame_sha256']} at seq "
            f"{reconnect_candidate['frame_seq']}, session generation "
            f"{reconnect_candidate['session_generation']}"
        )
        physical_action_confirmed = _wizard._confirm(
            "  Did you physically confirm the route interruption and "
            "restoration? [no/yes] (default no): "
        )
        physical_recovery_confirmed = _wizard._confirm(
            "  Did you confirm the recovered session and "
            "fresh status telemetry? [no/yes] (default no): "
        )
        scenario_decisions.append(
            {
                **reconnect_candidate,
                "physical_action_confirmed": physical_action_confirmed,
                "physical_recovery_confirmed": physical_recovery_confirmed,
            }
        )
    for candidate in absence_candidates:
        feature = candidate["feature"]
        _wizard.present(
            f"Profile-declared physical absence for {feature}; source plan step "
            f"{candidate['id']}. Unknown or unsupported assertions cannot exclude it."
        )
        physically_absent = _wizard._confirm(
            "  Did physical inspection confirm this control is absent? [no/yes] (default no): "
        )
        safe_disable_confirmed = _wizard._confirm(
            "  Did you confirm the feature is safely unavailable/disabled? [no/yes] (default no): "
        )
        absence_decisions.append(
            {
                "feature": feature,
                "source_step_id": candidate["id"],
                "physical_absence_confirmed": physically_absent,
                "safe_disable_confirmed": safe_disable_confirmed,
            }
        )
    for candidate in exclusion_candidates:
        _wizard.present(
            "car_charger is not physically absent: the verified runtime option is "
            "OFF and its normal Home Assistant control is unavailable. It will be "
            "reported excluded/unverified, not physically tested or supported."
        )
        scope_confirmed = _wizard._confirm(
            "  Confirm this optional feature exclusion and its limits? [no/yes] (default no): "
        )
        exclusion_decisions.append(
            {
                "feature": "car_charger",
                "source_step_id": candidate["id"],
                "scope_confirmed": scope_confirmed,
            }
        )
    return scenario_decisions, absence_decisions, exclusion_decisions


def _review_plan_candidates(
    run: dict[str, _wizard.Any],
    revision: dict[str, _wizard.Any],
    members: dict[str, bytes],
    steps: list[dict[str, _wizard.Any]],
    tier: str,
) -> tuple[
    list[dict[str, _wizard.Any]], list[dict[str, _wizard.Any]], dict[str, _wizard.Any]
]:
    absence_candidates = []
    exclusion_candidates = []
    inventory_preflight: dict[str, _wizard.Any] = {}
    try:
        session = _wizard.json.loads(members["session.json"])
        session_data = session.get("data", {})
        test_plan = session_data.get("test_plan", {})
        plan_device = test_plan.get("device", {})
        session_device = session_data.get("device", {})
        model = session_device.get("model", {}).get("value")
        hardware = session_device.get("hardware_version", {}).get("value")
        firmware = session_device.get("firmware_version", {}).get("value")
        canonical_model = _wizard._canonical_model(model)
        revision_model = _wizard._canonical_model(revision.get("model"))
        plan_model = _wizard._canonical_model(plan_device.get("model"))
        if (
            canonical_model is not None
            and canonical_model == revision_model == plan_model
            and hardware == revision.get("hardware_version")
            and firmware == run.get("firmware_version")
        ):
            inventory = test_plan.get("physical_inventory_preflight", {})
            declared_inventory = (
                inventory.get("features") if isinstance(inventory, dict) else None
            )
            if (
                isinstance(inventory, dict)
                and inventory.get("source") == "operator_physical_inspection"
                and isinstance(declared_inventory, dict)
            ):
                inventory_preflight = {
                    feature: item
                    for feature, item in declared_inventory.items()
                    if feature
                    in {
                        "ac_output",
                        "dc_output",
                        "light_output",
                        "eco_mode",
                        "work_mode",
                        "eco_timeout",
                        "car_charger",
                    }
                    and isinstance(item, dict)
                    and item.get("outcome") == "present"
                    and item.get("basis") == "operator_physical_inspection"
                }
            absence_candidates = [
                step
                for step in test_plan.get("steps", [])
                if isinstance(step, dict)
                and step.get("feature") in {"ac_output", "dc_output", "light_output"}
                and step.get("physical_presence") == "absent"
                and step.get("eligibility") == "not_applicable"
                and "runtime profile substantiates physical absence"
                in step.get("reasons", [])
            ]
            runtime = session_data.get("runtime_capabilities", {})
            runtime = runtime if isinstance(runtime, dict) else {}
            runtime_options = runtime.get("capabilities", {})
            runtime_options = (
                runtime_options if isinstance(runtime_options, dict) else {}
            )
            runtime_features = runtime.get("features", {})
            car_charger_facts = (
                runtime_features.get("car_charger", {})
                if isinstance(runtime_features, dict)
                else {}
            )
            controls = session_data.get("controls", {})
            car_charger_control = (
                controls.get("car_charger", {}) if isinstance(controls, dict) else {}
            )
            plan_steps = test_plan.get("steps", [])
            execution_by_step = {
                item.get("step_id"): item
                for item in steps
                if isinstance(item, dict) and isinstance(item.get("step_id"), str)
            }
            for plan_step in plan_steps:
                execution_step = (
                    execution_by_step.get(plan_step.get("id"))
                    if isinstance(plan_step, dict)
                    else None
                )
                if (
                    tier == "gold"
                    and isinstance(plan_step, dict)
                    and plan_step.get("id") == "car_charger_reversal"
                    and plan_step.get("feature") == "car_charger"
                    and plan_step.get("action") == "exclude"
                    and plan_step.get("eligibility") == "review_required"
                    and plan_step.get("physical_presence") == "unknown"
                    and plan_step.get("safe_disable_proof")
                    == {
                        "runtime_option_enabled": False,
                        "normal_control_available": False,
                    }
                    and runtime_options.get("car_charger_enabled") is False
                    and runtime.get("schema_version") == 2
                    and runtime.get("available", True) is True
                    and runtime.get("verified") is True
                    and runtime.get("identity_conflicted") is False
                    and runtime.get("connected") is True
                    and runtime.get("settings_fresh") is True
                    and runtime.get("pending_transaction") is False
                    and type(runtime.get("session_generation")) is int
                    and runtime["session_generation"] >= 1
                    and _wizard.capability_identity_matches_session(
                        runtime, session_data
                    )
                    and car_charger_facts.get("physical_presence") == "unknown"
                    and car_charger_facts.get("runtime_ready") is True
                    and car_charger_control.get("available") is False
                    and car_charger_control.get("availability_verified") is True
                    and isinstance(execution_step, dict)
                    and execution_step.get("outcome") == "pending_review"
                    and execution_step.get("reason")
                    == "optional control is safely disabled; pending explicit reviewed exclusion"
                ):
                    exclusion_candidates.append(plan_step)
    except KeyError, TypeError, ValueError, UnicodeError:
        absence_candidates = []
    return absence_candidates, exclusion_candidates, inventory_preflight


def _prepare_tier_evidence_review(
    steps: list[dict[str, _wizard.Any]],
    artifact_rows: list[dict[str, _wizard.Any]],
    by_id: dict[str, _wizard.Any],
    by_source_digest: dict[str, _wizard.Any],
    inventory_preflight: dict[str, _wizard.Any],
    route: str,
    run: dict[str, _wizard.Any],
    tier: str,
) -> tuple[
    dict[str, dict[str, _wizard.Any]],
    dict[str, _wizard.Any] | None,
    dict[str, set[str]],
    dict[str, list[dict[str, _wizard.Any]]],
    dict[str, dict[str, _wizard.Any]],
    list[tuple[str, dict[str, _wizard.Any]]],
]:
    execution_by_step: dict[str, dict[str, _wizard.Any]] = {}
    for item in steps:
        if isinstance(item, dict) and isinstance(item.get("step_id"), str):
            execution_by_step[item["step_id"]] = item
    reconnect_candidate = next(
        (
            candidate
            for step in steps
            if isinstance(step, dict) and step.get("step_id") == "basic_reconnect"
            if (
                candidate := _wizard._reconnect_review_candidate(
                    run, step, artifact_rows
                )
            )
            is not None
        ),
        None,
    )
    recorded_targets: dict[str, set[str]] = {}
    recorded_cycles: dict[str, list[dict[str, _wizard.Any]]] = {}
    final_restorations: dict[str, dict[str, _wizard.Any]] = {}
    _wizard.present("Imported guided evidence:")
    if inventory_preflight:
        _wizard.present(
            "Operator physical-inventory preflight (acquisition eligibility only; "
            "not qualification evidence by itself):"
        )
        for feature in sorted(inventory_preflight):
            _wizard.present(
                f"  {feature}: operator reported physically present; inspect and "
                "confirm the actual transitions and restorations below."
            )
    from .tier_evidence import collect_tier_trace_evidence

    collect_tier_trace_evidence(
        steps=steps,
        by_id=by_id,
        by_source_digest=by_source_digest,
        execution_by_step=execution_by_step,
        final_restorations=final_restorations,
        recorded_cycles=recorded_cycles,
        recorded_targets=recorded_targets,
        route=route,
        run=run,
        tier=tier,
    )
    if tier in {"silver", "gold"}:
        _wizard.present("Output transition coverage recorded by machine evidence:")
        for feature in ("ac_output", "dc_output", "light_output"):
            states = recorded_targets.get(feature, set())
            _wizard.present(
                f"  {feature}: {', '.join(sorted(states)) if states else 'none'}; "
                "both on and off transitions, each separately restored, are required"
            )
    if tier == "gold":
        _wizard.present("Gold setting changes with a matching restoration:")
        for feature in ("eco_mode", "work_mode", "eco_timeout", "car_charger"):
            cycles = recorded_cycles.get(feature, [])
            _wizard.present(f"  {feature}: {len(cycles)} verified cycle(s)")
    reviewable = [
        (feature, cycle)
        for feature, cycles in recorded_cycles.items()
        for cycle in cycles
    ]
    return (
        execution_by_step,
        reconnect_candidate,
        recorded_targets,
        recorded_cycles,
        final_restorations,
        reviewable,
    )


def _interactive_higher_tier_review(
    *,
    tier: str,
    run: dict,
    revision: dict | None = None,
    members: dict[str, bytes],
    repo_root: _wizard.Path,
    matrix_path: _wizard.Path | None = None,
    expected_assurance: str | None = None,
) -> int:
    """Explain which imported proof is reviewable without promoting unsupported data."""
    if tier not in {"silver", "gold", "platinum"}:
        raise _wizard.HAAPIError("Unsupported review tier")
    route = run.get("route")
    if not isinstance(route, str):
        raise _wizard.HAAPIError("Imported run has no verified route")
    revision = revision or {}
    _wizard.present(
        f"{expected_assurance.replace('_', ' ').title() if expected_assurance else 'Offline'} "
        f"{tier.title()} evidence review"
    )
    _wizard.present(
        "Model / hardware revision: "
        f"{revision.get('model', 'unknown')} / "
        f"{revision.get('hardware_version', 'unknown')}"
    )
    _wizard.present(
        "Machine evidence and physical observations are assessed separately."
    )
    _wizard.present(f"Run ID: {run.get('run_id')}")
    _wizard.present(f"Session ID: {run.get('session_id')}")
    _wizard.present(f"Archive SHA-256: {run.get('archive_sha256')}")
    _wizard.present(f"Observed route: {run.get('route')}")
    _wizard.present(f"Firmware: {run.get('firmware_version')}")
    _wizard.present(f"Build fingerprint: {run.get('build_fingerprint')}")
    if tier == "platinum":
        _wizard.present(
            "Blocked: the public archive/import contract does not preserve the "
            "scoped continuous 24-hour soak evidence required by the evaluator."
        )
        return 2
    try:
        execution = _wizard.json.loads(members["tier-execution.json"])
        artifacts = _wizard.json.loads(members["tier-artifacts.json"])
    except KeyError, UnicodeError, ValueError:
        execution, artifacts = {}, {}
    artifact_rows = artifacts.get("artifacts", [])
    by_id: dict[str, _wizard.Any] = {}
    for item in artifact_rows:
        if isinstance(item, dict) and isinstance(item.get("artifact_id"), str):
            by_id[item["artifact_id"]] = item.get("content", {})
    by_source_digest: dict[str, _wizard.Any] = {}
    for artifact in artifact_rows:
        if (
            isinstance(artifact, dict)
            and isinstance(artifact.get("source_sha256"), str)
            and isinstance(artifact.get("content"), dict)
        ):
            by_source_digest[artifact["source_sha256"]] = artifact["content"]
    steps = execution.get("steps", []) if isinstance(execution, dict) else []
    (absence_candidates, exclusion_candidates, inventory_preflight) = (
        _review_plan_candidates(run, revision, members, steps, tier)
    )
    (
        execution_by_step,
        reconnect_candidate,
        recorded_targets,
        recorded_cycles,
        final_restorations,
        reviewable,
    ) = _prepare_tier_evidence_review(
        steps,
        artifact_rows,
        by_id,
        by_source_digest,
        inventory_preflight,
        route,
        run,
        tier,
    )
    reviewed_by, assurance = _reviewer_identity(
        reviewable,
        reconnect_candidate,
        absence_candidates,
        exclusion_candidates,
        expected_assurance,
    )
    reviewed_at = _wizard.datetime.now(_wizard.UTC).isoformat()
    decisions = (
        _collect_physical_cycle_decisions(reviewable, final_restorations)
        if reviewed_by is not None
        else []
    )
    (scenario_decisions, absence_decisions, exclusion_decisions) = (
        _collect_other_physical_decisions(
            reconnect_candidate, absence_candidates, exclusion_candidates
        )
    )
    if reviewed_by is not None:
        audit_dir = repo_root / "hil-results" / "tier-reviews"
        _wizard._reject_symlink_components(audit_dir, repo_root)
        audit_dir.mkdir(parents=True, exist_ok=True)
        stamp = _wizard.datetime.now(_wizard.UTC).strftime("%Y%m%dT%H%M%S%fZ")
        audit_path = audit_dir / f"{run['run_id']}-{tier}-{stamp}.json"
        _wizard._reject_symlink_components(audit_path, repo_root)
        audit = {
            "schema_version": 3 if exclusion_candidates else 2,
            "tier": tier,
            "archive_sha256": run["archive_sha256"],
            "run_id": run["run_id"],
            "reviewed_by": reviewed_by,
            "reviewed_at": reviewed_at,
            "reviewer_independent_from_operator": assurance == "independently_reviewed",
            "assurance": assurance,
            "transitions": decisions,
            "scenarios": scenario_decisions,
            "absences": absence_decisions,
            "exclusions": exclusion_decisions,
        }
        try:
            with audit_path.open("x", encoding="utf-8") as stream:
                _wizard.json.dump(audit, stream, indent=2, sort_keys=True)
                stream.write("\n")
        except OSError as exc:
            raise _wizard.HAAPIError(
                "Unable to save local higher-tier review audit"
            ) from exc
        _wizard.present(
            f"Inconclusive review audit: {audit_path.relative_to(repo_root)}"
        )
        if matrix_path is not None:
            from ..tier import review_imported_tier_run

            dry_run_result = review_imported_tier_run(
                matrix_path,
                run_id=run["run_id"],
                review_file=audit_path,
                tier=tier,
                apply=False,
                repo_root=repo_root,
            )
            if dry_run_result != 0:
                return dry_run_result
            if (
                _wizard.prompt_text(
                    "Type APPLY REVIEW to apply supported schema-v3 results "
                    "(anything else cancels): ",
                    choices=("APPLY REVIEW",),
                ).strip()
                != "APPLY REVIEW"
            ):
                _wizard.present("Review cancelled; qualification matrix unchanged.")
                return 2
            return review_imported_tier_run(
                matrix_path,
                run_id=run["run_id"],
                review_file=audit_path,
                tier=tier,
                apply=True,
                repo_root=repo_root,
            )
    _wizard.present("No PASS can be recorded from these imported records yet.")
    _wizard.present(
        "Blocked: the imported machine proof did not produce a supported "
        "schema-v3 result. The physical observations above remain inconclusive "
        "and no qualification PASS was recorded."
    )
    return 2
