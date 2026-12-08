"""Higher-tier review of imported physical evidence."""

from __future__ import annotations

from . import core as _core
from .tier_stage import _stage_reviewed_matrix
from .tier_workflow import (
    _accepted_tier_cycles,
    _apply_reviewed_disabled_car_charger,
    _has_supported_review_result,
    _load_review_target,
    _persist_tier_review,
    _prepare_review_application,
    _read_tier_review,
    _review_imported_evidence,
)


def review_imported_tier_run(
    matrix_path: _core.Path,
    *,
    run_id: str,
    review_file: _core.Path,
    tier: str,
    apply: bool = False,
    repo_root: _core.Path = _core.DEFAULT_ROOT,
    atomic_write: _core.Any = _core._atomic_write,
) -> int:
    """Dry-run or atomically apply trace-bound Silver/Gold physical review."""
    if tier not in {"silver", "gold"}:
        raise _core.HAAPIError("Offline tier application supports Silver or Gold only")
    (root, matrix_path, before, matrix, revision, run) = _load_review_target(
        matrix_path, run_id, repo_root
    )
    review_file, review = _read_tier_review(review_file, run, tier, root)
    (
        reviewer,
        reviewed_at,
        assurance,
        decisions,
        scenario_decisions,
        absence_decisions,
        exclusion_decisions,
    ) = review
    if assurance == "unknown":
        _core.present(
            "This legacy review has no recorded assurance; no qualification result can be applied."
        )
        return 2
    (
        execution,
        artifacts,
        trace_artifacts,
        reviewed_scenarios,
        session_data,
        reviewed_absences,
        execution_steps,
    ) = _review_imported_evidence(
        run, revision, root, tier, scenario_decisions, absence_decisions
    )
    (
        updated,
        new_revision,
        files,
        run_rel,
        source_bundle,
        source_execution,
        common_evidence,
        session_evidence,
        scope,
    ) = _prepare_review_application(run, revision, run_id)
    accepted_cycles, presence_evidence = _accepted_tier_cycles(
        decisions,
        tier,
        execution_steps,
        artifacts,
        trace_artifacts,
        run,
        common_evidence,
    )

    if not _has_supported_review_result(
        accepted_cycles, reviewed_scenarios, reviewed_absences, exclusion_decisions
    ):
        _core.present(
            "No supported production-authorized physical result was confirmed under "
            "the selected assurance; the qualification matrix remains unchanged."
        )
        return 2

    from ..tiers import evaluate_tiers

    updated["feature_presence"] = _core.json.loads(
        _core.json.dumps(run["feature_presence"])
    )
    updated["write_capabilities"] = _core.json.loads(
        _core.json.dumps(run["write_capabilities"])
    )
    if not isinstance(updated.get("bronze_evidence"), dict):
        updated["bronze_evidence"] = {
            claim: {"status": "inconclusive", "evidence": []} for claim in _core.CLAIMS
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
    from .tier_apply import apply_tier_review_changes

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

    new_revision, applied_capabilities = _apply_reviewed_disabled_car_charger(
        exclusion_decisions,
        tier,
        session_data,
        execution_steps,
        run,
        root,
        source_execution,
        run_rel,
        revision,
        new_revision,
        files,
        reviewer,
        reviewed_at,
        assurance,
        applied_capabilities,
    )

    proposed = _stage_reviewed_matrix(
        matrix,
        revision,
        run_id,
        updated,
        new_revision,
        applied_capabilities,
        source_bundle,
        source_execution,
        files,
        root,
    )
    tier_result = evaluate_tiers(proposed, repo_root=root)
    summary = {
        "run_id": run_id,
        "tier": tier,
        "reviewed_by": reviewer,
        "reviewed_capabilities": applied_capabilities,
        "reviewed_scenarios": applied_scenarios,
        "attained_tier": _core._attained_tier(tier_result, revision, updated),
        "attained_assurance": _core._attained_assurance(tier_result, revision, updated),
        "applied": apply,
    }
    if not apply:
        _core.present(_core.json.dumps(summary, sort_keys=True, indent=2))
        _core.present(_core.json.dumps(tier_result, sort_keys=True, indent=2))
        return 0
    return _persist_tier_review(
        files=files,
        root=root,
        matrix_path=matrix_path,
        before=before,
        proposed=proposed,
        atomic_write=atomic_write,
        summary=summary,
        tier_result=tier_result,
    )
