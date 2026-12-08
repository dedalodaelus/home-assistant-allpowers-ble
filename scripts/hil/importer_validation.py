"""Validation and revision preparation for imported HIL evidence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .api import HAAPIError
from .archive_import_identity import _canonical_model, _revision_id


def load_validated_matrix(
    matrix_path: Path,
    repo_root: Path,
    *,
    reject_symlink_components: Any,
    validate_matrix_fn: Any,
) -> tuple[Path, bytes, dict[str, Any]]:
    matrix_path = matrix_path.absolute()
    try:
        matrix_path.relative_to(repo_root.absolute())
    except ValueError as exc:
        raise HAAPIError("Qualification matrix must be inside the repository") from exc
    reject_symlink_components(matrix_path, repo_root)
    if not matrix_path.is_file():
        raise HAAPIError("Qualification matrix not found")
    try:
        matrix_bytes = matrix_path.read_bytes()
        matrix = json.loads(matrix_bytes)
    except (OSError, ValueError) as exc:
        raise HAAPIError("Unable to read qualification matrix") from exc
    if (
        not isinstance(matrix, dict)
        or matrix.get("schema_version") != 3
        or not isinstance(matrix.get("revisions"), list)
    ):
        raise HAAPIError("Qualification matrix must use schema v3")
    matrix_errors, _ = validate_matrix_fn(
        matrix,
        matrix_path=matrix_path,
        repo_root=repo_root,
        require_pass=False,
        max_age_days=30,
        # Keep importer-specific conflict diagnostics; _apply_proposal
        # validates provenance before writing.
        check_archive_provenance=False,
    )
    if matrix_errors:
        raise HAAPIError(
            "Existing qualification matrix is invalid: " + "; ".join(matrix_errors)
        )
    return matrix_path, matrix_bytes, matrix


def _resolve_revision(
    revisions: list[Any],
    *,
    model: str | None,
    hardware: str | None,
    fallback_digest: str,
    content_sha256: str,
) -> tuple[str, dict[str, Any] | None]:
    revision_id = _revision_id(model, hardware, fallback_digest)
    existing = next(
        (
            revision
            for revision in revisions
            if isinstance(revision, dict)
            and model is not None
            and hardware is not None
            and _canonical_model(revision.get("model")) == model
            and revision.get("hardware_version") == hardware
        ),
        None,
    )
    if existing is None:
        existing = next(
            (
                revision
                for revision in revisions
                if isinstance(revision, dict) and revision.get("id") == revision_id
            ),
            None,
        )
    if existing is not None:
        return existing["id"], existing
    if any(
        isinstance(revision, dict) and revision.get("id") == revision_id
        for revision in revisions
    ):
        revision_id = f"{revision_id}-{content_sha256[:12]}"
        if any(
            isinstance(revision, dict) and revision.get("id") == revision_id
            for revision in revisions
        ):
            revision_id = f"{revision_id}-{content_sha256}"
    return revision_id, None


def _validate_source_identity(
    revisions: list[Any],
    *,
    source_run_id: str | None,
    revision_id: str,
    firmware: str | None,
    route: str,
    content_sha256: str,
) -> None:
    if source_run_id is None:
        return
    known_source = next(
        (
            (revision, item)
            for revision in revisions
            if isinstance(revision, dict)
            for item in revision.get("runs", [])
            if isinstance(item, dict) and item.get("source_run_id") == source_run_id
        ),
        None,
    )
    if known_source is None:
        return
    prior_revision, prior_run = known_source
    if (
        prior_revision.get("id") != revision_id
        or prior_run.get("firmware_version") != firmware
        or prior_run.get("route") != route
    ):
        raise HAAPIError(
            "Source run identity conflicts with existing firmware or route scope"
        )
    if prior_run.get("content_sha256") != content_sha256:
        raise HAAPIError("Source run identity conflicts with existing contents")


def _prepare_revision(
    existing: dict[str, Any] | None,
    *,
    revision_id: str,
    model: str | None,
    hardware: str | None,
    run_id: str,
    content_sha256: str,
    run: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    if existing is None:
        return (
            {
                "id": revision_id,
                "model": model or "unknown",
                "hardware_version": hardware or "unknown",
                "raw_hardware_version": "unavailable",
                "privacy_review": "pass",
                "runs": [run],
                "legacy_results": [],
            },
            None,
            run,
        )
    new_revision = json.loads(json.dumps(existing))
    if not isinstance(new_revision.get("runs"), list):
        raise HAAPIError("Target revision has invalid runs list")
    existing_runs = new_revision["runs"]
    prior = next(
        (
            item
            for item in existing_runs
            if isinstance(item, dict) and item.get("run_id") == run_id
        ),
        None,
    )
    if prior is not None:
        _validate_idempotent_run(prior, run, content_sha256)
        run = prior
    else:
        existing_runs.append(run)
    return new_revision, prior, run


def _validate_idempotent_run(
    prior: dict[str, Any], run: dict[str, Any], content_sha256: str
) -> None:
    if prior.get("content_sha256") != content_sha256:
        raise HAAPIError("Source run identity conflicts with existing contents")
    # Offline Bronze and tier reviews enrich these fields after import. Compare
    # source-derived fields while preserving review state on idempotent imports.
    review_fields = {
        "archive_sha256",
        "qualification_status",
        "authorization_context",
        "authorization_context_source",
        "bronze_evidence",
        "evidence",
        "feature_presence",
        "review_history",
        "scenarios",
        "write_capabilities",
    }
    if any(
        prior.get(key) != value
        for key, value in run.items()
        if key not in review_fields
    ) or any(key not in run and key not in review_fields for key in prior):
        raise HAAPIError("Source run identity conflicts with existing contents")


def _missing_reasons(
    manifest: dict[str, Any],
    *,
    firmware: str | None,
    route: str,
    completeness: str,
    run: dict[str, Any],
) -> list[str]:
    reasons = [
        "the verified ZIP contract records qualification_status=inconclusive",
        "none of the required physical qualification scenario verdicts is established",
        "none of the write-capability results is qualified",
    ]
    if firmware is None:
        reasons.append("verified firmware version is unavailable")
    if route not in {"local_adapter", "active_proxy"}:
        reasons.append("a single supported route is not verified")
    if completeness != "complete":
        reasons.append(f"capture completeness is {completeness}")
    if run["build_verification"] != "verified":
        reasons.append(f"installed build is {run['build_verification']}")
    if not manifest["captures"]["frames"]:
        reasons.append("public archive contains no frame payloads")
    return reasons
