"""Offline HIL report, archive, review, and tier commands."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from typing import Any
from collections.abc import Callable

from .api import HAAPIError
from .interaction import interaction_available, present
from . import importer


@dataclass(frozen=True)
class OfflineCommandServices:
    """Inject CLI seams used by offline commands and their existing tests."""

    import_archive: Callable[..., int]
    current_feature_branch: Callable[..., str | None]
    print_import_resume_commands: Callable[..., None]
    review_evidence_paths: Callable[..., Any]
    review_checkout_safe: Callable[..., bool]
    onboard_import_review: Callable[..., bool]
    write_report: Callable[..., Any]
    export_archive: Callable[..., Any]
    prompt: Callable[..., str]


def execute_offline_command(
    args: argparse.Namespace,
    root: Any,
    services: OfflineCommandServices,
) -> int | None:
    """Run one offline command, or return ``None`` for a live command."""

    if args.command == "import":
        if args.apply:
            repo_root = root
            try:
                proposal = importer._build_proposal(
                    args.archive, args.matrix, repo_root=repo_root
                )
            except HAAPIError as ex:
                present("Import preview failed; no repository files were changed:", ex)
                return 2
            importer._print_preview(proposal)
            if services.current_feature_branch(repo_root) is None:
                present("Cannot apply import safely from this checkout.")
                services.print_import_resume_commands(
                    args.archive,
                    proposal,
                    repo_root=repo_root,
                    matrix_path=args.matrix,
                )
                return 2
            importer._apply_proposal(proposal)
            return 0
        return services.import_archive(
            args.archive,
            matrix_path=args.matrix,
            apply=args.apply,
            repo_root=root,
        )

    if args.command == "review":
        if args.interactive:
            if args.dry_run or args.apply:
                raise HAAPIError(
                    "--interactive cannot be combined with --dry-run or --apply; "
                    "interactive review has its own dry-run and confirmation"
                )
            from .review_wizard import interactive_review

            repo_root = root
            run_evidence = services.review_evidence_paths(args.matrix, args.run_id)
            if run_evidence is None or not services.review_checkout_safe(
                repo_root, args.matrix, run_evidence
            ):
                present("Cannot apply review safely from this checkout.")
                present("  git status --short")
                return 2

            if args.archive is not None:
                from .importer import _canonical_content_sha256, _load_archive

                try:
                    _manifest, archive_members, archive_digest = _load_archive(
                        args.archive
                    )
                    content_digest = _canonical_content_sha256(archive_members)
                    matrix_data = json.loads(args.matrix.read_text(encoding="utf-8"))
                    archive_run_ids = [
                        run.get("run_id")
                        for revision in matrix_data.get("revisions", [])
                        if isinstance(revision, dict)
                        for run in revision.get("runs", [])
                        if isinstance(run, dict)
                        and run.get("archive_sha256") == archive_digest
                        and run.get("content_sha256") == content_digest
                    ]
                except (HAAPIError, OSError, UnicodeError, ValueError, TypeError) as ex:
                    present("Handoff archive validation failed:", ex)
                    return 2
                if archive_run_ids != [args.run_id]:
                    present("The supplied archive does not match the reviewed run.")
                    return 2

            if args.tier == "bronze":
                result = interactive_review(
                    args.matrix, run_id=args.run_id, repo_root=repo_root
                )
            else:
                result = interactive_review(
                    args.matrix,
                    run_id=args.run_id,
                    tier=args.tier,
                    repo_root=repo_root,
                )
            if result != 0 or args.archive is None:
                return result
            handoff_dir = repo_root / "hil-results" / "pr-handoff" / args.run_id
            return (
                0
                if services.onboard_import_review(
                    args.archive,
                    handoff_dir,
                    args.tier,
                    repo_root=repo_root,
                    matrix_path=args.matrix,
                    review_completed=True,
                    reviewed_run_id=args.run_id,
                )
                else 2
            )
        if args.tier != "bronze":
            raise HAAPIError("--tier applies only to --interactive review")
        from .review import review_imported_run

        repo_root = root
        if args.apply:
            run_evidence = services.review_evidence_paths(args.matrix, args.run_id)
            if run_evidence is None or not services.review_checkout_safe(
                repo_root, args.matrix, run_evidence
            ):
                present("Cannot apply review safely from this checkout.")
                present("  git status --short")
                return 2

        return review_imported_run(
            args.matrix,
            run_id=args.run_id,
            review_file=args.review_file,
            apply=args.apply,
            repo_root=repo_root,
        )

    if args.command == "tiers":
        from .tiers import evaluate_tiers
        from scripts.validate_hil_qualification import validate_matrix

        repo_root = root

        try:
            payload = json.loads(args.matrix.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as ex:
            raise HAAPIError("Unable to read qualification matrix") from ex
        errors, _ = validate_matrix(
            payload,
            matrix_path=args.matrix,
            require_pass=False,
            max_age_days=None,
            repo_root=repo_root,
        )
        if errors:
            raise HAAPIError(
                "Qualification matrix validation failed: " + "; ".join(errors)
            )
        present(
            json.dumps(
                evaluate_tiers(payload, repo_root=repo_root), indent=2, sort_keys=True
            )
        )
        return 0

    if args.command == "report":
        services.write_report(args.run_directory)
        present("HIL report written to: public/report.md")
        return 0

    if args.command == "export":
        confirmed = args.confirm_export
        if not confirmed and not args.non_interactive and interaction_available():
            try:
                services.export_archive(args.run_directory, confirmed=False)
            except HAAPIError as ex:
                if str(ex) != "Export requires explicit confirmation":
                    raise
            confirmed = (
                services.prompt(
                    "Type EXPORT to create the local public evidence ZIP: ",
                    choices=("EXPORT",),
                ).strip()
                == "EXPORT"
            )
            if not confirmed:
                return 2
        if args.non_interactive and not confirmed:
            present(
                "Export preview follows; rerun with --confirm-export to create the ZIP."
            )
            try:
                services.export_archive(args.run_directory, confirmed=False)
            except HAAPIError as ex:
                if str(ex) == "Export requires explicit confirmation":
                    return 2
                raise
            return 2
        services.export_archive(args.run_directory, confirmed=confirmed)
        present("HIL evidence archive written to: hil-evidence.zip")
        return 0

    return None
