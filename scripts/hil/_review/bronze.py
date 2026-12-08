"""Extracted evidence review logic."""

from __future__ import annotations

from . import core as _core
from .claim_support import (
    _claim_support,
    _evidence_digests,
    _record_suspended_legacy_reviews,
    _suspend_legacy_bronze_evidence,
    _suspend_legacy_tier_evidence,
)


def _load_review_target(
    matrix_path: _core.Path, *, run_id: str, root: _core.Path
) -> tuple[
    _core.Path, bytes, dict[str, _core.Any], dict[str, _core.Any], dict[str, _core.Any]
]:
    matrix_path = matrix_path.absolute()
    _core._reject_symlink_components(matrix_path, root)
    try:
        matrix_path.relative_to(root)
        before = matrix_path.read_bytes()
        matrix = _core.json.loads(before)
    except (ValueError, OSError, UnicodeError) as exc:
        raise _core.HAAPIError(
            "Unable to read in-repository qualification matrix"
        ) from exc
    if not isinstance(matrix, dict) or matrix.get("schema_version") != 3:
        raise _core.HAAPIError("Qualification matrix must use schema v3")
    errors, _ = _core.validation.validate_matrix(
        matrix,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
        repo_root=root,
        allow_legacy_bronze_review=True,
        allow_legacy_tier_review=True,
    )
    if errors:
        raise _core.HAAPIError(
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
        raise _core.HAAPIError("Imported archive run was not found")
    revision, run = found
    return matrix_path, before, matrix, revision, run


def _protocol_capture_rows(
    members: dict[str, bytes],
    *,
    run_rel: _core.Path,
    revision: dict[str, _core.Any],
    updated: dict[str, _core.Any],
) -> tuple[str, bytes]:
    capture_rel = (run_rel / "bronze-protocol-capture.jsonl").as_posix()
    bronze = _core.json.loads(members["tier-bronze-read-only.json"])
    scope = {
        "revision_id": revision["id"],
        "model": revision["model"],
        "hardware_revision": revision["hardware_version"],
        "firmware_version": updated["firmware_version"],
        "route": updated["route"],
        "run_id": updated["run_id"],
        "captured_at": updated["captured_at"],
        "session_id": updated["session_id"],
        "build_fingerprint": updated["build_fingerprint"],
    }
    capture_rows = [
        {
            **scope,
            "capture_id": bronze["protocol_capture_id"],
            "session_generation": bronze["protocol_session_generation"],
            "seq": bronze["protocol_status_request_seq"],
            "scenario": "read_only_snapshot",
            "operation_id": "read_only_snapshot",
            "event": "write_attempt",
            "direction": "write",
            "frame_hex": _core.STATUS_REQUEST_HEX,
            "verdict": "ok",
        },
        {
            **scope,
            "capture_id": bronze["protocol_capture_id"],
            "session_generation": bronze["protocol_session_generation"],
            "seq": bronze["protocol_status_write_ok_seq"],
            "scenario": "read_only_snapshot",
            "operation_id": "read_only_snapshot",
            "event": "write_ok",
            "direction": "write",
            "verdict": "ok",
        },
        {
            **scope,
            "capture_id": bronze["protocol_capture_id"],
            "session_generation": bronze["protocol_session_generation"],
            "seq": bronze["protocol_decoded_response_seq"],
            "scenario": "read_only_snapshot",
            "operation_id": "read_only_snapshot",
            "event": "status_data_decoded",
            "direction": "notify",
            "verdict": "ok",
        },
    ]
    capture_rows.sort(key=lambda row: row["seq"])
    content = "".join(
        _core.json.dumps(row, sort_keys=True) + "\n" for row in capture_rows
    ).encode()
    return capture_rel, content


def _telemetry_freshness(members: dict[str, bytes]) -> dict[str, _core.Any]:
    telemetry_fields = {"battery", "input_power", "output_power", "remaining_time"}
    samples = _core.json.loads(members["tier-bronze-read-only.json"])["samples"]
    ages = [
        record["sample_age_seconds"]
        for sample in samples
        for key, record in sample["telemetry"].items()
        if key in telemetry_fields
        and record.get("verified") is True
        and type(record.get("sample_age_seconds")) is int
    ]
    recent_rest_ages = [
        min(
            record["sample_age_seconds"]
            for key, record in sample["telemetry"].items()
            if key in telemetry_fields
            and record.get("verified") is True
            and type(record.get("sample_age_seconds")) is int
            and 0 <= record["sample_age_seconds"] <= 60
        )
        for sample in samples
        if any(
            key in telemetry_fields
            and record.get("verified") is True
            and type(record.get("sample_age_seconds")) is int
            and 0 <= record["sample_age_seconds"] <= 60
            for key, record in sample["telemetry"].items()
        )
    ]
    rest_is_fresh = len(recent_rest_ages) == len(samples)
    return {
        "fresh": True,
        "plausible": True,
        "sample_age_seconds": max(recent_rest_ages) if rest_is_fresh else max(ages),
        "freshness_basis": (
            "recent_rest_sample" if rest_is_fresh else "capture_bound_status"
        ),
    }


def _build_claim_artifact(
    claim: str,
    *,
    revision: dict[str, _core.Any],
    updated: dict[str, _core.Any],
    run_rel: _core.Path,
    members: dict[str, bytes],
) -> tuple[str, bytes, str | None, bytes | None]:
    capture_rel = None
    capture_content = None
    if claim == "protocol_probe":
        capture_rel, capture_content = _protocol_capture_rows(
            members, run_rel=run_rel, revision=revision, updated=updated
        )
    artifact: dict[str, _core.Any] = {
        "artifact_type": "bronze_evidence",
        "claim": claim,
        "revision_id": revision["id"],
        "model": revision["model"],
        "hardware_revision": revision["hardware_version"],
        "firmware_version": updated["firmware_version"],
        "route": updated["route"],
        "run_id": updated["run_id"],
        "session_id": updated["session_id"],
        "build_fingerprint": updated["build_fingerprint"],
        "captured_at": updated["captured_at"],
    }
    if claim == "identity":
        artifact["identity_confirmed"] = True
    elif capture_rel is not None:
        artifact["capture_evidence"] = capture_rel
    else:
        artifact.update(_telemetry_freshness(members))
    artifact_rel = (run_rel / f"bronze-{claim}-claim.json").as_posix()
    artifact_content = (
        _core.json.dumps(artifact, sort_keys=True, indent=2) + "\n"
    ).encode()
    return artifact_rel, artifact_content, capture_rel, capture_content


def _apply_bronze_claim_decisions(
    *,
    root: _core.Path,
    run_rel: _core.Path,
    revision: dict[str, _core.Any],
    run: dict[str, _core.Any],
    members: dict[str, bytes],
    updated: dict[str, _core.Any],
    previous_bronze: dict[str, _core.Any],
    decisions: dict[str, str],
    assurance: str,
    reviewer: str,
    reviewed_at: str,
    files: dict[_core.Path, bytes],
) -> dict[str, _core.Any]:
    for claim in _core.CLAIMS:
        supported, evidence, _checks = _claim_support(claim, revision, run, members)
        passed = decisions[claim] == "pass" and supported and assurance != "unknown"
        item: dict[str, _core.Any] = {"status": "inconclusive", "evidence": []}
        if passed:
            artifact_rel, artifact_content, capture_rel, capture_content = (
                _build_claim_artifact(
                    claim,
                    revision=revision,
                    updated=updated,
                    run_rel=run_rel,
                    members=members,
                )
            )
            if capture_rel is not None and capture_content is not None:
                files[root / capture_rel] = capture_content
                evidence.append(capture_rel)
            files[root / artifact_rel] = artifact_content
            evidence.append(artifact_rel)
            item = {
                "status": "pass",
                "evidence": evidence,
                "claim_artifact": artifact_rel,
                "physical_review": {
                    "outcome": "confirmed_pass",
                    "reviewed_by": reviewer,
                    "reviewed_at": reviewed_at,
                    "assurance": assurance,
                },
            }
            if capture_rel is not None:
                item["capture_evidence"] = capture_rel
        else:
            item["rationale"] = (
                "Review declined or imported machine evidence did not satisfy the Bronze claim contract."
            )
        previous_claim = previous_bronze.get(claim)
        previous_review = (
            previous_claim.get("physical_review")
            if isinstance(previous_claim, dict)
            else None
        )
        previous_pass_is_attested = (
            isinstance(previous_claim, dict)
            and previous_claim.get("status") == "pass"
            and isinstance(previous_review, dict)
            and previous_review.get("assurance")
            in {"operator_attested", "independently_reviewed"}
        )
        if passed or not previous_pass_is_attested:
            updated["bronze_evidence"][claim] = item
        if passed:
            for relative in evidence:
                if relative not in updated["evidence"]:
                    updated["evidence"].append(relative)
    for item in updated["bronze_evidence"].values():
        if item.get("status") == "pass":
            item["physical_review"]["evidence_sha256"] = _evidence_digests(
                item["evidence"], files, root
            )
    return updated


def _replace_reviewed_run_and_suspend_legacy(
    matrix: dict[str, _core.Any],
    *,
    updated: dict[str, _core.Any],
    run_id: str,
) -> dict[str, _core.Any]:
    proposed = _core.json.loads(_core.json.dumps(matrix))
    for proposed_revision in proposed.get("revisions", []):
        if not isinstance(proposed_revision, dict):
            continue
        proposed_runs = proposed_revision.get("runs")
        if not isinstance(proposed_runs, list):
            continue
        for index, candidate in enumerate(proposed_runs):
            if not isinstance(candidate, dict):
                continue
            if candidate.get("run_id") == run_id:
                proposed_runs[index] = updated
                continue
            if not str(candidate.get("run_id", "")).startswith("archive-"):
                continue
            suspended_bronze = _suspend_legacy_bronze_evidence(candidate)
            suspended_tier = _suspend_legacy_tier_evidence(candidate)
            _record_suspended_legacy_reviews(
                candidate, bronze=suspended_bronze, tier=suspended_tier
            )
    proposed["generated_at"] = _core.datetime.now(_core.UTC).date().isoformat()
    return proposed


def review_imported_run(
    matrix_path: _core.Path,
    *,
    run_id: str,
    review_file: _core.Path,
    apply: bool = False,
    repo_root: _core.Path = _core.DEFAULT_ROOT,
    atomic_write: _core.Any = None,
) -> int:
    """Preview/apply digest-bound Bronze claims for a previously imported archive."""
    if atomic_write is None:
        atomic_write = _core._atomic_write
    root = repo_root.absolute()
    matrix_path, before, matrix, revision, run = _load_review_target(
        matrix_path, run_id=run_id, root=root
    )
    reviewer, reviewed_at, assurance, decisions = _core._review_file(review_file, run)
    members = _core._verified_members(run, root)
    files: dict[_core.Path, bytes] = {}
    updated = _core.json.loads(_core.json.dumps(run))
    if not (
        updated.get("authorization_context") == "production"
        and updated.get("authorization_context_source") == "reviewed_production_session"
    ):
        updated["authorization_context"] = "read_only"
        updated["authorization_context_source"] = "verified_read_only_session"
    updated["qualification_status"] = "pending"
    legacy_tier_evidence = _suspend_legacy_tier_evidence(updated)
    previous_bronze = updated.get("bronze_evidence")
    if not isinstance(previous_bronze, dict):
        previous_bronze = {}
    legacy_physical_reviews = {
        claim: _core.json.loads(_core.json.dumps(item["physical_review"]))
        for claim, item in previous_bronze.items()
        if isinstance(item, dict)
        and item.get("status") == "pass"
        and isinstance(item.get("physical_review"), dict)
        and item["physical_review"].get("assurance")
        not in {"operator_attested", "independently_reviewed"}
    }
    updated["bronze_evidence"] = dict(previous_bronze)
    run_rel = _core.Path("tests/hil/fixtures") / revision["id"] / "runs" / run_id
    updated = _apply_bronze_claim_decisions(
        root=root,
        run_rel=run_rel,
        revision=revision,
        run=run,
        members=members,
        updated=updated,
        previous_bronze=previous_bronze,
        decisions=decisions,
        assurance=assurance,
        reviewer=reviewer,
        reviewed_at=reviewed_at,
        files=files,
    )
    proposed = _replace_reviewed_run_and_suspend_legacy(
        matrix, updated=updated, run_id=run_id
    )
    statuses = {
        claim: item["status"] for claim, item in updated["bronze_evidence"].items()
    }
    history = updated.get("review_history")
    if not isinstance(history, list):
        history = []
    if legacy_physical_reviews:
        legacy_reviewers = {
            item.get("reviewed_by")
            for item in legacy_physical_reviews.values()
            if isinstance(item.get("reviewed_by"), str)
        }
        legacy_reviewed_ats = {
            item.get("reviewed_at")
            for item in legacy_physical_reviews.values()
            if isinstance(item.get("reviewed_at"), str)
        }
        history.append(
            {
                "tier": "bronze",
                "reviewed_by": (
                    next(iter(legacy_reviewers))
                    if len(legacy_reviewers) == 1
                    else "legacy review history"
                ),
                "reviewed_at": (
                    next(iter(legacy_reviewed_ats))
                    if len(legacy_reviewed_ats) == 1
                    else run["captured_at"]
                ),
                "assurance": "unknown",
                "claims": {
                    claim: previous_bronze.get(claim, {}).get("status", "unknown")
                    for claim in _core.CLAIMS
                },
                "legacy_physical_reviews": legacy_physical_reviews,
                "archive_sha256": run["archive_sha256"],
            }
        )
    history.append(
        {
            "tier": "bronze",
            "reviewed_by": reviewer,
            "reviewed_at": reviewed_at,
            "assurance": assurance,
            "claims": dict(decisions),
            "archive_sha256": run["archive_sha256"],
        }
    )
    updated["review_history"] = history
    if legacy_tier_evidence:
        history.append(
            {
                "tier": "silver",
                "reviewed_by": "legacy review history",
                "reviewed_at": run["captured_at"],
                "assurance": "unknown",
                "legacy_tier_evidence": legacy_tier_evidence,
                "archive_sha256": run["archive_sha256"],
            }
        )
        updated["review_history"] = history
    from ..tiers import evaluate_tiers

    summary = {
        "run_id": run_id,
        "reviewed_by": reviewer,
        "assurance": assurance,
        "bronze_claims": statuses,
        "applied": apply,
    }
    if not apply:
        current_tier_result = evaluate_tiers(matrix, repo_root=root)
        summary["current_attained_tier"] = _core._attained_tier(
            current_tier_result, revision, run
        )
        summary["current_attained_assurance"] = _core._attained_assurance(
            current_tier_result, revision, run
        )
        _core.present(_core.json.dumps(summary, sort_keys=True, indent=2))
        return 0
    created: list[_core.Path] = []
    try:
        for path, content in files.items():
            _core._reject_symlink_components(path, root)
            if path.exists():
                if path.is_symlink() or path.read_bytes() != content:
                    raise _core.HAAPIError("Review evidence path conflicts")
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, content)
            created.append(path)
        errors, _ = _core.validation.validate_matrix(
            proposed,
            matrix_path=matrix_path,
            require_pass=False,
            max_age_days=None,
            repo_root=root,
        )
        if errors:
            raise _core.HAAPIError(
                "Reviewed matrix failed validation: " + "; ".join(errors)
            )
        tier_result = evaluate_tiers(proposed, repo_root=root)
        summary["attained_tier"] = _core._attained_tier(tier_result, revision, run)
        summary["attained_assurance"] = _core._attained_assurance(
            tier_result, revision, run
        )
        if matrix_path.is_symlink() or matrix_path.read_bytes() != before:
            raise _core.HAAPIError("Qualification matrix changed during review")
        atomic_write(
            matrix_path,
            (_core.json.dumps(proposed, indent=2, ensure_ascii=False) + "\n").encode(),
        )
    except BaseException:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise
    _core.present(_core.json.dumps(summary, sort_keys=True, indent=2))
    _core.present(_core.json.dumps(tier_result, sort_keys=True, indent=2))
    return 0
