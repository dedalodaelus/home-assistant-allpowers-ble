"""Compatibility facade for imported Bronze and tier evidence reviews."""

from __future__ import annotations

from ._review.core import (
    UTC as UTC,
    datetime as datetime,
    hashlib as hashlib,
    json as json,
    Path as Path,
    re as re,
    stat as stat,
    tempfile as tempfile,
    Any as Any,
    HAAPIError as HAAPIError,
    _bronze_samples_fresh as _bronze_samples_fresh,
    present as present,
    _atomic_write as _atomic_write,
    _canonical_model as _canonical_model,
    _canonical_content_sha256 as _canonical_content_sha256,
    _reject_symlink_components as _reject_symlink_components,
    DEFAULT_ROOT as DEFAULT_ROOT,
    validation as validation,
    CLAIMS as CLAIMS,
    STATUS_REQUEST_HEX as STATUS_REQUEST_HEX,
    _json as _json,
    _evidence as _evidence,
    _verified_members as _verified_members,
    _review_file as _review_file,
    _TIER_STEP_FEATURES as _TIER_STEP_FEATURES,
    _attained_tier as _attained_tier,
    _attained_assurance as _attained_assurance,
)
from ._review.bronze import review_imported_run as _review_imported_run_impl
from ._review.claim_support import (
    _claim_support as _claim_support,
    _evidence_digests as _evidence_digests,
    _matrix_evidence_paths as _matrix_evidence_paths,
    _record_suspended_legacy_reviews as _record_suspended_legacy_reviews,
    _rows as _rows,
    _suspend_legacy_bronze_evidence as _suspend_legacy_bronze_evidence,
    _suspend_legacy_tier_evidence as _suspend_legacy_tier_evidence,
    _validate_review_matrix as _validate_review_matrix,
)
from ._review.tier import review_imported_tier_run as review_imported_tier_run
from ._review.tier_evidence import (
    _reconnect_review_candidate as _reconnect_review_candidate,
    _tier_review_file as _tier_review_file,
)


def review_imported_run(
    matrix_path: Path,
    *,
    run_id: str,
    review_file: Path,
    apply: bool = False,
    repo_root: Path = DEFAULT_ROOT,
) -> int:
    """Preserve facade-level persistence injection for compatibility callers."""
    return _review_imported_run_impl(
        matrix_path,
        run_id=run_id,
        review_file=review_file,
        apply=apply,
        repo_root=repo_root,
        atomic_write=_atomic_write,
    )


__all__ = (
    "UTC",
    "datetime",
    "hashlib",
    "json",
    "Path",
    "re",
    "stat",
    "tempfile",
    "Any",
    "HAAPIError",
    "_bronze_samples_fresh",
    "present",
    "_atomic_write",
    "_canonical_model",
    "_canonical_content_sha256",
    "_reject_symlink_components",
    "DEFAULT_ROOT",
    "validation",
    "CLAIMS",
    "STATUS_REQUEST_HEX",
    "_json",
    "_evidence",
    "_verified_members",
    "_review_file",
    "_TIER_STEP_FEATURES",
    "_attained_tier",
    "_attained_assurance",
    "review_imported_run",
    "review_imported_tier_run",
    "_claim_support",
    "_evidence_digests",
    "_matrix_evidence_paths",
    "_record_suspended_legacy_reviews",
    "_rows",
    "_suspend_legacy_bronze_evidence",
    "_suspend_legacy_tier_evidence",
    "_validate_review_matrix",
    "_reconnect_review_candidate",
    "_tier_review_file",
)
