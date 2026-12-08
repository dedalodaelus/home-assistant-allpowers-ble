from __future__ import annotations

from datetime import UTC, date, datetime
import re
from typing import Any, NamedTuple
from pathlib import Path
from scripts.hil._qualification.provenance import (
    _archive_backed_run,
    _valid_archive_provenance,
)
from scripts.hil._qualification.validation.review_claims import _check_bronze_evidence
from scripts.hil._qualification.validation.review_core import (
    _check_result_map,
    _valid_reviewed_absence,
)
from scripts.hil._qualification.schema import (
    BUILD_VERIFICATION,
    CAPTURE_COMPLETENESS,
    REQUIRED_SCENARIOS,
    REQUIRED_WRITE_CAPABILITIES,
    RUN_ROUTES,
    STATUSES,
    VERIFIED_ROUTES,
    _error,
)
from scripts.hil._qualification.provenance import (
    _check_evidence,
)


class _RunMetadata(NamedTuple):
    run_id: Any
    route: Any
    firmware: Any
    captured_at: Any
    captured_date: date | None
    session_id: Any
    build_fingerprint: Any
    build_verification: Any
    completeness: Any
    evidence: Any
    archive_backed: bool


def _capture_date(captured_at: Any, context: str, errors: list[str]) -> date | None:
    if captured_at is None:
        return None
    if not isinstance(captured_at, str):
        _error(errors, f"{context} captured_at must be an ISO-8601 timestamp")
        return None
    try:
        parsed = datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
    except ValueError:
        _error(errors, f"{context} captured_at must include a timezone")
        return None
    parsed_capture = parsed.astimezone(UTC)
    if parsed_capture > datetime.now(UTC):
        _error(errors, f"{context} captured_at is in the future")
    return parsed_capture.date()


def _validate_run_metadata(
    run: dict[str, Any],
    context: str,
    errors: list[str],
    *,
    require_pass: bool,
    repo_root: Path | None,
) -> _RunMetadata:
    run_id = run.get("run_id")
    if not isinstance(run_id, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", run_id
    ):
        _error(errors, f"{context} run_id must be a stable opaque identifier")
    route = run.get("route")
    if not isinstance(route, str) or route not in RUN_ROUTES:
        _error(errors, f"{context} route must be one of {sorted(RUN_ROUTES)}")
    firmware = run.get("firmware_version")
    if firmware is not None and (not isinstance(firmware, str) or not firmware.strip()):
        _error(errors, f"{context} firmware_version must be a non-empty string or null")
    if (
        isinstance(route, str)
        and route in VERIFIED_ROUTES
        and firmware is None
        and require_pass
    ):
        _error(errors, f"{context} cannot qualify without a firmware_version")
    captured_at = run.get("captured_at")
    captured_date = _capture_date(captured_at, context, errors)
    session_id = run.get("session_id")
    if not isinstance(session_id, str) or not session_id.strip():
        _error(errors, f"{context} session_id must be an explicit non-empty value")
    build_fingerprint = run.get("build_fingerprint")
    if not isinstance(build_fingerprint, str) or not build_fingerprint.strip():
        _error(
            errors, f"{context} build_fingerprint must be an explicit non-empty value"
        )
    for field in ("tool_version", "integration_version"):
        value = run.get(field)
        if not isinstance(value, str) or not value.strip():
            _error(
                errors,
                f"{context} {field} must be a non-empty string (use 'unknown' if unavailable)",
            )
    build_verification = run.get("build_verification")
    if (
        not isinstance(build_verification, str)
        or build_verification not in BUILD_VERIFICATION
    ):
        _error(
            errors,
            f"{context} build_verification must be one of {sorted(BUILD_VERIFICATION)}",
        )
    completeness = run.get("capture_completeness")
    if not isinstance(completeness, str) or completeness not in CAPTURE_COMPLETENESS:
        _error(
            errors,
            f"{context} capture_completeness must be one of {sorted(CAPTURE_COMPLETENESS)}",
        )
    evidence = run.get("evidence")
    _check_evidence(evidence, context, errors, repo_root=repo_root)
    return _RunMetadata(
        run_id,
        route,
        firmware,
        captured_at,
        captured_date,
        session_id,
        build_fingerprint,
        build_verification,
        completeness,
        evidence,
        _archive_backed_run(run),
    )


def _validate_feature_presence(
    run: dict[str, Any],
    context: str,
    errors: list[str],
    *,
    revision_id: str,
    revision_model: str,
    hardware_revision: str,
    allow_legacy_tier_review: bool,
    repo_root: Path | None,
) -> None:
    """Enforce absent/unknown feature semantics against reviewed outcomes."""
    presence = run.get("feature_presence")
    if not isinstance(presence, dict):
        _error(errors, f"{context} feature_presence must be an object")
        return
    for feature in REQUIRED_WRITE_CAPABILITIES:
        item = presence.get(feature)
        if not isinstance(item, dict) or item.get("status") not in {
            "present",
            "absent",
            "unknown",
        }:
            _error(
                errors,
                f"{context} feature_presence {feature} status must be present, absent, or unknown",
            )
        elif item.get("status") == "absent":
            _check_evidence(
                item.get("evidence"),
                f"{context} feature_presence {feature}",
                errors,
                required=True,
                repo_root=repo_root,
            )
            if not _valid_reviewed_absence(
                item,
                feature,
                run,
                revision_id,
                revision_model,
                hardware_revision,
                allow_legacy_unknown_assurance=allow_legacy_tier_review,
                repo_root=repo_root,
            ):
                _error(
                    errors,
                    f"{context} absent feature {feature} requires reviewed evidence and reviewer",
                )
            outcome = run.get("write_capabilities", {}).get(feature, {})
            if isinstance(outcome, dict) and outcome.get("status") == "not_applicable":
                presence_evidence = item.get("evidence", [])
                result_evidence = outcome.get("evidence", [])
                if not isinstance(result_evidence, list) or not set(
                    result_evidence
                ).issubset(set(presence_evidence)):
                    _error(
                        errors,
                        f"{context} not_applicable {feature} must cite its reviewed absence evidence",
                    )
            if isinstance(outcome, dict) and outcome.get("status") == "pass":
                _error(
                    errors,
                    f"{context} absent feature {feature} cannot have a pass outcome",
                )
        elif isinstance(item, dict) and item.get("status") in {"present", "unknown"}:
            outcome = run.get("write_capabilities", {}).get(feature, {})
            if isinstance(outcome, dict) and outcome.get("status") == "not_applicable":
                _error(
                    errors,
                    f"{context} feature {feature} cannot be not_applicable unless reviewed absent",
                )
            if (
                item.get("status") == "unknown"
                and isinstance(outcome, dict)
                and outcome.get("status") == "pass"
            ):
                _error(
                    errors,
                    f"{context} unknown feature {feature} cannot have a pass outcome",
                )


def _validate_authorization_context(
    run: dict[str, Any], context: str, errors: list[str], *, require_pass: bool
) -> None:
    """Bind run authorization labels to their declared provenance and verdicts."""
    authorization_context = run.get("authorization_context")
    authorization_context_source = run.get("authorization_context_source")
    if authorization_context not in {
        "unknown",
        "read_only",
        "production",
        "experimental_hil",
    }:
        _error(
            errors,
            f"{context} authorization_context must be unknown, read_only, production, or experimental_hil",
        )
    if (
        authorization_context == "experimental_hil"
        and run.get("qualification_status") == "pass"
    ):
        _error(
            errors,
            f"{context} experimental_hil run cannot claim production qualification pass",
        )
    if require_pass and authorization_context != "production":
        _error(
            errors,
            f"{context} qualification requires explicit production authorization_context",
        )
    expected_context_source = (
        {
            "read_only": "verified_read_only_session",
            "production": "reviewed_production_session",
            "experimental_hil": "experimental_hil_grant",
            "unknown": "archive_unverified",
        }.get(authorization_context)
        if isinstance(authorization_context, str)
        else None
    )
    if authorization_context_source != expected_context_source:
        _error(
            errors,
            f"{context} authorization_context_source does not verify its authorization_context",
        )
    if authorization_context == "read_only" and any(
        isinstance(item, dict) and item.get("status") in {"pass", "fail"}
        for item in (
            run.get("write_capabilities", {}).values()
            if isinstance(run.get("write_capabilities"), dict)
            else []
        )
    ):
        _error(
            errors,
            f"{context} read_only authorization cannot contain write-capability verdicts",
        )


def _validate_run(
    run: Any,
    context: str,
    errors: list[str],
    *,
    require_pass: bool,
    max_age_days: int | None,
    revision_id: str,
    revision_model: str,
    hardware_revision: str,
    protocol_profile_supported: bool,
    feature_scope: str | None = None,
    check_archive_provenance: bool = True,
    allow_legacy_bronze_review: bool = False,
    allow_legacy_tier_review: bool = False,
    repo_root: Path | None = None,
) -> str | None:
    if not isinstance(run, dict):
        _error(errors, f"{context} must be an object")
        return None
    if require_pass and not protocol_profile_supported:
        _error(
            errors,
            f"{context} uses an unsupported protocol profile; strict PASS supports only documented R600/VOLIX P1800 HW 0.3 profiles",
        )
    metadata = _validate_run_metadata(
        run, context, errors, require_pass=require_pass, repo_root=repo_root
    )
    run_id = metadata.run_id
    route = metadata.route
    firmware = metadata.firmware
    captured_at = metadata.captured_at
    captured_date = metadata.captured_date
    session_id = metadata.session_id
    build_fingerprint = metadata.build_fingerprint
    build_verification = metadata.build_verification
    completeness = metadata.completeness
    run_evidence = metadata.evidence
    archive_backed = metadata.archive_backed
    if (
        archive_backed
        and check_archive_provenance
        and not _valid_archive_provenance(
            run,
            revision_id=revision_id,
            revision_model=revision_model,
            hardware_revision=hardware_revision,
            firmware_version=firmware,
            route=route,
            repo_root=repo_root,
        )
    ):
        _error(errors, f"{context} has invalid imported archive provenance")
    qualification = run.get("qualification_status")
    if not isinstance(qualification, str) or qualification not in STATUSES:
        _error(
            errors, f"{context} qualification_status must be one of {sorted(STATUSES)}"
        )
    if qualification == "not_applicable" and not (
        isinstance(run.get("rationale"), str) and run["rationale"].strip()
    ):
        _error(errors, f"{context} not_applicable status requires a rationale")
    if require_pass:
        if (
            (feature_scope is None and qualification != "pass")
            or route not in VERIFIED_ROUTES
            or firmware is None
            or completeness != "complete"
            or build_verification != "verified"
            or not run_evidence
            or run.get("authorization_context") != "production"
            or run.get("authorization_context_source") != "reviewed_production_session"
            or not isinstance(session_id, str)
            or session_id == "unknown"
            or not isinstance(build_fingerprint, str)
            or re.fullmatch(r"[0-9a-f]{64}", build_fingerprint) is None
            or run.get("installed_fingerprint") != build_fingerprint
            or run.get("checkout_fingerprint") != build_fingerprint
        ):
            _error(
                errors,
                f"{context} lacks complete, attributed evidence for require-pass mode",
            )
        if captured_date is not None:
            age = (datetime.now(UTC).date() - captured_date).days
            if max_age_days is not None and age > max_age_days:
                _error(
                    errors, f"{context} evidence is stale ({age}d > {max_age_days}d)"
                )
    _check_result_map(
        run.get("scenarios"),
        REQUIRED_SCENARIOS,
        f"{context} scenario",
        errors,
        require_pass=require_pass,
        route=route,
        revision_id=revision_id,
        firmware_version=firmware,
        run_id=run_id,
        captured_at=captured_at,
        session_id=session_id,
        build_fingerprint=build_fingerprint,
        strict_keys=set() if feature_scope is not None else None,
        tier_evidence=isinstance(run.get("bronze_evidence"), dict),
        allow_legacy_tier_review=allow_legacy_tier_review,
        repo_root=repo_root,
    )
    _check_result_map(
        run.get("write_capabilities"),
        REQUIRED_WRITE_CAPABILITIES,
        f"{context} write capability",
        errors,
        require_pass=require_pass,
        route=route,
        revision_id=revision_id,
        firmware_version=firmware,
        run_id=run_id,
        captured_at=captured_at,
        session_id=session_id,
        build_fingerprint=build_fingerprint,
        capability=True,
        strict_keys={feature_scope} if feature_scope is not None else None,
        tier_evidence=isinstance(run.get("bronze_evidence"), dict),
        require_final_restoration=archive_backed,
        allow_legacy_tier_review=allow_legacy_tier_review,
        repo_root=repo_root,
    )
    if qualification == "pass":
        result_maps = (run.get("scenarios"), run.get("write_capabilities"))
        has_reviewable_pass = any(
            isinstance(results, dict)
            and any(
                isinstance(item, dict) and item.get("status") == "pass"
                for item in results.values()
            )
            for results in result_maps
        )
        if not has_reviewable_pass:
            _error(
                errors,
                f"{context} qualification_status pass requires at least one reviewed scenario or capability PASS",
            )
    _validate_feature_presence(
        run,
        context,
        errors,
        revision_id=revision_id,
        revision_model=revision_model,
        hardware_revision=hardware_revision,
        allow_legacy_tier_review=allow_legacy_tier_review,
        repo_root=repo_root,
    )
    _validate_authorization_context(run, context, errors, require_pass=require_pass)
    if qualification == "pass" and (
        route not in VERIFIED_ROUTES
        or firmware is None
        or completeness != "complete"
        or build_verification != "verified"
        or not run_evidence
        or captured_date is None
    ):
        _error(
            errors,
            f"{context} cannot claim pass without complete, dated, firmware- and route-attributed evidence",
        )
    _check_bronze_evidence(
        run,
        context,
        revision_id,
        revision_model,
        hardware_revision,
        errors,
        allow_legacy_unknown_assurance=allow_legacy_bronze_review,
        repo_root=repo_root,
    )
    return run_id if isinstance(run_id, str) else None
