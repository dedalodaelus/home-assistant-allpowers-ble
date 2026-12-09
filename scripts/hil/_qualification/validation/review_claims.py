from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from pathlib import Path
from scripts.hil._qualification.proofs.bronze import (
    _capture_bound_fresh_telemetry,
    _has_bound_bronze_probe,
)
from scripts.hil._qualification.validation.review_core import _check_physical_review
from scripts.hil._qualification.schema import (
    REQUIRED_WRITE_CAPABILITIES,
    STATUSES,
    VERIFIED_ROUTES,
    _error,
)
from scripts.hil._qualification.provenance import _check_evidence
from scripts.hil._qualification.context import resolve_root


def _check_bronze_evidence(
    run: dict[str, Any],
    context: str,
    revision_id: str,
    revision_model: str,
    hardware_revision: str,
    errors: list[str],
    *,
    allow_legacy_unknown_assurance: bool = False,
    repo_root: Path | None = None,
) -> None:
    root = resolve_root(repo_root)
    records = run.get("bronze_evidence")
    if records is None:
        return
    required = {"identity", "protocol_probe", "fresh_telemetry"}
    if not isinstance(records, dict) or set(records) != required:
        _error(
            errors,
            f"{context} bronze_evidence must define identity, protocol_probe, and fresh_telemetry",
        )
        return
    scope = {
        "revision_id": revision_id,
        "model": revision_model,
        "hardware_revision": hardware_revision,
        "firmware_version": run.get("firmware_version"),
        "route": run.get("route"),
        "run_id": run.get("run_id"),
        "session_id": run.get("session_id"),
        "build_fingerprint": run.get("build_fingerprint"),
        "captured_at": run.get("captured_at"),
    }
    for claim, item in records.items():
        claim_context = f"{context} bronze_evidence {claim}"
        if not isinstance(item, dict):
            _error(errors, f"{claim_context} must be an object")
            continue
        status = item.get("status")
        if status != "pass":
            if status not in STATUSES:
                _error(
                    errors, f"{claim_context} status must be one of {sorted(STATUSES)}"
                )
            continue
        _check_evidence(
            item.get("evidence"), claim_context, errors, required=True, repo_root=root
        )
        _check_physical_review(
            item,
            status,
            claim_context,
            errors,
            allow_legacy_unknown_assurance=allow_legacy_unknown_assurance,
            repo_root=root,
        )
        paths = item.get("evidence")
        artifact_path = item.get("claim_artifact")
        if (
            not isinstance(paths, list)
            or not isinstance(artifact_path, str)
            or artifact_path not in paths
        ):
            _error(
                errors,
                f"{claim_context} must cite its scoped claim_artifact in evidence",
            )
            continue
        try:
            artifact = json.loads((root / artifact_path).read_text(encoding="utf-8"))
        except OSError, UnicodeError, ValueError, TypeError:
            _error(errors, f"{claim_context} claim_artifact must be valid JSON")
            continue
        if (
            not isinstance(artifact, dict)
            or artifact.get("artifact_type") != "bronze_evidence"
            or artifact.get("claim") != claim
            or any(artifact.get(key) != value for key, value in scope.items())
        ):
            _error(
                errors,
                f"{claim_context} claim_artifact must bind claim and exact run scope",
            )
            continue
        if claim == "identity" and artifact.get("identity_confirmed") is not True:
            _error(errors, f"{claim_context} must confirm model and revision identity")
        elif claim == "fresh_telemetry":
            age = artifact.get("sample_age_seconds")
            basis = artifact.get("freshness_basis", "recent_rest_sample")
            valid = (
                artifact.get("fresh") is True
                and artifact.get("plausible") is True
                and type(age) is int
                and age >= 0
                and (
                    basis == "recent_rest_sample"
                    and age <= 60
                    or basis == "capture_bound_status"
                    and age > 60
                    and _capture_bound_fresh_telemetry(item, root)
                )
            )
            if not valid:
                _error(
                    errors, f"{claim_context} must establish fresh plausible telemetry"
                )
        elif claim == "protocol_probe":
            capture_path = item.get("capture_evidence")
            if capture_path not in paths or not _has_bound_bronze_probe(
                [capture_path],
                route=run.get("route"),
                revision_id=revision_id,
                firmware_version=run.get("firmware_version"),
                run_id=run.get("run_id"),
                captured_at=run.get("captured_at"),
                session_id=run.get("session_id"),
                build_fingerprint=run.get("build_fingerprint"),
                repo_root=root,
            ):
                _error(
                    errors,
                    f"{claim_context} requires a bound active protocol probe capture",
                )


def _check_feature_contract(
    revision: dict[str, Any],
    context: str,
    errors: list[str],
    *,
    repo_root: Path | None = None,
) -> None:
    root = resolve_root(repo_root)
    from scripts.hil.guided import capability_identity_matches_session

    contracts = revision.get("feature_contract")
    if contracts is None:
        return
    advanced = set(REQUIRED_WRITE_CAPABILITIES) - {
        "ac_output",
        "dc_output",
        "light_output",
    }
    if not isinstance(contracts, dict) or not set(contracts).issubset(advanced):
        _error(
            errors,
            f"{context} feature_contract may only exclude optional advanced features",
        )
        return
    for feature, item in contracts.items():
        item_context = f"{context} feature_contract {feature}"
        if not isinstance(item, dict) or (
            item.get("status") != "excluded"
            or item.get("safely_disabled") is not True
            or not isinstance(item.get("rationale"), str)
            or not item["rationale"].strip()
        ):
            _error(
                errors,
                f"{item_context} requires reviewed unavailable and safely-disabled declaration",
            )
            continue
        _check_evidence(
            item.get("evidence"), item_context, errors, required=True, repo_root=root
        )
        review_subject = {
            "status": "pass",
            "evidence": item.get("evidence"),
            "physical_review": item.get("physical_review"),
        }
        _check_physical_review(
            review_subject, "pass", item_context, errors, repo_root=root
        )
        paths = item.get("evidence")
        if not isinstance(paths, list) or len(paths) != 1:
            _error(errors, f"{item_context} must cite one contract artifact")
            continue
        try:
            artifact = json.loads((root / paths[0]).read_text(encoding="utf-8"))
        except OSError, UnicodeError, ValueError, TypeError:
            _error(errors, f"{item_context} artifact must be valid JSON")
            continue
        if not isinstance(artifact, dict) or any(
            artifact.get(key) != value
            for key, value in {
                "artifact_type": "feature_contract",
                "revision_id": revision.get("id"),
                "model": revision.get("model"),
                "hardware_revision": revision.get("hardware_version"),
                "feature": feature,
                "safely_disabled": True,
                "rationale": item["rationale"],
            }.items()
        ):
            _error(
                errors,
                f"{item_context} artifact does not verify the declared exclusion",
            )
            continue
        source_run = next(
            (
                run
                for run in revision.get("runs", [])
                if isinstance(run, dict)
                and run.get("run_id") == artifact.get("source_run_id")
                and (
                    run.get("archive_sha256") == artifact.get("source_archive_sha256")
                    or (
                        not str(run.get("run_id", "")).startswith("archive-")
                        and artifact.get("source_archive_sha256") is None
                    )
                )
            ),
            None,
        )
        session_path = artifact.get("source_session")
        execution_path = artifact.get("source_execution")
        if (
            source_run is None
            or not isinstance(session_path, str)
            or session_path not in source_run.get("evidence", [])
            or not isinstance(execution_path, str)
            or execution_path not in source_run.get("evidence", [])
            or not isinstance(artifact.get("source_session_sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", artifact["source_session_sha256"])
            or not isinstance(artifact.get("source_execution_sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", artifact["source_execution_sha256"])
        ):
            _error(errors, f"{item_context} must bind the source acquisition archive")
            continue
        try:
            session_bytes = (root / session_path).read_bytes()
            session = json.loads(session_bytes)
            execution_bytes = (root / execution_path).read_bytes()
            execution = json.loads(execution_bytes)
        except OSError, UnicodeError, ValueError:
            _error(errors, f"{item_context} source session is unavailable")
            continue
        data = session.get("data", {}) if isinstance(session, dict) else {}
        runtime = data.get("runtime_capabilities", {}) if isinstance(data, dict) else {}
        flags = runtime.get("capabilities", {}) if isinstance(runtime, dict) else {}
        runtime_features = (
            runtime.get("features", {}) if isinstance(runtime, dict) else {}
        )
        feature_facts = (
            runtime_features.get("car_charger", {})
            if isinstance(runtime_features, dict)
            else {}
        )
        controls = data.get("controls", {}) if isinstance(data, dict) else {}
        car_control = (
            controls.get("car_charger", {}) if isinstance(controls, dict) else {}
        )
        test_plan = data.get("test_plan", {}) if isinstance(data, dict) else {}
        plan_steps = test_plan.get("steps", []) if isinstance(test_plan, dict) else []
        plan_step = next(
            (
                step
                for step in plan_steps
                if isinstance(step, dict) and step.get("id") == "car_charger_reversal"
            ),
            None,
        )
        execution_steps = (
            execution.get("steps", []) if isinstance(execution, dict) else []
        )
        execution_step = next(
            (
                step
                for step in execution_steps
                if isinstance(step, dict)
                and step.get("step_id") == "car_charger_reversal"
            ),
            None,
        )
        if (
            artifact.get("runtime_option_enabled") is not False
            or artifact.get("normal_control_available") is not False
            or hashlib.sha256(session_bytes).hexdigest()
            != artifact["source_session_sha256"]
            or hashlib.sha256(execution_bytes).hexdigest()
            != artifact["source_execution_sha256"]
            or flags.get("car_charger_enabled") is not False
            or runtime.get("schema_version") != 2
            or runtime.get("available", True) is not True
            or runtime.get("verified") is not True
            or runtime.get("identity_conflicted") is not False
            or runtime.get("connected") is not True
            or runtime.get("settings_fresh") is not True
            or runtime.get("pending_transaction") is not False
            or type(runtime.get("session_generation")) is not int
            or runtime["session_generation"] < 1
            or not capability_identity_matches_session(runtime, data)
            or not isinstance(car_control, dict)
            or not isinstance(feature_facts, dict)
            or feature_facts.get("runtime_ready") is not True
            or car_control.get("available") is not False
            or car_control.get("availability_verified") is not True
            or not isinstance(plan_step, dict)
            or plan_step.get("action") != "exclude"
            or plan_step.get("eligibility") != "review_required"
            or plan_step.get("physical_presence") != "unknown"
            or not isinstance(execution_step, dict)
            or execution_step.get("outcome") != "pending_review"
            or execution_step.get("reason")
            != "optional control is safely disabled; pending explicit reviewed exclusion"
            or execution_step.get("safe_disable_proof")
            != {
                "runtime_option_enabled": False,
                "normal_control_available": False,
            }
            or plan_step.get("safe_disable_proof")
            != {
                "runtime_option_enabled": False,
                "normal_control_available": False,
            }
            or source_run.get("route") not in VERIFIED_ROUTES
        ):
            _error(
                errors,
                f"{item_context} lacks verified disabled-option and unavailable-control source evidence",
            )
