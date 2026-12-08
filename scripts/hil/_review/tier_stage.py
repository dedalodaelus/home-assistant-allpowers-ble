"""Tier review matrix staging helper."""

from __future__ import annotations

from . import core as _core
from .claim_support import _validate_review_matrix


def _stage_reviewed_matrix(
    matrix: dict[str, _core.Any],
    revision: dict[str, _core.Any],
    run_id: str,
    updated: dict[str, _core.Any],
    new_revision: dict[str, _core.Any],
    applied_capabilities: list[str],
    source_bundle: str,
    source_execution: str,
    files: dict[_core.Path, bytes],
    root: _core.Path,
) -> dict[str, _core.Any]:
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
    proposed["generated_at"] = _core.datetime.now(_core.UTC).date().isoformat()
    proposed["revisions"] = [
        new_revision if item is revision else item for item in matrix["revisions"]
    ]
    validation_errors = _validate_review_matrix(
        proposed,
        root=root,
        files=files,
    )
    if validation_errors:
        raise _core.HAAPIError(
            "Tier review failed schema-v3 validation: " + "; ".join(validation_errors)
        )
    return proposed
