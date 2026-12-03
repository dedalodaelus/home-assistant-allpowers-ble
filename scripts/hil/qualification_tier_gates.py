from __future__ import annotations

from typing import Any
from scripts.hil.qualification_capture_bronze import (
    _capture_bound_fresh_telemetry,
    _has_bound_bronze_probe,
)
from scripts.hil.qualification_capture_public import (
    _has_bound_capture,
    _valid_tier_capture_row,
)
from scripts.hil.qualification_provenance import _archive_backed_run, _capture_rows
from scripts.hil.qualification_tier_evidence import (
    BASIC_OUTPUTS,
    _pass,
    _proof,
    _scope_artifact,
)
from scripts.hil.qualification_tier_proofs import (
    _valid_final_output_restoration,
    _valid_restoration_capture,
    _valid_tier_soak,
)
from scripts.hil import qualification_context


def _bronze_proof(
    run: dict[str, Any], revision: dict[str, Any], claim: str
) -> dict[str, Any] | None:
    item = _proof(run, claim)
    if not _pass(item) or not item.get("evidence"):
        return None
    artifact = _scope_artifact(
        item.get("claim_artifact"),
        run,
        revision,
        artifact_type="bronze_evidence",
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
                and _capture_bound_fresh_telemetry(item, qualification_context.ROOT)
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
) -> bool:
    if not isinstance(path, str) or path not in run.get("evidence", []):
        return False
    requested_state = state == "on" if isinstance(state, str) else state
    rows = _capture_rows([path])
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
            )
            for row in rows
        )
    )


def _output_pass(
    item: dict[str, Any], run: dict[str, Any], revision: dict[str, Any], feature: str
) -> bool:
    review = item.get("physical_review")
    if not _pass(item) or not isinstance(review, dict):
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
            )
            or not _bound_restoration(
                entry.get("restoration_capture"),
                item,
                run,
                revision,
                feature,
                artifact.get("initial_state") == "on" if artifact else None,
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
) -> bool:
    review = item.get("physical_review")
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
    )
    return bool(
        _pass(item)
        and _has_bound_capture(
            item.get("evidence"),
            route=run.get("route"),
            revision_id=revision.get("id"),
            firmware_version=run.get("firmware_version"),
            run_id=run.get("run_id"),
            captured_at=run.get("captured_at"),
            session_id=run.get("session_id"),
            build_fingerprint=run.get("build_fingerprint"),
            result_key=feature,
            capability=True,
            expected_verdict="ok",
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
) -> bool:
    if not isinstance(capture, str) or capture not in item.get("evidence", []):
        return False
    rows = _capture_rows([capture])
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
        )
    )


def _feature_pass(
    item: dict[str, Any], run: dict[str, Any], revision: dict[str, Any], feature: str
) -> bool:
    # Experimental HIL grants authorize one guarded operator action; they do
    # not authorize production qualification. Keep this check at the evaluator
    # boundary so imported or hand-edited feature records cannot promote an
    # experimental run into Silver or Gold.
    if run.get("authorization_context") != "production":
        return False
    if feature in BASIC_OUTPUTS:
        return _output_pass(item, run, revision, feature)
    return _restoration_pass(item, run, revision, feature)


def _scenario_pass(
    item: dict[str, Any],
    run: dict[str, Any],
    revision: dict[str, Any],
    scenario: str,
) -> bool:
    return _pass(item) and _has_bound_capture(
        item.get("evidence"),
        route=run.get("route"),
        revision_id=revision.get("id"),
        firmware_version=run.get("firmware_version"),
        run_id=run.get("run_id"),
        captured_at=run.get("captured_at"),
        session_id=run.get("session_id"),
        build_fingerprint=run.get("build_fingerprint"),
        result_key=scenario,
        capability=False,
        expected_verdict="ok",
    )


def _soak_pass(
    item: dict[str, Any], run: dict[str, Any], revision: dict[str, Any]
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
    return _pass(item) and _valid_tier_soak(item, scope)
