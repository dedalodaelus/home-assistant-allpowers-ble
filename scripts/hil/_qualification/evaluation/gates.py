from __future__ import annotations

from pathlib import Path
from typing import Any
from scripts.hil._qualification.proofs.bronze import (
    _capture_bound_fresh_telemetry,
    _has_bound_bronze_probe,
)
from scripts.hil._qualification.proofs.captures import (
    _has_bound_capture,
    _valid_tier_capture_row,
)
from scripts.hil._qualification.provenance import _archive_backed_run, _capture_rows
from scripts.hil._qualification.evaluation.evidence import (
    BASIC_OUTPUTS,
    _pass,
    _proof,
)
from scripts.hil._qualification.evaluation.artifacts import _scope_artifact
from scripts.hil._qualification.proofs.restoration import (
    _valid_final_output_restoration,
    _valid_restoration_capture,
)
from scripts.hil._qualification.proofs.soak import _valid_tier_soak
from scripts.hil._qualification.context import resolve_root


def _bronze_proof(
    run: dict[str, Any],
    revision: dict[str, Any],
    claim: str,
    repo_root: Path | None = None,
) -> dict[str, Any] | None:
    item = _proof(run, claim)
    if not _pass(item, repo_root=repo_root) or not item.get("evidence"):
        return None
    artifact = _scope_artifact(
        item.get("claim_artifact"),
        run,
        revision,
        artifact_type="bronze_evidence",
        repo_root=repo_root,
    )
    if (
        artifact is None
        or item.get("claim_artifact") not in item["evidence"]
        or artifact.get("claim") != claim
    ):
        return None
    if claim == "identity":
        return (
            {**artifact, "evidence": item["evidence"]}
            if artifact.get("identity_confirmed") is True
            else None
        )
    if claim == "fresh_telemetry":
        age = artifact.get("sample_age_seconds")
        basis = artifact.get("freshness_basis", "recent_rest_sample")
        if (
            artifact.get("fresh") is not True
            or artifact.get("plausible") is not True
            or type(age) is not int
            or age < 0
            or not (
                basis == "recent_rest_sample"
                and age <= 60
                or basis == "capture_bound_status"
                and age > 60
                and _capture_bound_fresh_telemetry(item, resolve_root(repo_root))
            )
        ):
            return None
        return {**artifact, "evidence": item["evidence"]}
    # A human attestation cannot substitute for a real active protocol probe.
    # Require the existing route/session/build-bound GATT row.
    capture = item.get("capture_evidence")
    if capture not in item["evidence"] or not _has_bound_bronze_probe(
        [capture],
        route=run["route"],
        revision_id=revision["id"],
        firmware_version=run["firmware_version"],
        run_id=run["run_id"],
        captured_at=run["captured_at"],
        session_id=run["session_id"],
        build_fingerprint=run["build_fingerprint"],
        repo_root=repo_root,
    ):
        return None
    return {**artifact, "evidence": item["evidence"]}


def _bound_capture(
    path: Any,
    run: dict[str, Any],
    revision: dict[str, Any],
    feature: str,
    state: Any,
    *,
    action_stage: str = "transition",
    evidence: Any = None,
    repo_root: Path | None = None,
) -> bool:
    if not isinstance(path, str) or path not in run.get("evidence", []):
        return False
    requested_state = state == "on" if isinstance(state, str) else state
    rows = _capture_rows([path], repo_root=repo_root)
    return bool(
        rows
        and any(
            _valid_tier_capture_row(
                row,
                {
                    "route": run["route"],
                    "revision_id": revision["id"],
                    "firmware_version": run["firmware_version"],
                    "run_id": run["run_id"],
                    "session_id": run["session_id"],
                    "build_fingerprint": run["build_fingerprint"],
                    "captured_at": run["captured_at"],
                },
                feature,
                requested_state,
                action_stage,
                evidence,
                require_source_graph=_archive_backed_run(run),
                repo_root=repo_root,
            )
            for row in rows
        )
    )


def _output_pass(
    item: dict[str, Any],
    run: dict[str, Any],
    revision: dict[str, Any],
    feature: str,
    repo_root: Path | None = None,
) -> bool:
    review = item.get("physical_review")
    if not _pass(item, repo_root=repo_root) or not isinstance(review, dict):
        return False
    transitions = review.get("output_transitions")
    if not isinstance(transitions, list) or len(transitions) != 2:
        return False
    if _archive_backed_run(run) and not _valid_final_output_restoration(
        item,
        feature,
        {
            "route": run.get("route"),
            "revision_id": revision.get("id"),
            "firmware_version": run.get("firmware_version"),
            "run_id": run.get("run_id"),
            "captured_at": run.get("captured_at"),
            "session_id": run.get("session_id"),
            "build_fingerprint": run.get("build_fingerprint"),
        },
        repo_root=repo_root,
    ):
        return False
    states: set[str] = set()
    for entry in transitions:
        if not isinstance(entry, dict) or entry.get("state") not in {"on", "off"}:
            return False
        state = entry["state"]
        artifact = _scope_artifact(
            entry.get("evidence"),
            run,
            revision,
            artifact_type="output_transition",
            repo_root=repo_root,
        )
        if (
            state in states
            or artifact is None
            or entry.get("evidence") not in item.get("evidence", [])
            or entry.get("capture_evidence") not in item.get("evidence", [])
            or artifact.get("feature") != feature
            or artifact.get("requested_state") != state
            or artifact.get("observed_state") != state
            or artifact.get("restored") is not True
            or artifact.get("initial_state") not in {"on", "off"}
            or artifact.get("restored_state") != artifact.get("initial_state")
            or not _bound_capture(
                entry.get("capture_evidence"),
                run,
                revision,
                feature,
                state,
                evidence=item.get("evidence"),
                repo_root=repo_root,
            )
            or not _bound_restoration(
                entry.get("restoration_capture"),
                item,
                run,
                revision,
                feature,
                artifact.get("initial_state") == "on" if artifact else None,
                repo_root=repo_root,
            )
        ):
            return False
        states.add(state)
    return states == {"on", "off"}


def _restoration_pass(
    item: dict[str, Any],
    run: dict[str, Any],
    revision: dict[str, Any],
    feature: str,
    repo_root: Path | None = None,
) -> bool:
    review = item.get("physical_review")
    revision_id = revision.get("id")
    if not isinstance(review, dict) or not isinstance(revision_id, str):
        return False
    scope = {
        "route": run.get("route"),
        "revision_id": revision.get("id"),
        "firmware_version": run.get("firmware_version"),
        "run_id": run.get("run_id"),
        "captured_at": run.get("captured_at"),
        "session_id": run.get("session_id"),
        "build_fingerprint": run.get("build_fingerprint"),
    }
    artifact = _scope_artifact(
        review.get("restoration_evidence") if isinstance(review, dict) else None,
        run,
        revision,
        artifact_type="feature_restoration",
        repo_root=repo_root,
    )
    return bool(
        _pass(item, repo_root=repo_root)
        and _has_bound_capture(
            item.get("evidence"),
            route=run.get("route"),
            revision_id=revision_id,
            firmware_version=run.get("firmware_version"),
            run_id=run.get("run_id"),
            captured_at=run.get("captured_at"),
            session_id=run.get("session_id"),
            build_fingerprint=run.get("build_fingerprint"),
            result_key=feature,
            capability=True,
            expected_verdict="ok",
            repo_root=repo_root,
        )
        and artifact
        and review.get("restoration_evidence") in item.get("evidence", [])
        and artifact.get("feature") == feature
        and artifact.get("restored") is True
        and artifact.get("pre_state") is not None
        and artifact.get("restored_state") == artifact.get("pre_state")
        and _bound_restoration(
            review.get("restoration_capture"),
            item,
            run,
            revision,
            feature,
            artifact.get("pre_state"),
            repo_root=repo_root,
        )
        and (
            not _archive_backed_run(run)
            or _valid_restoration_capture(
                review.get("restoration_capture"),
                item,
                scope,
                feature,
                artifact.get("pre_state"),
                require_change=True,
                repo_root=repo_root,
            )
        )
    )


def _bound_restoration(
    capture: Any,
    item: dict[str, Any],
    run: dict[str, Any],
    revision: dict[str, Any],
    feature: str,
    restored_state: Any,
    repo_root: Path | None = None,
) -> bool:
    if not isinstance(capture, str) or capture not in item.get("evidence", []):
        return False
    rows = _capture_rows([capture], repo_root=repo_root)
    return bool(
        rows
        and _bound_capture(
            capture,
            run,
            revision,
            feature,
            restored_state,
            action_stage="restoration",
            evidence=item.get("evidence"),
            repo_root=repo_root,
        )
    )


def _feature_pass(
    item: dict[str, Any],
    run: dict[str, Any],
    revision: dict[str, Any],
    feature: str,
    repo_root: Path | None = None,
) -> bool:
    # Experimental HIL grants authorize one guarded operator action; they do
    # not authorize production qualification. Keep this check at the evaluator
    # boundary so imported or hand-edited feature records cannot promote an
    # experimental run into Silver or Gold.
    if run.get("authorization_context") != "production":
        return False
    if feature in BASIC_OUTPUTS:
        return _output_pass(item, run, revision, feature, repo_root=repo_root)
    return _restoration_pass(item, run, revision, feature, repo_root=repo_root)


def _scenario_pass(
    item: dict[str, Any],
    run: dict[str, Any],
    revision: dict[str, Any],
    scenario: str,
    repo_root: Path | None = None,
) -> bool:
    revision_id = revision.get("id")
    if not isinstance(revision_id, str):
        return False
    return _pass(item, repo_root=repo_root) and _has_bound_capture(
        item.get("evidence"),
        route=run.get("route"),
        revision_id=revision_id,
        firmware_version=run.get("firmware_version"),
        run_id=run.get("run_id"),
        captured_at=run.get("captured_at"),
        session_id=run.get("session_id"),
        build_fingerprint=run.get("build_fingerprint"),
        result_key=scenario,
        capability=False,
        expected_verdict="ok",
        repo_root=repo_root,
    )


def _soak_pass(
    item: dict[str, Any],
    run: dict[str, Any],
    revision: dict[str, Any],
    repo_root: Path | None = None,
) -> bool:
    scope = {
        "route": run.get("route"),
        "revision_id": revision.get("id"),
        "firmware_version": run.get("firmware_version"),
        "run_id": run.get("run_id"),
        "captured_at": run.get("captured_at"),
        "session_id": run.get("session_id"),
        "build_fingerprint": run.get("build_fingerprint"),
    }
    return _pass(item, repo_root=repo_root) and _valid_tier_soak(
        item, scope, repo_root=repo_root
    )
