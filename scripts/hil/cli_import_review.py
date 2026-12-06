"""Offline import and review orchestration for HIL evidence."""

from __future__ import annotations

from . import cli_common as _common
from .cli_preflight import _cli_prompt
from .cli_review_support import (
    _current_feature_branch,
    _print_import_resume_commands,
    _print_offline_review_resume,
    _review_checkout_safe,
    _review_evidence_paths,
    _review_resume_command,
    _verified_review_stage_paths,
)

from .cli_import_review_support import _public_bronze_summary, _write_hil_pr_handoff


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
    from . import importer

    repo_root = (repo_root or _common.Path(__file__).resolve().parents[2]).resolve()
    matrix_path = (
        matrix_path or (repo_root / "tests/hil/qualification_matrix.json")
    ).resolve()
    try:
        proposal = importer._build_proposal(
            archive_path, matrix_path, repo_root=repo_root
        )
    except _common.HAAPIError as ex:
        _common.present("Import preview failed; no repository files were changed:", ex)
        return False
    if review_completed:
        if reviewed_run_id is not None and proposal.get("run_id") != reviewed_run_id:
            _common.present("The supplied archive does not match the reviewed run.")
            return False
        if not proposal.get("existing_run"):
            _common.present(
                "The supplied archive does not match an already imported run."
            )
            return False
        try:
            matrix = _common.json.loads(matrix_path.read_text(encoding="utf-8"))
            run = next(
                item
                for revision in matrix["revisions"]
                if revision.get("id") == proposal["revision_id"]
                for item in revision.get("runs", [])
                if item.get("run_id") == proposal["run_id"]
            )
            bronze_claim_assurances = {
                claim: run["bronze_evidence"][claim]["physical_review"]["assurance"]
                for claim in ("identity", "protocol_probe", "fresh_telemetry")
            }
            if any(
                assurance not in {"operator_attested", "independently_reviewed"}
                for assurance in bronze_claim_assurances.values()
            ):
                raise ValueError("invalid Bronze claim review assurance")
        except (OSError, ValueError, KeyError, TypeError, StopIteration) as ex:
            _common.present(
                "Applied review provenance is unavailable; no PR handoff generated:", ex
            )
            return False
    else:
        importer._print_preview(proposal)
        expected_assurance = None
        bronze_claim_assurances = {}
    run_id = proposal["run_id"]
    if not review_completed:
        try:
            accepted = _cli_prompt(
                "Import this verified acquisition evidence? [y/N]: ",
                choices=("y", "yes", "n", "no"),
                default="n",
            ).strip().casefold() in {"y", "yes"}
            if not accepted:
                _common.present("Import declined; no repository files were changed.")
                return False
            branch = _current_feature_branch(repo_root)
            if branch is None:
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

        run_id = proposal["run_id"]
    if not review_completed:
        imported_paths = _review_evidence_paths(matrix_path, run_id)
        if imported_paths is None:
            _common.present("Imported path scope is invalid; no review was started.")
            return False
        if not _review_checkout_safe(repo_root, matrix_path, imported_paths):
            _common.present(
                "Cannot continue review safely because the checkout changed."
            )
            _print_offline_review_resume(
                matrix_path,
                run_id,
                requested_tier=requested_tier,
                pending_tier="bronze",
                archive_path=archive_path,
            )
            return False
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
            return False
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
                return False
        pending_tier = "bronze"
        try:
            from .review_wizard import interactive_review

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
                    return False
        except (_common.HAAPIError, EOFError, KeyboardInterrupt) as ex:
            _common.present("Explicit review did not complete:", ex)
            _print_offline_review_resume(
                matrix_path,
                run_id,
                requested_tier=requested_tier,
                pending_tier=pending_tier,
                archive_path=archive_path,
            )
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

    try:
        matrix = _common.json.loads(matrix_path.read_text(encoding="utf-8"))
    except OSError, UnicodeError, _common.json.JSONDecodeError:
        _common.present(
            "Qualification matrix could not be reloaded; no PR commands generated."
        )
        return False
    if not isinstance(matrix, dict):
        _common.present("Qualification matrix is malformed; no PR commands generated.")
        return False
    from scripts import validate_hil_qualification as validation

    errors, _ = validation.validate_matrix(
        matrix,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
        repo_root=repo_root,
    )
    if errors:
        _common.present("Schema-v3 validation failed:", "; ".join(errors))
        return False
    from .tiers import evaluate_tiers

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
        return False
    # The scope evaluator can retain results from older runs. A new onboarding
    # handoff must qualify from this exact acquisition and its own review.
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
        return False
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
        return False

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
    selected_run = next(
        (
            run
            for revision in matrix.get("revisions", [])
            if isinstance(revision, dict)
            for run in revision.get("runs", [])
            if isinstance(run, dict) and run.get("run_id") == run_id
        ),
        None,
    )
    reviewed_claims = (
        selected_run.get("bronze_evidence", {})
        if isinstance(selected_run, dict)
        else {}
    )
    reviewed_claims_match_assurance = all(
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
    if not (
        protocol_behavior_verified
        and fresh_samples_verified
        and physical_observation == "plausible"
        and reviewed_claims_match_assurance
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
