from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import re
from typing import Any
from scripts.hil._qualification.context import resolve_root
from scripts.hil._qualification.validation.review_claims import _check_feature_contract
from scripts.hil._qualification.validation.run import _validate_run
from scripts.hil._qualification.schema import (
    MAC_ADDRESS,
    MATRIX_SCHEMA_VERSION,
    REQUIRED_WRITE_CAPABILITIES,
    STATUSES,
    VERIFIED_ROUTES,
    _check_date,
    _error,
    _strings,
    _supports_documented_protocol,
)


def _strict_candidate(run: Any) -> tuple[str, str, datetime] | None:
    """Return only complete, build-verified physical outcomes eligible for strict gating."""
    if not isinstance(run, dict):
        return None
    firmware = run.get("firmware_version")
    route = run.get("route")
    captured_at = run.get("captured_at")
    if (
        not isinstance(firmware, str)
        or not firmware.strip()
        or route not in VERIFIED_ROUTES
        or run.get("capture_completeness") != "complete"
        or run.get("build_verification") != "verified"
        or run.get("authorization_context") != "production"
        or run.get("authorization_context_source") != "reviewed_production_session"
        or not isinstance(run.get("evidence"), list)
        or not run["evidence"]
        or not isinstance(run.get("session_id"), str)
        or not run["session_id"].strip()
        or run["session_id"] == "unknown"
        or not isinstance(run.get("build_fingerprint"), str)
        or re.fullmatch(r"[0-9a-f]{64}", run["build_fingerprint"]) is None
        or run.get("installed_fingerprint") != run.get("build_fingerprint")
        or run.get("checkout_fingerprint") != run.get("build_fingerprint")
        or not isinstance(captured_at, str)
    ):
        return None
    try:
        parsed = datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return firmware, route, parsed.astimezone(UTC)


def _validate_revision_runs(
    runs: list[Any],
    revision: dict[str, Any],
    revision_id: str,
    protocol_profile_supported: bool,
    max_age_days: int | None,
    check_archive_provenance: bool,
    allow_legacy_bronze_review: bool,
    allow_legacy_tier_review: bool,
    root: Path,
    errors: list[str],
    seen_runs: set[str],
) -> tuple[dict[tuple[str, str], list[tuple[datetime, Any]]], set[str]]:
    strict_candidates: dict[tuple[str, str], list[tuple[datetime, Any]]] = {}
    reported_firmwares: set[str] = set()
    for run_index, run in enumerate(runs, 1):
        run_id = _validate_run(
            run,
            f"revision {revision_id} run[{run_index}]",
            errors,
            require_pass=False,
            max_age_days=max_age_days,
            revision_id=revision_id,
            revision_model=revision.get("model", ""),
            hardware_revision=revision.get("hardware_version", ""),
            protocol_profile_supported=protocol_profile_supported,
            check_archive_provenance=check_archive_provenance,
            allow_legacy_bronze_review=allow_legacy_bronze_review,
            allow_legacy_tier_review=allow_legacy_tier_review,
            repo_root=root,
        )
        if run_id is not None:
            if run_id in seen_runs:
                _error(errors, f"duplicate run_id: {run_id}")
            seen_runs.add(run_id)
        if isinstance(run, dict):
            firmware = run.get("firmware_version")
            if isinstance(firmware, str) and firmware.strip():
                reported_firmwares.add(firmware)
        candidate = _strict_candidate(run)
        if candidate is not None:
            firmware, route, captured_at = candidate
            strict_candidates.setdefault((firmware, route), []).append(
                (captured_at, run)
            )
    return strict_candidates, reported_firmwares


def _validate_strict_revision_scope(
    revision: dict[str, Any],
    revision_id: str,
    revision_scope: str | None,
    route_scope: str | None,
    firmware_scope: str | None,
    feature_scope: str | None,
    reported_firmwares: set[str],
    strict_candidates: dict[tuple[str, str], list[tuple[datetime, Any]]],
    errors: list[str],
    max_age_days: int | None,
    protocol_profile_supported: bool,
    root: Path,
) -> None:
    if revision_scope not in {None, revision_id}:
        return
    if route_scope is not None and route_scope not in VERIFIED_ROUTES:
        _error(errors, f"invalid strict route scope: {route_scope}")
    if feature_scope is not None:
        _validate_feature_scope(
            revision=revision,
            revision_id=revision_id,
            feature_scope=feature_scope,
            firmware_scope=firmware_scope,
            route_scope=route_scope,
            reported_firmwares=reported_firmwares,
            strict_candidates=strict_candidates,
            errors=errors,
            max_age_days=max_age_days,
            protocol_profile_supported=protocol_profile_supported,
            root=root,
        )
    else:
        _validate_revision_scope(
            revision=revision,
            revision_id=revision_id,
            route_scope=route_scope,
            reported_firmwares=reported_firmwares,
            strict_candidates=strict_candidates,
            errors=errors,
            max_age_days=max_age_days,
            protocol_profile_supported=protocol_profile_supported,
            root=root,
        )


def _validate_matrix_migration(
    payload: dict[str, Any],
    revision_scope: str | None,
    seen_revisions: set[str],
    errors: list[str],
) -> None:
    if revision_scope is not None and revision_scope not in seen_revisions:
        _error(errors, f"strict revision scope not found: {revision_scope}")
    migration = payload.get("migration")
    if migration is not None and (
        not isinstance(migration, dict)
        or migration.get("from_schema_version") not in {1, 2}
    ):
        _error(
            errors,
            "migration metadata, when present, must identify a v1 or v2 source matrix",
        )


def _validate_legacy_v2_history(
    revision_id: str, legacy_v2_runs: list[Any], errors: list[str]
) -> None:
    """Reject private identifiers in preserved, unqualified v2 history."""
    for legacy_run in legacy_v2_runs:
        for value in _strings(legacy_run):
            if MAC_ADDRESS.search(value):
                _error(
                    errors,
                    f"revision {revision_id} legacy v2 history contains a Bluetooth MAC address",
                )


def _validate_legacy_v1_history(
    revision_id: str, legacy: Any, errors: list[str]
) -> None:
    """Validate preserved, explicitly unqualified v1 history for one revision."""
    if not isinstance(legacy, list):
        _error(errors, f"revision {revision_id} legacy_results must be a list")
        return
    for legacy_index, item in enumerate(legacy, 1):
        context = f"revision {revision_id} legacy_results[{legacy_index}]"
        if (
            not isinstance(item, dict)
            or item.get("scope") != "unscoped_legacy"
            or type(item.get("source_schema_version")) is not int
            or item.get("source_schema_version") != 1
            or not isinstance(item.get("source"), dict)
        ):
            _error(errors, f"{context} must preserve a v1 source as unscoped_legacy")
            continue
        source = item["source"]
        if source.get("id") != revision_id:
            _error(errors, f"{context} source revision id does not match")
        normalized = item.get("normalized_outcomes")
        if not isinstance(normalized, dict) or set(normalized) != {
            "routes",
            "scenarios",
            "write_capabilities",
        }:
            _error(
                errors,
                f"{context} normalized_outcomes must preserve v1 result groups",
            )
        else:
            for result_group in normalized.values():
                if not isinstance(result_group, dict):
                    _error(
                        errors,
                        f"{context} normalized result groups must be objects",
                    )
                    continue
                for status in result_group.values():
                    if not isinstance(status, str) or status not in STATUSES:
                        _error(
                            errors, f"{context} has an invalid normalized legacy status"
                        )
        for value in _strings(source):
            if MAC_ADDRESS.search(value):
                _error(errors, f"{context} contains a Bluetooth MAC address")


def _validate_feature_scope(
    *,
    revision: dict[str, Any],
    revision_id: str,
    feature_scope: str,
    firmware_scope: str | None,
    route_scope: str | None,
    reported_firmwares: set[str],
    strict_candidates: dict[tuple[str, str], list[tuple[datetime, Any]]],
    errors: list[str],
    max_age_days: int | None,
    protocol_profile_supported: bool,
    root: Path,
) -> None:
    """Require the newest reviewed feature result for each selected exact scope."""
    if feature_scope not in REQUIRED_WRITE_CAPABILITIES:
        _error(errors, f"invalid feature scope: {feature_scope}")
    if firmware_scope not in reported_firmwares:
        _error(
            errors, f"revision {revision_id} has no run for firmware {firmware_scope}"
        )
        scoped_firmwares: list[str] = []
    else:
        scoped_firmwares = [firmware_scope]
    for firmware in scoped_firmwares:
        scoped_routes = (
            {route_scope}
            if route_scope
            else {
                route
                for candidate_firmware, route in strict_candidates
                if candidate_firmware == firmware
            }
        )
        if not scoped_routes:
            _error(
                errors,
                f"revision {revision_id} firmware {firmware} has no eligible route for {feature_scope}",
            )
        for route in sorted(scoped_routes):
            candidates = [
                (captured_at, run)
                for captured_at, run in strict_candidates.get((firmware, route), [])
                if isinstance(run.get("write_capabilities"), dict)
                and isinstance(run["write_capabilities"].get(feature_scope), dict)
                and run["write_capabilities"][feature_scope].get("status")
                in {"pass", "fail", "not_applicable"}
            ]
            if not candidates:
                _error(
                    errors,
                    f"revision {revision_id} firmware {firmware} route {route} has no reviewed {feature_scope} outcome",
                )
                continue
            newest_at = max(captured_at for captured_at, _ in candidates)
            newest = [
                run for captured_at, run in candidates if captured_at == newest_at
            ]
            if len(newest) != 1:
                _error(
                    errors,
                    f"revision {revision_id} firmware {firmware} route {route} has ambiguous latest {feature_scope} outcomes",
                )
                continue
            _validate_run(
                newest[0],
                f"revision {revision_id} firmware {firmware} route {route} feature {feature_scope}",
                errors,
                require_pass=True,
                max_age_days=max_age_days,
                revision_id=revision_id,
                revision_model=revision.get("model", ""),
                hardware_revision=revision.get("hardware_version", ""),
                protocol_profile_supported=protocol_profile_supported,
                feature_scope=feature_scope,
                repo_root=root,
            )


def _validate_revision_scope(
    *,
    revision: dict[str, Any],
    revision_id: str,
    route_scope: str | None,
    reported_firmwares: set[str],
    strict_candidates: dict[tuple[str, str], list[tuple[datetime, Any]]],
    errors: list[str],
    max_age_days: int | None,
    protocol_profile_supported: bool,
    root: Path,
) -> None:
    """Enforce newest reviewed run outcomes for each firmware and observed route."""
    if not strict_candidates:
        _error(
            errors,
            f"revision {revision_id} has no eligible scoped runs for require-pass mode",
        )
    for firmware in sorted(reported_firmwares):
        scoped_routes = (
            {route_scope}
            if route_scope
            else {
                route
                for candidate_firmware, route in strict_candidates
                if candidate_firmware == firmware
            }
        )
        if not scoped_routes:
            _error(
                errors,
                f"revision {revision_id} firmware {firmware} has no eligible observed route",
            )
        for route in sorted(scoped_routes):
            candidates = [
                (captured_at, run)
                for captured_at, run in strict_candidates.get((firmware, route), [])
                if run.get("qualification_status") in {"pass", "fail"}
            ]
            if not candidates:
                _error(
                    errors,
                    f"revision {revision_id} firmware {firmware} missing strict route: {route}",
                )
                continue
            newest_at = max(captured_at for captured_at, _ in candidates)
            newest = [
                run for captured_at, run in candidates if captured_at == newest_at
            ]
            if len(newest) != 1:
                _error(
                    errors,
                    f"revision {revision_id} firmware {firmware} route {route} has ambiguous latest runs at {newest_at.isoformat()}",
                )
                continue
            run = newest[0]
            run_id = run.get("run_id", "unknown")
            _validate_run(
                run,
                f"revision {revision_id} current run {run_id}",
                errors,
                require_pass=True,
                max_age_days=max_age_days,
                revision_id=revision_id,
                revision_model=revision.get("model", ""),
                hardware_revision=revision.get("hardware_version", ""),
                protocol_profile_supported=protocol_profile_supported,
                repo_root=root,
            )


def validate_matrix(
    payload: dict[str, Any],
    *,
    matrix_path: Path,
    require_pass: bool,
    max_age_days: int | None,
    route_scope: str | None = None,
    revision_scope: str | None = None,
    firmware_scope: str | None = None,
    feature_scope: str | None = None,
    check_archive_provenance: bool = True,
    allow_legacy_bronze_review: bool = False,
    allow_legacy_tier_review: bool = False,
    repo_root: Path | None = None,
) -> tuple[list[str], list[str]]:
    root = resolve_root(repo_root)
    errors: list[str] = []
    summaries: list[str] = []
    if payload.get("schema_version") != MATRIX_SCHEMA_VERSION:
        _error(errors, f"schema_version must be {MATRIX_SCHEMA_VERSION}")
    _check_date(payload.get("generated_at"), "generated_at", errors)
    if MAC_ADDRESS.search(matrix_path.read_text(encoding="utf-8")):
        _error(errors, "matrix contains a Bluetooth MAC address")
    revisions = payload.get("revisions")
    if not isinstance(revisions, list) or not revisions:
        _error(errors, "revisions must be a non-empty list")
        return errors, summaries
    seen_revisions: set[str] = set()
    seen_runs: set[str] = set()
    for index, revision in enumerate(revisions, 1):
        if not isinstance(revision, dict):
            _error(errors, f"revisions[{index}] must be an object")
            continue
        revision_id = revision.get("id")
        if not isinstance(revision_id, str) or not revision_id:
            _error(errors, f"revisions[{index}] id must be a non-empty string")
            continue
        if revision_id in seen_revisions:
            _error(errors, f"duplicate revision id: {revision_id}")
        seen_revisions.add(revision_id)
        protocol_profile_supported = _supports_documented_protocol(revision)
        for field in ("model", "hardware_version", "raw_hardware_version"):
            if not isinstance(revision.get(field), str) or not revision[field].strip():
                _error(
                    errors, f"revision {revision_id} {field} must be a non-empty string"
                )
        if revision.get("privacy_review") != "pass":
            _error(errors, f"revision {revision_id} privacy_review must be pass")
        _check_feature_contract(
            revision, f"revision {revision_id}", errors, repo_root=root
        )
        runs = revision.get("runs")
        if not isinstance(runs, list):
            _error(errors, f"revision {revision_id} runs must be a list")
            continue
        legacy_v2_runs = revision.get("legacy_v2_runs", [])
        if not isinstance(legacy_v2_runs, list):
            _error(errors, f"revision {revision_id} legacy_v2_runs must be a list")
            legacy_v2_runs = []
        _validate_legacy_v2_history(revision_id, legacy_v2_runs, errors)
        strict_candidates, reported_firmwares = _validate_revision_runs(
            runs,
            revision,
            revision_id,
            protocol_profile_supported,
            max_age_days,
            check_archive_provenance,
            allow_legacy_bronze_review,
            allow_legacy_tier_review,
            root,
            errors,
            seen_runs,
        )
        legacy = revision.get("legacy_results")
        _validate_legacy_v1_history(revision_id, legacy, errors)
        if not isinstance(legacy, list):
            continue
        if require_pass:
            _validate_strict_revision_scope(
                revision,
                revision_id,
                revision_scope,
                route_scope,
                firmware_scope,
                feature_scope,
                reported_firmwares,
                strict_candidates,
                errors,
                max_age_days,
                protocol_profile_supported,
                root,
            )
        summaries.append(
            f"{revision_id}: {len(runs)} scoped run(s), "
            f"{len(legacy)} v1 and {len(legacy_v2_runs)} v2 unqualified history record(s)"
        )
    _validate_matrix_migration(payload, revision_scope, seen_revisions, errors)
    return errors, summaries
