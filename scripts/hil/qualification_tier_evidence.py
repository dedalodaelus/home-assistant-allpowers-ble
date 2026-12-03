from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from scripts.hil import qualification_context
from scripts.hil.qualification_provenance import _archive_backed_run, _evidence_digests
from scripts.hil.qualification_schema import VERIFIED_ROUTES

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


def _scope_run(run: Any) -> bool:
    if not isinstance(run, dict):
        return False
    authorization = run.get("authorization_context")
    expected_source = {
        "production": "reviewed_production_session",
        "experimental_hil": "experimental_hil_grant",
        "read_only": "verified_read_only_session",
    }.get(authorization)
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
        and _evidence_digests(run["evidence"]) is not None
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
    runs: list[dict[str, Any]], section: str, key: str
) -> dict[str, Any]:
    run = _latest_run(runs, section, key)
    return _result(run, section, key) if run else {}


def _latest_run(
    runs: list[dict[str, Any]], section: str, key: str
) -> dict[str, Any] | None:
    candidates = []
    for run in runs:
        item = _result(run, section, key)
        if item.get("status") == "pass" and _pass(item):
            candidates.append((run, item))
        elif item.get("status") == "fail" and _reviewed_fail(item):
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


def _presence(runs: list[dict[str, Any]], feature: str) -> str:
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
        actual_digests = _evidence_digests(evidence)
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


def _read_artifact(path: Any) -> dict[str, Any] | None:
    if not isinstance(path, str) or not path:
        return None
    try:
        resolved = (qualification_context.ROOT / path).resolve()
        resolved.relative_to(qualification_context.ROOT)
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except OSError, UnicodeError, ValueError, TypeError:
        return None
    return payload if isinstance(payload, dict) else None


def _scope_matches(
    artifact: dict[str, Any], run: dict[str, Any], revision: dict[str, Any]
) -> bool:
    expected = {
        "revision_id": revision.get("id"),
        "model": revision.get("model"),
        "hardware_revision": revision.get("hardware_version"),
        "firmware_version": run.get("firmware_version"),
        "route": run.get("route"),
        "run_id": run.get("run_id"),
        "session_id": run.get("session_id"),
        "build_fingerprint": run.get("build_fingerprint"),
        "captured_at": run.get("captured_at"),
    }
    return all(artifact.get(key) == value for key, value in expected.items())


def _scope_artifact(
    path: Any,
    run: dict[str, Any],
    revision: dict[str, Any],
    *,
    artifact_type: str,
) -> dict[str, Any] | None:
    artifact = _read_artifact(path)
    if (
        artifact is None
        or artifact.get("artifact_type") != artifact_type
        or not _scope_matches(artifact, run, revision)
    ):
        return None
    return artifact


def _contract_excluded(revision: dict[str, Any], feature: str) -> bool:
    item = revision.get("feature_contract")
    item = item.get(feature) if isinstance(item, dict) else None
    if not isinstance(item, dict) or (
        item.get("status") != "excluded"
        or item.get("safely_disabled") is not True
        or not isinstance(item.get("rationale"), str)
        or not item["rationale"].strip()
    ):
        return False
    if len(item.get("evidence", [])) != 1 or not _review_record(item, "confirmed_pass"):
        return False
    artifact = _read_artifact(item["evidence"][0])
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
        content = (qualification_context.ROOT / session_path).read_bytes()
        session = json.loads(content)
        execution_content = (qualification_context.ROOT / execution_path).read_bytes()
        execution = json.loads(execution_content)
    except OSError, UnicodeError, ValueError:
        return False
    data = session.get("data", {}) if isinstance(session, dict) else {}
    runtime = data.get("runtime_capabilities", {}) if isinstance(data, dict) else {}
    from .guided import capability_identity_matches_session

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


def normalize_soak_evidence(
    scope: dict[str, Any],
    checkpoint: dict[str, Any],
    sample_rows: list[dict[str, Any]],
    trace_windows: list[dict[str, Any]],
    saved_traces: list[dict[str, Any]],
    *,
    allowed_gap_seconds: int = 600,
) -> list[dict[str, Any]]:
    """Normalize a completed runner checkpoint and its private soak files."""
    steps = checkpoint.get("steps")
    if (
        checkpoint.get("schema_version") != 2
        or checkpoint.get("scenario_id") != "soak_24h_observation"
        or not isinstance(steps, list)
        or len(steps) != 1
    ):
        raise ValueError("soak checkpoint must contain one uninterrupted segment")
    step = steps[0]
    if (
        not isinstance(step, dict)
        or step.get("step_id") != "soak_segment"
        or step.get("outcome") != "pass"
        or step.get("restart_discontinuity") is True
        or step.get("data_limit_hit") is True
        or step.get("dropped_traces") != 0
        or step.get("clock_discontinuities") != 0
    ):
        raise ValueError("soak checkpoint does not prove a clean passing segment")
    started = datetime.fromisoformat(step["segment_started_utc"].replace("Z", "+00:00"))
    ended = datetime.fromisoformat(step["ended_utc"].replace("Z", "+00:00"))
    if started.tzinfo is None or ended.tzinfo is None:
        raise ValueError("soak checkpoint timestamps must include a timezone")
    duration = (ended.astimezone(UTC) - started.astimezone(UTC)).total_seconds()
    samples = [row for row in sample_rows if row.get("event") == "sample"]
    windows = [row for row in trace_windows if row.get("event") == "trace_window"]
    elapsed = [row.get("elapsed_seconds") for row in samples]
    if (
        duration < 86400
        or step.get("measured_seconds", 0) < 86400
        or step.get("sample_count") != len(samples)
        or step.get("trace_count") != len(windows)
        or len(samples) < 289
        or len(windows) < 24
        or any(
            row.get("event")
            in {
                "process_restart_gap",
                "session_generation_change",
                "clock_discontinuity",
                "trace_window_dropped",
            }
            for row in [*sample_rows, *trace_windows]
        )
        or any(type(value) not in (int, float) for value in elapsed)
        or any(
            later - earlier > allowed_gap_seconds
            for earlier, later in zip(elapsed, elapsed[1:], strict=False)
        )
        or len(saved_traces) != len(windows)
        or any(
            row.get("saved") is not True
            or row.get("complete") is not True
            or row.get("capture_id_present") is not True
            or row.get("observed_route") != scope["route"]
            for row in windows
        )
        or any(
            trace.get("complete") is not True
            or trace.get("observed_route") != scope["route"]
            or not isinstance(trace.get("capture_id"), str)
            or not trace["capture_id"]
            for trace in saved_traces
        )
    ):
        raise ValueError("runner files do not substantiate the passing soak checkpoint")
    scoped_samples = []
    for row in samples:
        if (
            row.get("status_fresh") is not True
            or not isinstance(row.get("telemetry"), dict)
            or not any(
                isinstance(value, dict) and value.get("verified") is True
                for value in row["telemetry"].values()
            )
        ):
            raise ValueError("soak contains a stale or unverified telemetry sample")
        scoped_samples.append({**scope, **row})
    scoped_windows = [{**scope, **window} for window in windows]
    summary = {
        **scope,
        "event": "segment_summary",
        "segment_started_utc": started.isoformat(),
        "segment_ended_utc": ended.isoformat(),
        "measured_seconds": duration,
        "sample_count": len(scoped_samples),
        "minimum_samples": 289,
        "trace_count": len(scoped_windows),
        "minimum_traces": 24,
        "maximum_gap_seconds": step.get("maximum_gap_seconds"),
        "allowed_gap_seconds": allowed_gap_seconds,
        "dropped_traces": 0,
        "clock_discontinuities": 0,
        "outcome": "pass",
        "resumed": False,
        "interrupted": False,
        "uninterrupted": True,
    }
    return [summary, *scoped_samples, *scoped_windows]


def _review_record(item: dict[str, Any], outcome: str) -> bool:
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
    actual_digests = _evidence_digests(evidence)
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


def _pass(item: dict[str, Any]) -> bool:
    return item.get("status") == "pass" and _review_record(item, "confirmed_pass")


def _reviewed_fail(item: dict[str, Any]) -> bool:
    return item.get("status") == "fail" and _review_record(item, "confirmed_fail")
