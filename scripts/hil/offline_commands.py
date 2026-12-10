"""Offline HIL report, archive, review, and tier commands."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import importer
from .api import HAAPIError
from .interaction import interaction_available, present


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
    handlers: dict[str, Callable[..., int]] = {
        "import": _import_command,
        "review": _review_command,
        "tiers": _tiers_command,
        "report": _report_command,
        "export": _export_command,
    }
    handler = handlers.get(args.command)
    return handler(args, root, services) if handler is not None else None


def _import_command(
    args: argparse.Namespace, root: Any, services: OfflineCommandServices
) -> int:
    if not args.apply:
        return services.import_archive(
            args.archive,
            matrix_path=args.matrix,
            apply=args.apply,
            repo_root=root,
        )
    try:
        proposal = importer._build_proposal(args.archive, args.matrix, repo_root=root)
    except HAAPIError as ex:
        present("Import preview failed; no repository files were changed:", ex)
        return 2
    importer._print_preview(proposal)
    if services.current_feature_branch(root) is None:
        present("Cannot apply import safely from this checkout.")
        services.print_import_resume_commands(
            args.archive, proposal, repo_root=root, matrix_path=args.matrix
        )
        return 2
    importer._apply_proposal(proposal)
    return 0


def _review_checkout_is_safe(
    args: argparse.Namespace, root: Any, services: OfflineCommandServices
) -> bool:
    evidence = services.review_evidence_paths(args.matrix, args.run_id)
    if evidence is not None and services.review_checkout_safe(
        root, args.matrix, evidence
    ):
        return True
    present("Cannot apply review safely from this checkout.")
    present("  git status --short")
    return False


def _interactive_review_command(
    args: argparse.Namespace, root: Any, services: OfflineCommandServices
) -> int:
    if args.dry_run or args.apply:
        raise HAAPIError(
            "--interactive cannot be combined with --dry-run or --apply; "
            "interactive review has its own dry-run and confirmation"
        )
    from .review_wizard import interactive_review

    if not _review_checkout_is_safe(args, root, services):
        return 2
    if args.archive is not None:
        from .importer import _canonical_content_sha256, _load_archive

        try:
            _manifest, members, archive_digest = _load_archive(args.archive)
            content_digest = _canonical_content_sha256(members)
            matrix_data = json.loads(args.matrix.read_text(encoding="utf-8"))
            matching_runs = [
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
        if matching_runs != [args.run_id]:
            present("The supplied archive does not match the reviewed run.")
            return 2
    if args.tier == "bronze":
        result = interactive_review(args.matrix, run_id=args.run_id, repo_root=root)
    else:
        result = interactive_review(
            args.matrix,
            run_id=args.run_id,
            tier=args.tier,
            repo_root=root,
        )
    if result != 0 or args.archive is None:
        return result
    handoff_dir = root / "hil-results" / "pr-handoff" / args.run_id
    return (
        0
        if services.onboard_import_review(
            args.archive,
            handoff_dir,
            args.tier,
            repo_root=root,
            matrix_path=args.matrix,
            review_completed=True,
            reviewed_run_id=args.run_id,
        )
        else 2
    )


def _review_command(
    args: argparse.Namespace, root: Any, services: OfflineCommandServices
) -> int:
    if args.interactive:
        return _interactive_review_command(args, root, services)
    if args.tier != "bronze":
        raise HAAPIError("--tier applies only to --interactive review")
    from .review import review_imported_run

    if args.apply and not _review_checkout_is_safe(args, root, services):
        return 2
    return review_imported_run(
        args.matrix,
        run_id=args.run_id,
        review_file=args.review_file,
        apply=args.apply,
        repo_root=root,
    )


def _tiers_command(
    args: argparse.Namespace, root: Any, _services: OfflineCommandServices
) -> int:
    from scripts.hil.qualification_validation import validate_matrix

    from .tiers import evaluate_tiers

    try:
        payload = json.loads(args.matrix.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as ex:
        raise HAAPIError("Unable to read qualification matrix") from ex
    errors, _ = validate_matrix(
        payload,
        matrix_path=args.matrix,
        require_pass=False,
        max_age_days=None,
        repo_root=root,
    )
    if errors:
        raise HAAPIError("Qualification matrix validation failed: " + "; ".join(errors))
    present(
        json.dumps(evaluate_tiers(payload, repo_root=root), indent=2, sort_keys=True)
    )
    return 0


def _report_command(
    args: argparse.Namespace, _root: Any, services: OfflineCommandServices
) -> int:
    services.write_report(args.run_directory)
    present("HIL report written to: public/report.md")
    return 0


def _export_command(
    args: argparse.Namespace, _root: Any, services: OfflineCommandServices
) -> int:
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
