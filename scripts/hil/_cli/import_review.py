"""Offline import and review orchestration for HIL evidence."""

from __future__ import annotations

from . import common as _common
from .review_support import (
    _review_checkout_safe,
    _review_evidence_paths,
)

from .import_review_support import _public_bronze_summary, _write_hil_pr_handoff
from .import_review_workflow import (
    _accept_and_apply_import,
    _completed_review_assurances,
    _load_qualification_matrix,
    _qualify_imported_run,
    _review_imported_run,
)
from .._qualification.context import resolve_root


def _build_import_proposal(
    archive_path: _common.Path,
    matrix_path: _common.Path,
    repo_root: _common.Path,
) -> dict[str, _common.Any] | None:
    from .. import importer

    try:
        return importer._build_proposal(archive_path, matrix_path, repo_root=repo_root)
    except _common.HAAPIError as ex:
        _common.present("Import preview failed; no repository files were changed:", ex)
        return None


def _selected_import_run(
    matrix: dict[str, _common.Any], run_id: str
) -> dict[str, _common.Any] | None:
    return next(
        (
            run
            for revision in matrix.get("revisions", [])
            if isinstance(revision, dict)
            for run in revision.get("runs", [])
            if isinstance(run, dict) and run.get("run_id") == run_id
        ),
        None,
    )


def _reviewed_bronze_claims_complete(
    selected_run: dict[str, _common.Any] | None,
    bronze_claim_assurances: dict[str, str],
    expected_assurance: str | None,
    review_completed: bool,
) -> bool:
    reviewed_claims = (
        selected_run.get("bronze_evidence", {})
        if isinstance(selected_run, dict)
        else {}
    )
    return all(
        isinstance(reviewed_claims.get(claim), dict)
        and reviewed_claims[claim].get("status") == "pass"
        and isinstance(reviewed_claims[claim].get("physical_review"), dict)
        and reviewed_claims[claim].get("physical_review", {}).get("outcome")
        == "confirmed_pass"
        and reviewed_claims[claim].get("physical_review", {}).get("assurance")
        == (
            bronze_claim_assurances.get(claim)
            if review_completed
            else expected_assurance
        )
        for claim in ("identity", "protocol_probe", "fresh_telemetry")
    )


def _prepare_import_handoff(
    archive_path: _common.Path,
    output_dir: _common.Path,
    requested_tier: str,
    repo_root: _common.Path,
    matrix_path: _common.Path,
    proposal: dict[str, _common.Any],
    matrix: dict[str, _common.Any],
    run_id: str,
    bronze_claim_assurances: dict[str, str],
    review_completed: bool,
    qualification: tuple[_common.Any, ...],
    topic_branch: str,
) -> bool:
    (
        isolated_summary,
        selected,
        isolated_tier,
        expected_assurance,
        attained_assurance,
        stage_paths,
    ) = qualification
    assurance_by_tier = isolated_summary.get("assurance", {})
    bronze_assurance = (
        assurance_by_tier.get("bronze") if isinstance(assurance_by_tier, dict) else None
    )
    tier_rank = {"unqualified": 0, "bronze": 1, "silver": 2, "gold": 3, "platinum": 4}

    model = proposal["model"]
    hardware = proposal["hardware_version"]
    firmware = proposal["firmware_version"]
    route = proposal["route"]
    (
        sample_interval,
        physical_observation,
        protocol_behavior_verified,
        fresh_samples_verified,
    ) = _public_bronze_summary(archive_path)
    selected_run = _selected_import_run(matrix, run_id)
    if not (
        protocol_behavior_verified
        and fresh_samples_verified
        and physical_observation == "plausible"
        and _reviewed_bronze_claims_complete(
            selected_run,
            bronze_claim_assurances,
            expected_assurance,
            review_completed,
        )
    ):
        _common.present(
            "Verified public Bronze behavior or applied review claims are incomplete; "
            "no PR body was generated."
        )
        return False

    # Scope evaluation can be higher because of older runs. State only the
    # highest tier attained by this acquisition under the selected assurance.
    attained_tier = min(
        (isolated_tier, requested_tier),
        key=lambda tier: tier_rank.get(tier, 0),
    ).title()
    if expected_assurance not in {
        "operator_attested",
        "independently_reviewed",
        "mixed",
    }:
        raise _common.HAAPIError("Expected assurance is unavailable")
    assurance_label = {
        "operator_attested": "operator-attested",
        "independently_reviewed": "independently reviewed",
        "mixed": "mixed-assurance",
    }[expected_assurance]
    bronze_assurance_key = bronze_assurance if isinstance(bronze_assurance, str) else ""
    bronze_assurance_label = {
        "operator_attested": "operator-attested",
        "independently_reviewed": "independently reviewed",
        "mixed": "mixed-assurance",
    }.get(
        bronze_assurance_key if review_completed else expected_assurance or "",
        "unknown",
    )
    title = f"test(hil): add {assurance_label} {model} {attained_tier} evidence"
    current_run_prefix = (
        _common.PurePosixPath("tests/hil/fixtures")
        / proposal["revision_id"]
        / "runs"
        / run_id
    ).as_posix() + "/"
    # The git handoff includes every run needed to validate the complete matrix,
    # while this PR's hardware claims must cite only this acquisition's evidence.
    evidence_paths = [
        path for path in stage_paths[1:] if path.startswith(current_run_prefix)
    ]
    current_revision = next(
        (
            item
            for item in matrix.get("revisions", [])
            if isinstance(item, dict) and item.get("id") == proposal["revision_id"]
        ),
        {},
    )
    feature_contracts = current_revision.get("feature_contract", {})
    reviewed_exclusions = (
        sorted(
            f"{feature}: excluded/unverified (safely disabled)"
            for feature, contract in feature_contracts.items()
            if isinstance(contract, dict)
            and contract.get("status") == "excluded"
            and contract.get("safely_disabled") is True
            and isinstance(contract.get("evidence"), list)
            and any(path in evidence_paths for path in contract["evidence"])
        )
        if isinstance(feature_contracts, dict)
        else []
    )
    controls = (
        selected_run.get("write_capabilities", {})
        if isinstance(selected_run, dict)
        else {}
    )
    scenarios = (
        selected_run.get("scenarios", {}) if isinstance(selected_run, dict) else {}
    )
    reviewed_controls = (
        sorted(
            name
            for name, item in controls.items()
            if isinstance(item, dict)
            and item.get("status") == "pass"
            and isinstance(item.get("physical_review"), dict)
        )
        if isinstance(controls, dict)
        else []
    )
    reviewed_scenarios = (
        sorted(
            name
            for name, item in scenarios.items()
            if isinstance(item, dict)
            and item.get("status") == "pass"
            and isinstance(item.get("physical_review"), dict)
        )
        if isinstance(scenarios, dict)
        else []
    )
    presence = (
        selected_run.get("feature_presence", {})
        if isinstance(selected_run, dict)
        else {}
    )
    reviewed_absences = (
        sorted(
            feature
            for feature, item in presence.items()
            if isinstance(item, dict)
            and item.get("status") == "absent"
            and isinstance(item.get("reviewed_by"), str)
            and bool(item.get("evidence"))
            and isinstance(item.get("evidence_sha256"), dict)
        )
        if isinstance(presence, dict)
        else []
    )
    return _write_hil_pr_handoff(
        assurance_label=assurance_label,
        attained_tier=attained_tier,
        bronze_assurance_label=bronze_assurance_label,
        evidence_paths=evidence_paths,
        expected_assurance=expected_assurance,
        firmware=firmware,
        hardware=hardware,
        matrix_path=matrix_path,
        model=model,
        output_dir=output_dir,
        repo_root=repo_root,
        requested_tier=requested_tier,
        reviewed_absences=reviewed_absences,
        reviewed_controls=reviewed_controls,
        reviewed_exclusions=reviewed_exclusions,
        reviewed_scenarios=reviewed_scenarios,
        route=route,
        run_id=run_id,
        sample_interval=sample_interval,
        stage_paths=stage_paths,
        title=title,
        topic_branch=topic_branch,
    )


def _onboard_import_review(
    archive_path: _common.Path,
    output_dir: _common.Path,
    requested_tier: str,
    *,
    repo_root: _common.Path | None = None,
    matrix_path: _common.Path | None = None,
    review_completed: bool = False,
    reviewed_run_id: str | None = None,
) -> bool:
    """Import reviewed public evidence, invoke the requested review, and hand off."""
    if requested_tier == "platinum":
        _common.present(
            "Platinum review remains blocked by the continuous-soak evidence contract."
        )
        return False
    repo_root = resolve_root(repo_root)
    matrix_path = (
        matrix_path or (repo_root / "tests/hil/qualification_matrix.json")
    ).resolve()
    proposal = _build_import_proposal(archive_path, matrix_path, repo_root)
    if proposal is None:
        return False
    expected_assurance = None
    if review_completed:
        bronze_claim_assurances = _completed_review_assurances(
            matrix_path, proposal, reviewed_run_id
        )
        if bronze_claim_assurances is None:
            return False
    else:
        expected_assurance = None
        bronze_claim_assurances = {}
    run_id = proposal["run_id"]
    if not review_completed:
        if not _accept_and_apply_import(
            archive_path, proposal, repo_root, matrix_path, requested_tier
        ):
            return False
        expected_assurance = _review_imported_run(
            archive_path, matrix_path, run_id, repo_root, requested_tier
        )
        if expected_assurance is None:
            return False

    imported_paths = _review_evidence_paths(matrix_path, run_id)
    if imported_paths is None or not _review_checkout_safe(
        repo_root, matrix_path, imported_paths
    ):
        _common.present(
            "Cannot continue review handoff because unrelated checkout files changed."
        )
        _common.present(
            "Review evidence remains applied to its run; inspect the scoped Git status."
        )
        _common.present("  git status --short")
        return False
    try:
        branch_output = _common.run_git_process(
            ["branch", "--show-current"],
            cwd=repo_root,
            text=True,
            check=True,
            timeout=3,
        ).stdout
        topic_branch = branch_output.strip() if isinstance(branch_output, str) else ""
    except OSError, _common.subprocess.SubprocessError:
        topic_branch = ""
    if topic_branch in {"", "devel", "main"}:
        _common.present("Cannot prepare a PR handoff from this checkout.")
        _common.present("  git status --short")
        return False

    matrix = _load_qualification_matrix(matrix_path, repo_root)
    if matrix is None:
        return False
    qualification = _qualify_imported_run(
        archive_path,
        matrix,
        matrix_path,
        repo_root,
        proposal,
        run_id,
        requested_tier,
        expected_assurance,
        bronze_claim_assurances,
        review_completed,
    )
    if qualification is None:
        return False
    (
        isolated_summary,
        selected,
        isolated_tier,
        expected_assurance,
        attained_assurance,
        stage_paths,
    ) = qualification
    return _prepare_import_handoff(
        archive_path,
        output_dir,
        requested_tier,
        repo_root,
        matrix_path,
        proposal,
        matrix,
        run_id,
        bronze_claim_assurances,
        review_completed,
        qualification,
        topic_branch,
    )
