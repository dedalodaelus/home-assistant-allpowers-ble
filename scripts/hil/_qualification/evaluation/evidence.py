from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from scripts.hil._qualification.context import resolve_root
from scripts.hil._qualification.provenance import _archive_backed_run, _evidence_digests
from scripts.hil._qualification.schema import VERIFIED_ROUTES
from scripts.hil._qualification.evaluation.artifacts import (
    _read_artifact,
)

BASIC_OUTPUTS = ("ac_output", "dc_output", "light_output")

ALL_FEATURES = (
    "ac_output",
    "dc_output",
    "light_output",
    "eco_mode",
    "work_mode",
    "eco_timeout",
    "car_charger",
)

GOLD_SCENARIOS = ("reconnect_failover",)

OFFLINE_REGRESSION_GATE = "run --suite transaction-safety --simulate"


def _stamp(run: dict[str, Any]) -> float:
    value = run.get("captured_at")
    if not isinstance(value, str):
        return float("-inf")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return float("-inf")
        return parsed.astimezone(UTC).timestamp()
    except AttributeError, ValueError:
        return float("-inf")


def _scope_run(run: Any, repo_root: Path | None = None) -> bool:
    if not isinstance(run, dict):
        return False
    authorization = run.get("authorization_context")
    expected_source = (
        {
            "production": "reviewed_production_session",
            "experimental_hil": "experimental_hil_grant",
            "read_only": "verified_read_only_session",
        }.get(authorization)
        if isinstance(authorization, str)
        else None
    )
    fingerprint = run.get("build_fingerprint")
    if not isinstance(fingerprint, str):
        return False
    try:
        captured = datetime.fromisoformat(
            run.get("captured_at", "").replace("Z", "+00:00")
        )
    except AttributeError, ValueError:
        return False
    return (
        run.get("route") in VERIFIED_ROUTES
        and isinstance(run.get("firmware_version"), str)
        and bool(run["firmware_version"].strip())
        and authorization in {"production", "experimental_hil", "read_only"}
        and run.get("authorization_context_source") == expected_source
        and run.get("capture_completeness") == "complete"
        and isinstance(run.get("evidence"), list)
        and bool(run["evidence"])
        and _evidence_digests(run["evidence"], repo_root=repo_root) is not None
        and run.get("build_verification") == "verified"
        and isinstance(run.get("run_id"), str)
        and bool(run["run_id"].strip())
        and isinstance(run.get("session_id"), str)
        and run["session_id"] not in {"", "unknown"}
        and len(fingerprint) == 64
        and all(char in "0123456789abcdef" for char in fingerprint)
        and run.get("installed_fingerprint") == fingerprint
        and run.get("checkout_fingerprint") == fingerprint
        and captured.tzinfo is not None
        and captured.astimezone(UTC) <= datetime.now(UTC)
        and run.get("qualification_status") != "not_applicable"
        and not (
            authorization == "experimental_hil"
            and run.get("qualification_status") == "pass"
        )
    )


def _result(run: dict[str, Any], section: str, key: str) -> dict[str, Any]:
    values = run.get(section)
    item = values.get(key) if isinstance(values, dict) else None
    return item if isinstance(item, dict) else {}


def _latest_outcome(
    runs: list[dict[str, Any]],
    section: str,
    key: str,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    run = _latest_run(runs, section, key, repo_root=repo_root)
    return _result(run, section, key) if run else {}


def _latest_run(
    runs: list[dict[str, Any]],
    section: str,
    key: str,
    repo_root: Path | None = None,
) -> dict[str, Any] | None:
    candidates = []
    for run in runs:
        item = _result(run, section, key)
        if item.get("status") == "pass" and _pass(item, repo_root=repo_root):
            candidates.append((run, item))
        elif item.get("status") == "fail" and _reviewed_fail(item, repo_root=repo_root):
            candidates.append((run, item))
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda pair: (
            _stamp(pair[0]),
            _result(pair[0], section, key).get("status") == "fail",
        ),
    )[0]


def _assurance_label(items: list[dict[str, Any]]) -> str:
    labels = set()
    for item in items:
        review = item.get("physical_review")
        assurance = (
            review.get("assurance")
            if isinstance(review, dict)
            else item.get("assurance")
        )
        if assurance not in {"operator_attested", "independently_reviewed"}:
            return "unknown"
        labels.add(assurance)
    if len(labels) == 1:
        return next(iter(labels))
    return "mixed" if labels else "unknown"


def _presence_item(runs: list[dict[str, Any]], feature: str) -> dict[str, Any]:
    entries = []
    for run in runs:
        presence = run.get("feature_presence")
        item = presence.get(feature) if isinstance(presence, dict) else None
        if isinstance(item, dict) and item.get("status") in {
            "present",
            "absent",
            "unknown",
        }:
            entries.append((_stamp(run), item["status"], item))
    if not entries:
        return {}
    _, _, item = max(
        entries,
        key=lambda entry: (
            entry[0],
            {"present": 0, "absent": 1, "unknown": 2}[entry[1]],
        ),
    )
    return item


def _presence(
    runs: list[dict[str, Any]], feature: str, repo_root: Path | None = None
) -> str:
    entries = []
    for run in runs:
        presence = run.get("feature_presence")
        item = presence.get(feature) if isinstance(presence, dict) else None
        if isinstance(item, dict) and item.get("status") in {
            "present",
            "absent",
            "unknown",
        }:
            entries.append((_stamp(run), item["status"], item, run))
    if not entries:
        return "unknown"
    _, status, item, run = max(
        entries,
        key=lambda entry: (
            entry[0],
            {"present": 0, "absent": 1, "unknown": 2}[entry[1]],
        ),
    )
    if status == "present" and _archive_backed_run(run):
        if (
            item.get("assurance") not in {"operator_attested", "independently_reviewed"}
            or not isinstance(item.get("reviewed_by"), str)
            or not item["reviewed_by"].strip()
        ):
            return "unknown"
    if status == "absent":
        try:
            reviewed = datetime.fromisoformat(
                item.get("reviewed_at", "").replace("Z", "+00:00")
            )
        except AttributeError, ValueError:
            return "unknown"
        evidence = item.get("evidence")
        digests = item.get("evidence_sha256")
        actual_digests = _evidence_digests(evidence, repo_root=repo_root)
        if (
            not item.get("reviewed_by")
            or item.get("assurance")
            not in {"operator_attested", "independently_reviewed"}
            or reviewed.tzinfo is None
            or not isinstance(evidence, list)
            or not evidence
            or not isinstance(digests, dict)
            or actual_digests is None
            or digests != actual_digests
        ):
            return "unknown"
    return status


def _proof(run: dict[str, Any], name: str) -> dict[str, Any]:
    proof = run.get("bronze_evidence")
    item = proof.get(name) if isinstance(proof, dict) else None
    return item if isinstance(item, dict) else {}


def _contract_excluded(
    revision: dict[str, Any], feature: str, repo_root: Path | None = None
) -> bool:
    item = revision.get("feature_contract")
    item = item.get(feature) if isinstance(item, dict) else None
    if not isinstance(item, dict) or (
        item.get("status") != "excluded"
        or item.get("safely_disabled") is not True
        or not isinstance(item.get("rationale"), str)
        or not item["rationale"].strip()
    ):
        return False
    if len(item.get("evidence", [])) != 1 or not _review_record(
        item, "confirmed_pass", repo_root=repo_root
    ):
        return False
    artifact = _read_artifact(item["evidence"][0], repo_root=repo_root)
    valid = bool(
        artifact
        and artifact.get("artifact_type") == "feature_contract"
        and artifact.get("revision_id") == revision.get("id")
        and artifact.get("model") == revision.get("model")
        and artifact.get("hardware_revision") == revision.get("hardware_version")
        and artifact.get("feature") == feature
        and artifact.get("safely_disabled") is True
        and artifact.get("rationale") == item["rationale"]
    )
    if not valid or artifact is None:
        return False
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
        or artifact.get("runtime_option_enabled") is not False
        or artifact.get("normal_control_available") is not False
        or not isinstance(artifact.get("source_session_sha256"), str)
        or not isinstance(artifact.get("source_execution_sha256"), str)
    ):
        return False
    try:
        root = resolve_root(repo_root)
        content = (root / session_path).read_bytes()
        session = json.loads(content)
        execution_content = (root / execution_path).read_bytes()
        execution = json.loads(execution_content)
    except OSError, UnicodeError, ValueError:
        return False
    data = session.get("data", {}) if isinstance(session, dict) else {}
    runtime = data.get("runtime_capabilities", {}) if isinstance(data, dict) else {}
    from scripts.hil.guided import capability_identity_matches_session

    flags = runtime.get("capabilities", {}) if isinstance(runtime, dict) else {}
    runtime_features = runtime.get("features", {}) if isinstance(runtime, dict) else {}
    facts = (
        runtime_features.get("car_charger", {})
        if isinstance(runtime_features, dict)
        else {}
    )
    controls = data.get("controls", {}) if isinstance(data, dict) else {}
    car_control = controls.get("car_charger", {}) if isinstance(controls, dict) else {}
    plan = data.get("test_plan", {}) if isinstance(data, dict) else {}
    plan_steps = plan.get("steps", []) if isinstance(plan, dict) else []
    planned = next(
        (
            step
            for step in plan_steps
            if isinstance(step, dict) and step.get("id") == "car_charger_reversal"
        ),
        None,
    )
    execution_steps = execution.get("steps", []) if isinstance(execution, dict) else []
    executed = next(
        (
            step
            for step in execution_steps
            if isinstance(step, dict) and step.get("step_id") == "car_charger_reversal"
        ),
        None,
    )
    return bool(
        hashlib.sha256(content).hexdigest() == artifact["source_session_sha256"]
        and artifact.get("runtime_option_enabled") is False
        and artifact.get("normal_control_available") is False
        and flags.get("car_charger_enabled") is False
        and runtime.get("schema_version") == 2
        and runtime.get("available", True) is True
        and runtime.get("verified") is True
        and runtime.get("identity_conflicted") is False
        and runtime.get("connected") is True
        and runtime.get("settings_fresh") is True
        and runtime.get("pending_transaction") is False
        and type(runtime.get("session_generation")) is int
        and runtime["session_generation"] >= 1
        and capability_identity_matches_session(runtime, data)
        and isinstance(facts, dict)
        and facts.get("runtime_ready") is True
        and car_control.get("available") is False
        and car_control.get("availability_verified") is True
        and hashlib.sha256(execution_content).hexdigest()
        == artifact["source_execution_sha256"]
        and isinstance(planned, dict)
        and planned.get("action") == "exclude"
        and planned.get("eligibility") == "review_required"
        and planned.get("physical_presence") == "unknown"
        and planned.get("safe_disable_proof")
        == {
            "runtime_option_enabled": False,
            "normal_control_available": False,
        }
        and isinstance(executed, dict)
        and executed.get("outcome") == "pending_review"
        and executed.get("reason")
        == "optional control is safely disabled; pending explicit reviewed exclusion"
        and executed.get("safe_disable_proof")
        == {
            "runtime_option_enabled": False,
            "normal_control_available": False,
        }
    )


def _review_record(
    item: dict[str, Any], outcome: str, repo_root: Path | None = None
) -> bool:
    review = item.get("physical_review")
    if not isinstance(review, dict) or review.get("outcome") != outcome:
        return False
    try:
        reviewed_at = datetime.fromisoformat(
            review.get("reviewed_at", "").replace("Z", "+00:00")
        )
    except AttributeError, ValueError:
        return False
    evidence = item.get("evidence")
    actual_digests = _evidence_digests(evidence, repo_root=repo_root)
    return bool(
        isinstance(review.get("reviewed_by"), str)
        and review["reviewed_by"].strip()
        and review.get("assurance") in {"operator_attested", "independently_reviewed"}
        and (
            "reviewer_independent_from_operator" not in review
            or review.get("reviewer_independent_from_operator")
            is (review.get("assurance") == "independently_reviewed")
        )
        and reviewed_at.tzinfo is not None
        and actual_digests is not None
        and review.get("evidence_sha256") == actual_digests
    )


def _pass(item: dict[str, Any], repo_root: Path | None = None) -> bool:
    return item.get("status") == "pass" and _review_record(
        item, "confirmed_pass", repo_root=repo_root
    )


def _reviewed_fail(item: dict[str, Any], repo_root: Path | None = None) -> bool:
    return item.get("status") == "fail" and _review_record(
        item, "confirmed_fail", repo_root=repo_root
    )
