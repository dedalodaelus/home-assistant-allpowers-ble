"""Higher-tier review of imported physical evidence."""

from __future__ import annotations

from . import review as _review


def review_imported_tier_run(
    matrix_path: _review.Path,
    *,
    run_id: str,
    review_file: _review.Path,
    tier: str,
    apply: bool = False,
    repo_root: _review.Path = _review.DEFAULT_ROOT,
) -> int:
    """Dry-run or atomically apply trace-bound Silver/Gold physical review."""
    if tier not in {"silver", "gold"}:
        raise _review.HAAPIError(
            "Offline tier application supports Silver or Gold only"
        )
    root = repo_root.absolute()
    matrix_path = matrix_path.absolute()
    _review._reject_symlink_components(matrix_path, root)
    try:
        matrix_path.relative_to(root)
        before = matrix_path.read_bytes()
        matrix = _review.json.loads(before)
    except (ValueError, OSError, UnicodeError) as exc:
        raise _review.HAAPIError(
            "Unable to read in-repository qualification matrix"
        ) from exc
    if not isinstance(matrix, dict) or matrix.get("schema_version") != 3:
        raise _review.HAAPIError("Qualification matrix must use schema v3")
    errors, _ = _review.validation.validate_matrix(
        matrix,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
        repo_root=root,
        allow_legacy_bronze_review=True,
        allow_legacy_tier_review=True,
    )
    if errors:
        raise _review.HAAPIError(
            "Qualification matrix validation failed: " + "; ".join(errors)
        )
    found = next(
        (
            (revision, run)
            for revision in matrix.get("revisions", [])
            if isinstance(revision, dict)
            for run in revision.get("runs", [])
            if isinstance(run, dict) and run.get("run_id") == run_id
        ),
        None,
    )
    if found is None or not run_id.startswith("archive-"):
        raise _review.HAAPIError("Imported archive run was not found")
    revision, run = found
    review_file = review_file.absolute()
    _review._reject_symlink_components(review_file, root)
    try:
        review_file.relative_to(root)
        if not _review.stat.S_ISREG(review_file.lstat().st_mode):
            raise _review.HAAPIError("Tier review file must be a regular file")
    except ValueError as exc:
        raise _review.HAAPIError(
            "Tier review file must be inside the repository"
        ) from exc
    (
        reviewer,
        reviewed_at,
        assurance,
        decisions,
        scenario_decisions,
        absence_decisions,
        exclusion_decisions,
    ) = _review._tier_review_file(review_file, run, tier)
    if assurance == "unknown":
        _review.present(
            "This legacy review has no recorded assurance; no qualification result can be applied."
        )
        return 2
    members = _review._verified_members(run, root)
    execution = _review.json.loads(members.get("tier-execution.json", b"{}"))
    artifacts = _review.json.loads(members.get("tier-artifacts.json", b"{}"))
    if not isinstance(execution, dict) or not isinstance(artifacts, dict):
        raise _review.HAAPIError("Imported guided tier proof is unavailable")
    execution_steps = {
        item.get("step_id"): item
        for item in execution.get("steps", [])
        if isinstance(item, dict) and isinstance(item.get("step_id"), str)
    }
    trace_artifacts: dict[str, dict[str, _review.Any]] = {}
    for artifact in artifacts.get("artifacts", []):
        if (
            isinstance(artifact, dict)
            and isinstance(artifact.get("source_sha256"), str)
            and isinstance(artifact.get("content"), dict)
        ):
            trace_artifacts[artifact["source_sha256"]] = artifact["content"]
    artifact_rows = artifacts.get("artifacts", [])
    reviewed_scenarios: list[dict[str, _review.Any]] = []
    reconnect_step = execution_steps.get("basic_reconnect", {})
    reconnect_candidate = _review._reconnect_review_candidate(
        run, reconnect_step, artifact_rows
    )
    for decision in scenario_decisions:
        if (
            reconnect_candidate is not None
            and all(
                decision.get(key) == reconnect_candidate.get(key)
                for key in (
                    "scenario",
                    "source_step_id",
                    "trace_sha256",
                    "frame_sha256",
                    "transaction_sha256",
                    "frame_seq",
                    "session_generation",
                )
            )
            and decision.get("physical_action_confirmed") is True
            and decision.get("physical_recovery_confirmed") is True
        ):
            reviewed_scenarios.append(reconnect_candidate)
    absence_plan: dict[str, str] = {}
    session_data: dict[str, _review.Any] = {}
    try:
        session = _review.json.loads(members["session.json"])
        session_data = session.get("data", {})
        test_plan = session_data.get("test_plan", {})
        session_device = session_data.get("device", {})
        session_model = _review._canonical_model(
            session_device.get("model", {}).get("value")
        )
        revision_model = _review._canonical_model(revision.get("model"))
        plan_model = _review._canonical_model(test_plan.get("device", {}).get("model"))
        if (
            session_model is not None
            and session_model == revision_model == plan_model
            and session_device.get("hardware_version", {}).get("value")
            == revision.get("hardware_version")
            and session_device.get("firmware_version", {}).get("value")
            == run.get("firmware_version")
        ):
            steps = test_plan.get("steps", [])
            if isinstance(steps, list):
                for step in steps:
                    feature_name = (
                        step.get("feature") if isinstance(step, dict) else None
                    )
                    step_id = step.get("id") if isinstance(step, dict) else None
                    reasons = step.get("reasons") if isinstance(step, dict) else None
                    if (
                        isinstance(feature_name, str)
                        and isinstance(step_id, str)
                        and feature_name in {"ac_output", "dc_output", "light_output"}
                        and isinstance(reasons, list)
                        and "runtime profile substantiates physical absence" in reasons
                        and step.get("physical_presence") == "absent"
                        and step.get("eligibility") == "not_applicable"
                    ):
                        absence_plan[feature_name] = step_id
    except KeyError, TypeError, ValueError, UnicodeError:
        absence_plan = {}
    reviewed_absences = [
        decision
        for decision in absence_decisions
        if isinstance(decision.get("feature"), str)
        and absence_plan.get(decision["feature"]) == decision.get("source_step_id")
        and decision.get("physical_absence_confirmed") is True
        and decision.get("safe_disable_confirmed") is True
    ]
    updated = _review.json.loads(_review.json.dumps(run))
    new_revision = _review.json.loads(_review.json.dumps(revision))
    files: dict[_review.Path, bytes] = {}
    run_rel = _review.Path("tests/hil/fixtures") / revision["id"] / "runs" / run_id
    source_bundle = next(
        (
            item
            for item in run["evidence"]
            if _review.Path(item).name == "tier-artifacts.json"
        ),
        None,
    )
    source_execution = next(
        (
            item
            for item in run["evidence"]
            if _review.Path(item).name == "tier-execution.json"
        ),
        None,
    )
    if source_bundle is None or source_execution is None:
        raise _review.HAAPIError("Imported guided tier artifact graph is incomplete")
    common_evidence = [source_bundle, source_execution]
    session_evidence = next(
        (
            item
            for item in run.get("evidence", [])
            if _review.Path(item).name == "session.json"
        ),
        None,
    )
    accepted_cycles: dict[str, list[dict[str, _review.Any]]] = {}
    presence_evidence: dict[str, list[str]] = {}
    scope = {
        "revision_id": revision["id"],
        "model": revision["model"],
        "hardware_revision": revision["hardware_version"],
        "firmware_version": run["firmware_version"],
        "route": run["route"],
        "run_id": run["run_id"],
        "captured_at": run["captured_at"],
        "session_id": run["session_id"],
        "build_fingerprint": run["build_fingerprint"],
    }

    for decision in decisions:
        feature = _review._TIER_STEP_FEATURES[decision["step_id"]]
        if tier == "silver" and feature not in {
            "ac_output",
            "dc_output",
            "light_output",
        }:
            continue
        source_step = execution_steps.get(decision["step_id"], {})
        if not (
            isinstance(source_step, dict)
            and source_step.get("authorization_context") == "production"
            and source_step.get("authorization_context_source")
            == "runtime_production_authorized"
            and decision["production_authorization_confirmed"] is True
        ):
            continue
        feature_artifact = next(
            (
                item.get("content")
                for item in artifacts.get("artifacts", [])
                if isinstance(item, dict)
                and isinstance(item.get("content"), dict)
                and item["content"].get("kind") == "guided_step_evidence"
                and item["content"].get("step_id") == decision["step_id"]
            ),
            None,
        )
        if not isinstance(feature_artifact, dict):
            continue
        if feature in {"ac_output", "dc_output", "light_output"}:
            actions = feature_artifact.get("actions")
            final_state = feature_artifact.get("initial_state")
            if (
                not isinstance(actions, list)
                or len(actions) != 4
                or feature_artifact.get("final_restore_action_index") != 3
                or decision.get("final_restore_state") != final_state
                or final_state not in {"on", "off"}
            ):
                continue
            from .review_wizard import _trace_operation_reference

            expected_final_reference = _trace_operation_reference(
                actions[3],
                trace_artifacts,
                feature=feature,
                state=final_state,
                route=run["route"] if isinstance(run.get("route"), str) else "",
                action_index=3,
                action_stage="restoration",
                step_id=decision["step_id"],
            )
            if expected_final_reference != decision.get("final_restore_frame_evidence"):
                continue
        physical_pass = (
            decision["physical_change_confirmed"] is True
            and decision["physical_restoration_confirmed"] is True
            and (
                feature not in {"ac_output", "dc_output", "light_output"}
                or (
                    decision["final_restoration_confirmed"] is True
                    and decision["final_restore_frame_evidence"]["trace_sha256"]
                    in trace_artifacts
                )
            )
            and feature_artifact.get("outcome") == "pass"
            and feature_artifact.get("physical_change_outcome") == "correct"
            and feature_artifact.get("physical_restore_outcome") == "correct"
        )
        if not physical_pass:
            continue
        change_reference = decision["change_frame_evidence"]
        restore_reference = decision["restore_frame_evidence"]
        if not (
            change_reference.get("trace_sha256") in trace_artifacts
            and restore_reference.get("trace_sha256") in trace_artifacts
        ):
            continue
        accepted_cycles.setdefault(feature, []).append(decision)
        presence_evidence.setdefault(feature, []).extend(
            reference
            for reference in common_evidence
            if reference not in presence_evidence.get(feature, [])
        )

    if (
        not accepted_cycles
        and not reviewed_scenarios
        and not reviewed_absences
        and not any(item.get("scope_confirmed") is True for item in exclusion_decisions)
    ):
        _review.present(
            "No supported production-authorized physical result was confirmed under "
            "the selected assurance; the qualification matrix remains unchanged."
        )
        return 2

    from .tiers import evaluate_tiers

    updated["feature_presence"] = _review.json.loads(
        _review.json.dumps(run["feature_presence"])
    )
    updated["write_capabilities"] = _review.json.loads(
        _review.json.dumps(run["write_capabilities"])
    )
    if not isinstance(updated.get("bronze_evidence"), dict):
        updated["bronze_evidence"] = {
            claim: {"status": "inconclusive", "evidence": []}
            for claim in _review.CLAIMS
        }
    updated["qualification_status"] = "pending"
    history = updated.get("review_history")
    if not isinstance(history, list):
        history = []
    history.append(
        {
            "tier": tier,
            "reviewed_by": reviewer,
            "reviewed_at": reviewed_at,
            "assurance": assurance,
            "archive_sha256": run["archive_sha256"],
        }
    )
    from .review_tier_apply import apply_tier_review_changes

    applied_capabilities, applied_scenarios, review_tag = apply_tier_review_changes(
        accepted_cycles=accepted_cycles,
        presence_evidence=presence_evidence,
        reviewed_scenarios=reviewed_scenarios,
        reviewed_absences=reviewed_absences,
        updated=updated,
        tier=tier,
        history=history,
        review_file=review_file,
        run_rel=run_rel,
        root=root,
        files=files,
        scope=scope,
        common_evidence=common_evidence,
        reviewer=reviewer,
        reviewed_at=reviewed_at,
        assurance=assurance,
        session_evidence=session_evidence,
    )

    valid_exclusions: list[dict[str, _review.Any]] = []
    if tier == "gold" and exclusion_decisions:
        from .guided import capability_identity_matches_session

        runtime = session_data.get("runtime_capabilities", {})
        runtime = runtime if isinstance(runtime, dict) else {}
        runtime_flags = runtime.get("capabilities", {})
        controls = session_data.get("controls", {})
        car_charger_control = (
            controls.get("car_charger", {}) if isinstance(controls, dict) else {}
        )
        test_plan = session_data.get("test_plan", {})
        plan_steps = test_plan.get("steps", []) if isinstance(test_plan, dict) else []
        planned = next(
            (
                item
                for item in plan_steps
                if isinstance(item, dict) and item.get("id") == "car_charger_reversal"
            ),
            None,
        )
        execution_step = execution_steps.get("car_charger_reversal")
        source_session = next(
            (
                path
                for path in run.get("evidence", [])
                if isinstance(path, str) and _review.Path(path).name == "session.json"
            ),
            None,
        )
        if (
            runtime_flags.get("car_charger_enabled") is not False
            or runtime.get("schema_version") != 2
            or runtime.get("available", True) is not True
            or runtime.get("verified") is not True
            or runtime.get("identity_conflicted") is not False
            or runtime.get("connected") is not True
            or runtime.get("settings_fresh") is not True
            or runtime.get("pending_transaction") is not False
            or type(runtime.get("session_generation")) is not int
            or runtime["session_generation"] < 1
            or not capability_identity_matches_session(runtime, session_data)
            or car_charger_control.get("available") is not False
            or car_charger_control.get("availability_verified") is not True
            or not isinstance(planned, dict)
            or planned.get("action") != "exclude"
            or planned.get("eligibility") != "review_required"
            or planned.get("physical_presence") != "unknown"
            or planned.get("safe_disable_proof")
            != {
                "runtime_option_enabled": False,
                "normal_control_available": False,
            }
            or not isinstance(execution_step, dict)
            or execution_step.get("outcome") != "pending_review"
            or execution_step.get("reason")
            != "optional control is safely disabled; pending explicit reviewed exclusion"
            or execution_step.get("safe_disable_proof")
            != {
                "runtime_option_enabled": False,
                "normal_control_available": False,
            }
            or source_session is None
        ):
            exclusion_decisions = []
        for decision in exclusion_decisions:
            if decision.get("scope_confirmed") is True:
                valid_exclusions.append(decision)
        if valid_exclusions:
            source_session, source_session_path = _review._evidence(
                run, root, "session.json"
            )
            content = source_session_path.read_bytes()
            source_sha256 = _review.hashlib.sha256(content).hexdigest()
            source_execution_path = root / source_execution
            source_execution_content = source_execution_path.read_bytes()
            rationale = (
                "car_charger is excluded/unverified because the runtime option is OFF "
                "and the normal Home Assistant control is unavailable; physical "
                "independence of the 12 V socket is not established."
            )
            path = (run_rel / "feature-contract-car_charger.json").as_posix()
            artifact = {
                "artifact_type": "feature_contract",
                "revision_id": revision["id"],
                "model": revision["model"],
                "hardware_revision": revision["hardware_version"],
                "feature": "car_charger",
                "safely_disabled": True,
                "runtime_option_enabled": False,
                "normal_control_available": False,
                "source_run_id": run["run_id"],
                "source_archive_sha256": run["archive_sha256"],
                "source_session": source_session,
                "source_session_sha256": source_sha256,
                "source_execution": source_execution,
                "source_execution_sha256": _review.hashlib.sha256(
                    source_execution_content
                ).hexdigest(),
                "rationale": rationale,
            }
            files[root / path] = (
                _review.json.dumps(artifact, sort_keys=True, indent=2) + "\n"
            ).encode()
            evidence = [path]
            contract: dict[str, _review.Any] = {
                "status": "excluded",
                "safely_disabled": True,
                "rationale": rationale,
                "evidence": evidence,
                "physical_review": {
                    "outcome": "confirmed_pass",
                    "reviewed_by": reviewer,
                    "reviewed_at": reviewed_at,
                    "assurance": assurance,
                    "reviewer_independent_from_operator": assurance
                    == "independently_reviewed",
                    "evidence_sha256": _review._evidence_digests(evidence, files, root),
                },
            }
            feature_contracts = new_revision.setdefault("feature_contract", {})
            feature_contracts["car_charger"] = contract
            applied_capabilities.append("car_charger: excluded/unverified")

    if applied_capabilities:
        updated["authorization_context"] = "production"
        updated["authorization_context_source"] = "reviewed_production_session"
    for path in (source_bundle, source_execution):
        if path not in updated["evidence"]:
            updated["evidence"].append(path)
    for items in updated["write_capabilities"].values():
        if items.get("status") == "pass":
            for path in items.get("evidence", []):
                if path not in updated["evidence"]:
                    updated["evidence"].append(path)
    for item in updated["scenarios"].values():
        if item.get("status") == "pass":
            for path in item.get("evidence", []):
                if path not in updated["evidence"]:
                    updated["evidence"].append(path)
    new_revision["runs"] = [
        updated if item.get("run_id") == run_id else item for item in revision["runs"]
    ]
    proposed = dict(matrix)
    proposed["generated_at"] = _review.datetime.now(_review.UTC).date().isoformat()
    proposed["revisions"] = [
        new_revision if item is revision else item for item in matrix["revisions"]
    ]
    validation_errors = _review._validate_review_matrix(
        proposed,
        root=root,
        files=files,
    )
    if validation_errors:
        raise _review.HAAPIError(
            "Tier review failed schema-v3 validation: " + "; ".join(validation_errors)
        )
    tier_result = evaluate_tiers(proposed, repo_root=root)
    summary = {
        "run_id": run_id,
        "tier": tier,
        "reviewed_by": reviewer,
        "reviewed_capabilities": applied_capabilities,
        "reviewed_scenarios": applied_scenarios,
        "attained_tier": _review._attained_tier(tier_result, revision, updated),
        "attained_assurance": _review._attained_assurance(
            tier_result, revision, updated
        ),
        "applied": apply,
    }
    if not apply:
        _review.present(_review.json.dumps(summary, sort_keys=True, indent=2))
        _review.present(_review.json.dumps(tier_result, sort_keys=True, indent=2))
        return 0
    created: list[_review.Path] = []
    try:
        for path, content in files.items():
            _review._reject_symlink_components(path, root)
            if path.exists():
                if path.is_symlink() or path.read_bytes() != content:
                    raise _review.HAAPIError("Tier review evidence path conflicts")
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            _review._atomic_write(path, content)
            created.append(path)
        errors, _ = _review.validation.validate_matrix(
            proposed,
            matrix_path=matrix_path,
            require_pass=False,
            max_age_days=None,
            repo_root=root,
            allow_legacy_bronze_review=True,
        )
        if errors:
            raise _review.HAAPIError(
                "Tier reviewed matrix failed validation: " + "; ".join(errors)
            )
        if matrix_path.is_symlink() or matrix_path.read_bytes() != before:
            raise _review.HAAPIError("Qualification matrix changed during tier review")
        _review._atomic_write(
            matrix_path,
            (
                _review.json.dumps(proposed, indent=2, ensure_ascii=False) + "\n"
            ).encode(),
        )
    except BaseException:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise
    _review.present(_review.json.dumps(summary, sort_keys=True, indent=2))
    _review.present(_review.json.dumps(tier_result, sort_keys=True, indent=2))
    return 0
