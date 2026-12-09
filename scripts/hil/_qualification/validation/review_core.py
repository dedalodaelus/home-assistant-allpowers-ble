from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any
from scripts.hil._qualification.proofs.captures import _has_bound_capture
from scripts.hil._qualification.provenance import _evidence_digests
from scripts.hil._qualification.schema import (
    STATUSES,
    STRICT_CAPABILITY_STATUSES,
    STRICT_SCENARIO_STATUSES,
    _error,
)
from scripts.hil._qualification.provenance import _check_evidence
from scripts.hil._qualification.proofs.restoration import (
    _check_feature_restoration,
    _check_output_transitions,
)
from scripts.hil._qualification.proofs.soak import _valid_tier_soak
from scripts.hil._qualification.context import resolve_root


def _check_physical_review(
    item: dict[str, Any],
    status: str,
    context: str,
    errors: list[str],
    *,
    allow_legacy_unknown_assurance: bool = False,
    repo_root: Path | None = None,
) -> None:
    review = item.get("physical_review")
    if not isinstance(review, dict):
        _error(errors, f"{context} requires a physical_review record with assurance")
        return
    expected = "confirmed_pass" if status == "pass" else "confirmed_fail"
    reviewed_at = review.get("reviewed_at")
    if not isinstance(reviewed_at, str):
        _error(errors, f"{context} physical_review has an invalid timestamp")
        return
    try:
        parsed = datetime.fromisoformat(reviewed_at.replace("Z", "+00:00"))
    except AttributeError, ValueError:
        parsed = None
    digest_manifest = _evidence_digests(item.get("evidence"), repo_root=repo_root)
    legacy_unknown_assurance = (
        allow_legacy_unknown_assurance and "assurance" not in review
    )
    if (
        review.get("outcome") != expected
        or not isinstance(review.get("reviewed_by"), str)
        or not review["reviewed_by"].strip()
        or (
            review.get("assurance")
            not in {"operator_attested", "independently_reviewed"}
            and not legacy_unknown_assurance
        )
        or (
            "reviewer_independent_from_operator" in review
            and type(review.get("reviewer_independent_from_operator")) is not bool
        )
        or (
            not legacy_unknown_assurance
            and "reviewer_independent_from_operator" in review
            and review.get("reviewer_independent_from_operator")
            is not (review.get("assurance") == "independently_reviewed")
        )
        or parsed is None
        or parsed.tzinfo is None
        or digest_manifest is None
        or (
            "evidence_sha256" in review
            and review.get("evidence_sha256") != digest_manifest
        )
        or ("evidence_sha256" not in review and not legacy_unknown_assurance)
    ):
        _error(
            errors,
            f"{context} physical_review must record valid assurance, confirm the result, and bind its evidence digest",
        )


def _valid_reviewed_absence(
    item: dict[str, Any],
    feature: str,
    run: dict[str, Any],
    revision_id: str,
    revision_model: str,
    hardware_revision: str,
    *,
    allow_legacy_unknown_assurance: bool = False,
    repo_root: Path | None = None,
) -> bool:
    reviewer = item.get("reviewed_by")
    reviewed_at = item.get("reviewed_at")
    if not isinstance(reviewed_at, str):
        return False
    try:
        parsed = datetime.fromisoformat(reviewed_at.replace("Z", "+00:00"))
    except AttributeError, ValueError:
        return False
    assurance = item.get("assurance")
    legacy_unknown_assurance = (
        allow_legacy_unknown_assurance and "assurance" not in item
    )
    if (
        not isinstance(reviewer, str)
        or not reviewer.strip()
        or parsed.tzinfo is None
        or (
            assurance not in {"operator_attested", "independently_reviewed"}
            and not legacy_unknown_assurance
        )
    ):
        return False
    evidence = item.get("evidence")
    digest_manifest = _evidence_digests(evidence, repo_root=repo_root)
    if (
        digest_manifest is None
        or (
            "evidence_sha256" in item and item.get("evidence_sha256") != digest_manifest
        )
        or ("evidence_sha256" not in item and not legacy_unknown_assurance)
    ):
        return False
    if not str(run.get("run_id", "")).startswith("archive-"):
        return True
    expected_scope = {
        "revision_id": revision_id,
        "model": revision_model,
        "hardware_revision": hardware_revision,
        "firmware_version": run.get("firmware_version"),
        "run_id": run.get("run_id"),
        "captured_at": run.get("captured_at"),
        "session_id": run.get("session_id"),
        "build_fingerprint": run.get("build_fingerprint"),
        "route": run.get("route"),
    }
    proof = None
    session = None
    root = resolve_root(repo_root)
    if not isinstance(evidence, list):
        return False
    for relative in evidence:
        if not isinstance(relative, str):
            continue
        try:
            path = (root / relative).resolve()
            path.relative_to(root)
            payload = json.loads(path.read_text(encoding="utf-8"))
        except OSError, UnicodeError, ValueError, TypeError:
            continue
        if (
            isinstance(payload, dict)
            and payload.get("artifact_type") == "physical_absence"
        ):
            proof = payload
        if (
            isinstance(payload, dict)
            and isinstance(payload.get("data"), dict)
            and isinstance(payload["data"].get("test_plan"), dict)
        ):
            session = payload
    if not isinstance(proof, dict) or not isinstance(session, dict):
        return False
    if not all(proof.get(key) == value for key, value in expected_scope.items()):
        return False
    if not (
        proof.get("feature") == feature
        and proof.get("physical_absence_confirmed") is True
        and proof.get("safe_disable_confirmed") is True
        and proof.get("reviewed_by") == reviewer
        and (
            proof.get("assurance") == assurance
            if not legacy_unknown_assurance
            else "assurance" not in proof
        )
        and proof.get("source_step_id")
        == {
            "ac_output": "ac_output_cycle",
            "dc_output": "dc_output_cycle",
            "light_output": "light_output_cycle",
        }.get(feature)
    ):
        return False
    data = session.get("data", {})
    plan = data.get("test_plan", {}) if isinstance(data, dict) else {}
    device = data.get("device", {}) if isinstance(data, dict) else {}
    from scripts.hil.importer import _canonical_model

    canonical_revision_model = _canonical_model(revision_model)
    canonical_plan_model = _canonical_model(
        plan.get("device", {}).get("model") if isinstance(plan, dict) else None
    )
    canonical_device_model = _canonical_model(
        device.get("model", {}).get("value") if isinstance(device, dict) else None
    )
    return bool(
        isinstance(plan, dict)
        and canonical_revision_model is not None
        and canonical_plan_model == canonical_revision_model
        and canonical_device_model == canonical_revision_model
        and isinstance(device, dict)
        and device.get("hardware_version", {}).get("value") == hardware_revision
        and device.get("firmware_version", {}).get("value")
        == run.get("firmware_version")
        and any(
            isinstance(step, dict)
            and step.get("feature") == feature
            and step.get("physical_presence") == "absent"
            and step.get("eligibility") == "not_applicable"
            and "runtime profile substantiates physical absence"
            in step.get("reasons", [])
            for step in plan.get("steps", [])
        )
    )


def _check_result_map(
    results: Any,
    expected: tuple[str, ...],
    context: str,
    errors: list[str],
    *,
    require_pass: bool,
    route: Any,
    revision_id: str,
    firmware_version: Any,
    run_id: Any,
    captured_at: Any,
    session_id: Any,
    build_fingerprint: Any,
    capability: bool = False,
    strict_keys: set[str] | None = None,
    tier_evidence: bool = False,
    require_final_restoration: bool = False,
    allow_legacy_tier_review: bool = False,
    repo_root: Path | None = None,
) -> None:
    if not isinstance(results, dict):
        _error(errors, f"{context} must be an object")
        return
    for key in expected:
        item = results.get(key)
        item_context = f"{context} {key}"
        if not isinstance(item, dict):
            _error(errors, f"{item_context} must be an object")
            continue
        status = item.get("status")
        if not isinstance(status, str) or status not in STATUSES:
            _error(errors, f"{item_context} status must be one of {sorted(STATUSES)}")
        _check_evidence(
            item.get("evidence"),
            item_context,
            errors,
            required=status in {"pass", "fail"}
            or (require_pass and capability and status == "not_applicable"),
            repo_root=repo_root,
        )
        if status in {"pass", "fail"}:
            _check_physical_review(
                item,
                status,
                item_context,
                errors,
                allow_legacy_unknown_assurance=allow_legacy_tier_review,
                repo_root=repo_root,
            )
        if status == "not_applicable" and not (
            isinstance(item.get("rationale"), str) and item["rationale"].strip()
        ):
            _error(errors, f"{item_context} not_applicable status requires a rationale")
        if tier_evidence and status == "pass":
            item_scope = {
                "route": route,
                "revision_id": revision_id,
                "firmware_version": firmware_version,
                "run_id": run_id,
                "captured_at": captured_at,
                "session_id": session_id,
                "build_fingerprint": build_fingerprint,
            }
            if capability and key in {"ac_output", "dc_output", "light_output"}:
                _check_output_transitions(
                    item,
                    item_context,
                    key,
                    errors,
                    scope=item_scope,
                    require_final_restoration=require_final_restoration,
                    allow_legacy_tier_review=allow_legacy_tier_review,
                    repo_root=repo_root,
                )
            elif capability:
                _check_feature_restoration(
                    item,
                    item_context,
                    key,
                    errors,
                    scope=item_scope,
                    repo_root=repo_root,
                )
            elif key == "soak_24h" and not _valid_tier_soak(
                item, item_scope, repo_root
            ):
                _error(
                    errors,
                    f"{item_context} PASS requires a complete uninterrupted 24-hour soak artifact",
                )
        optional_vendor_app = not capability and key == "vendor_app_contention"
        key_is_strict = strict_keys is None or key in strict_keys
        if (
            require_pass
            and key_is_strict
            and (not optional_vendor_app or status == "pass")
        ):
            acceptable = (
                STRICT_CAPABILITY_STATUSES if capability else STRICT_SCENARIO_STATUSES
            )
            if status not in acceptable:
                expected_status = (
                    "pass or justified not_applicable" if capability else "pass"
                )
                _error(
                    errors,
                    f"{item_context} must be {expected_status} in require-pass mode",
                )
            elif status == "not_applicable" and capability:
                # Physical absence is reviewed through feature_presence evidence,
                # not a fabricated GATT operation for a control that does not exist.
                pass
            elif not _has_bound_capture(
                item.get("evidence"),
                route=route,
                revision_id=revision_id,
                firmware_version=firmware_version,
                run_id=run_id,
                captured_at=captured_at,
                session_id=session_id,
                build_fingerprint=build_fingerprint,
                result_key=key,
                capability=capability,
                expected_verdict="not_applicable"
                if status == "not_applicable"
                else "ok",
                repo_root=repo_root,
            ):
                _error(
                    errors,
                    f"{item_context} evidence must contain a route- and operation-bound capture row",
                )
