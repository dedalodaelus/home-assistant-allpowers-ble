"""Import review workflow stages and isolated qualification."""

from __future__ import annotations

from . import common as _common
from .preflight import _cli_prompt
from .review_support import (
    _current_feature_branch,
    _print_import_resume_commands,
    _print_offline_review_resume,
    _review_checkout_safe,
    _review_evidence_paths,
    _review_resume_command,
    _verified_review_stage_paths,
)


def _completed_review_assurances(
    matrix_path: _common.Path,
    proposal: dict[str, _common.Any],
    reviewed_run_id: str | None,
) -> dict[str, str] | None:
    if reviewed_run_id is not None and proposal.get("run_id") != reviewed_run_id:
        _common.present("The supplied archive does not match the reviewed run.")
        return None
    if not proposal.get("existing_run"):
        _common.present("The supplied archive does not match an already imported run.")
        return None
    try:
        matrix = _common.json.loads(matrix_path.read_text(encoding="utf-8"))
        run = next(
            item
            for revision in matrix["revisions"]
            if revision.get("id") == proposal["revision_id"]
            for item in revision.get("runs", [])
            if item.get("run_id") == proposal["run_id"]
        )
        assurances = {
            claim: run["bronze_evidence"][claim]["physical_review"]["assurance"]
            for claim in ("identity", "protocol_probe", "fresh_telemetry")
        }
        if any(
            assurance not in {"operator_attested", "independently_reviewed"}
            for assurance in assurances.values()
        ):
            raise ValueError("invalid Bronze claim review assurance")
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as ex:
        _common.present(
            "Applied review provenance is unavailable; no PR handoff generated:", ex
        )
        return None
    return assurances


def _accept_and_apply_import(
    archive_path: _common.Path,
    proposal: dict[str, _common.Any],
    repo_root: _common.Path,
    matrix_path: _common.Path,
    requested_tier: str,
) -> bool:
    from .. import importer

    importer._print_preview(proposal)
    try:
        accepted = _cli_prompt(
            "Import this verified acquisition evidence? [y/N]: ",
            choices=("y", "yes", "n", "no"),
            default="n",
        ).strip().casefold() in {"y", "yes"}
        if not accepted:
            _common.present("Import declined; no repository files were changed.")
            return False
        if _current_feature_branch(repo_root) is None:
            _common.present("Cannot import safely from this checkout.")
            _print_import_resume_commands(
                archive_path,
                proposal,
                repo_root=repo_root,
                matrix_path=matrix_path,
                requested_tier=requested_tier,
            )
            return False
        if (
            _cli_prompt(
                "Type APPLY IMPORT to write these exact files: ",
                choices=("APPLY IMPORT",),
            ).strip()
            != "APPLY IMPORT"
        ):
            _common.present("Import cancelled; no repository files were changed.")
            return False
    except EOFError, KeyboardInterrupt:
        _common.present("Import cancelled; no repository files were changed.")
        return False
    try:
        importer._apply_proposal(proposal)
    except _common.HAAPIError as ex:
        _common.present("Import failed safely:", ex)
        return False
    return True


def _review_imported_run(
    archive_path: _common.Path,
    matrix_path: _common.Path,
    run_id: str,
    repo_root: _common.Path,
    requested_tier: str,
) -> str | None:
    imported_paths = _review_evidence_paths(matrix_path, run_id)
    if imported_paths is None:
        _common.present("Imported path scope is invalid; no review was started.")
        return None
    if not _review_checkout_safe(repo_root, matrix_path, imported_paths):
        _common.present("Cannot continue review safely because the checkout changed.")
        _print_offline_review_resume(
            matrix_path,
            run_id,
            requested_tier=requested_tier,
            pending_tier="bronze",
            archive_path=archive_path,
        )
        return None
    try:
        _common.present("Choose how this imported run will be reviewed:")
        _common.present(
            "  [1] Operator attestation by the person who performed the run"
        )
        _common.present("  [2] Independent review by a different person")
        choice = _cli_prompt(
            "Review route (default: leave inconclusive): ",
            choices=("1", "2"),
            default="inconclusive",
        ).strip()
        expected_assurance = {
            "1": "operator_attested",
            "2": "independently_reviewed",
        }.get(choice)
    except EOFError, KeyboardInterrupt:
        expected_assurance = None
    if expected_assurance is None:
        _common.present(
            "Evidence remains imported and unqualified; no PR commands were generated."
        )
        _print_offline_review_resume(
            matrix_path,
            run_id,
            requested_tier=requested_tier,
            pending_tier="bronze",
            archive_path=archive_path,
        )
        return None
    if expected_assurance == "independently_reviewed":
        try:
            reviewer_available = (
                _cli_prompt(
                    "Hand the terminal to a different reviewer, then type REVIEWER READY: ",
                    choices=("REVIEWER READY",),
                ).strip()
                == "REVIEWER READY"
            )
        except EOFError, KeyboardInterrupt:
            reviewer_available = False
        if not reviewer_available:
            _common.present(
                "Evidence remains imported and unqualified; no PR commands were generated."
            )
            _print_offline_review_resume(
                matrix_path,
                run_id,
                requested_tier=requested_tier,
                pending_tier="bronze",
                archive_path=archive_path,
            )
            return None
    pending_tier = "bronze"
    try:
        from ..review_wizard import interactive_review

        review_tiers = ["bronze"]
        if requested_tier in {"silver", "gold"}:
            review_tiers.append(requested_tier)
        for review_tier in review_tiers:
            pending_tier = review_tier
            if (
                interactive_review(
                    matrix_path,
                    run_id=run_id,
                    repo_root=repo_root,
                    expected_assurance=expected_assurance,
                    **({} if review_tier == "bronze" else {"tier": review_tier}),
                )
                != 0
            ):
                _print_offline_review_resume(
                    matrix_path,
                    run_id,
                    requested_tier=requested_tier,
                    pending_tier=review_tier,
                    archive_path=archive_path,
                )
                return None
    except (_common.HAAPIError, EOFError, KeyboardInterrupt) as ex:
        _common.present("Explicit review did not complete:", ex)
        _print_offline_review_resume(
            matrix_path,
            run_id,
            requested_tier=requested_tier,
            pending_tier=pending_tier,
            archive_path=archive_path,
        )
        return None
    return expected_assurance


def _load_qualification_matrix(
    matrix_path: _common.Path, repo_root: _common.Path
) -> dict[str, _common.Any] | None:
    try:
        matrix = _common.json.loads(matrix_path.read_text(encoding="utf-8"))
    except OSError, UnicodeError, _common.json.JSONDecodeError:
        _common.present(
            "Qualification matrix could not be reloaded; no PR commands generated."
        )
        return None
    if not isinstance(matrix, dict):
        _common.present("Qualification matrix is malformed; no PR commands generated.")
        return None
    from scripts.hil import qualification_validation as validation

    errors, _ = validation.validate_matrix(
        matrix,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
        repo_root=repo_root,
    )
    if errors:
        _common.present("Schema-v3 validation failed:", "; ".join(errors))
        return None
    return matrix


def _qualify_imported_run(
    archive_path: _common.Path,
    matrix: dict[str, _common.Any],
    matrix_path: _common.Path,
    repo_root: _common.Path,
    proposal: dict[str, _common.Any],
    run_id: str,
    requested_tier: str,
    expected_assurance: str | None,
    bronze_claim_assurances: dict[str, str],
    review_completed: bool,
) -> (
    tuple[
        dict[str, _common.Any],
        dict[str, _common.Any],
        str,
        str | None,
        str | None,
        list[str],
    ]
    | None
):
    from ..tiers import evaluate_tiers

    tier_result = evaluate_tiers(matrix, repo_root=repo_root)
    selected = next(
        (
            item
            for item in tier_result["tiers"]
            if item.get("scope", {}).get("revision_id") == proposal["revision_id"]
            and item.get("scope", {}).get("firmware") == proposal["firmware_version"]
            and item.get("scope", {}).get("observed_route") == proposal["route"]
        ),
        None,
    )
    tier_rank = {"unqualified": 0, "bronze": 1, "silver": 2, "gold": 3, "platinum": 4}
    isolated_summary = _common._isolated_run_summary(
        matrix,
        revision_id=proposal["revision_id"],
        firmware=proposal["firmware_version"],
        route=proposal["route"],
        run_id=run_id,
        repo_root=repo_root,
    )
    assurance_by_tier = (
        isolated_summary.get("assurance", {}) if isolated_summary else {}
    )
    attained_tier = (
        isolated_summary.get("tier", "unqualified")
        if isolated_summary
        else "unqualified"
    )
    attained_assurance = (
        assurance_by_tier.get(attained_tier)
        if isinstance(assurance_by_tier, dict)
        else None
    )
    requested_assurance = (
        assurance_by_tier.get(requested_tier)
        if isinstance(assurance_by_tier, dict)
        else None
    )
    bronze_assurance = (
        assurance_by_tier.get("bronze") if isinstance(assurance_by_tier, dict) else None
    )
    if review_completed:
        expected_assurance = requested_assurance
        if expected_assurance not in {
            "operator_attested",
            "independently_reviewed",
            "mixed",
        }:
            expected_assurance = None
        if bronze_assurance not in {
            "operator_attested",
            "independently_reviewed",
            "mixed",
        }:
            bronze_assurance = None
    assurance_mismatch = (
        not review_completed and requested_assurance != expected_assurance
    )
    _common.present(
        "POST-REVIEW QUALIFICATION: "
        f"attained {attained_tier}; "
        f"assurance {attained_assurance or 'unknown'}; "
        f"scope {proposal['revision_id']} / {proposal['firmware_version']} / {proposal['route']}"
    )
    _common.present(
        "  Review basis: schema-v3 matrix evaluation isolated to imported run "
        f"{run_id}; requested {requested_tier} assurance "
        f"{requested_assurance or 'unknown'}."
    )
    if isolated_summary is not None:
        for reason in isolated_summary.get("unmet_requirements", []):
            _common.present("  Missing condition:", reason)
    raw_tier_key = isolated_summary.get("tier") if isolated_summary else None
    isolated_tier_key = raw_tier_key if isinstance(raw_tier_key, str) else ""
    if (
        selected is None
        or isolated_summary is None
        or expected_assurance is None
        or assurance_mismatch
        or tier_rank.get(isolated_tier_key, 0) < tier_rank.get(requested_tier, 99)
    ):
        _common.present(
            f"Requested {requested_tier.title()} with {expected_assurance} assurance was not attained by this run; no PR commands generated."
        )
        if isolated_summary is not None:
            for reason in isolated_summary.get("unmet_requirements", []):
                _common.present("  -", reason)
        _common.present(
            "After addressing the missing evidence, review this imported run with:"
        )
        _common.present(
            "  "
            + _review_resume_command(
                matrix_path, run_id, requested_tier, archive_path=archive_path
            )
        )
        return None
    raw_isolated_tier = isolated_summary.get("tier", "unqualified")
    isolated_tier = (
        raw_isolated_tier if isinstance(raw_isolated_tier, str) else "unqualified"
    )
    if tier_rank.get(isolated_tier, 0) < tier_rank.get(requested_tier, 99):
        _common.present(
            f"This imported run alone reaches {isolated_tier.title()} with "
            f"{attained_assurance or 'unknown'} assurance, below the requested "
            f"{requested_tier.title()} / {expected_assurance} result; earlier scope evidence "
            "cannot complete it. No PR commands generated."
        )
        return None
    stage_paths = _verified_review_stage_paths(
        matrix,
        matrix_path,
        repo_root,
        revision_id=proposal["revision_id"],
        run_id=run_id,
        tier=requested_tier,
    )
    if stage_paths is None:
        _common.present(
            f"This imported run lacks complete, applied {requested_tier.title()} "
            "review evidence or verified public artifacts; no PR commands were generated."
        )
        _common.present("To resume the offline review, run:")
        _common.present(
            "  "
            + _review_resume_command(
                matrix_path, run_id, requested_tier, archive_path=archive_path
            )
        )
        return None
    return (
        isolated_summary,
        selected,
        isolated_tier,
        expected_assurance,
        attained_assurance,
        stage_paths,
    )
