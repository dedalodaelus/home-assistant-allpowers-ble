"""Apply operator review decisions to a pending qualification matrix."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import core as _core
from .claim_support import _evidence_digests


def _review_capture_path(
    run_rel: Path, review_tag: str, feature: str, index: int
) -> str:
    return (run_rel / f"{review_tag}-{feature}-{index:02d}.jsonl").as_posix()


def _write_review_capture(
    path: str,
    references: list[dict[str, _core.Any]],
    feature: str,
    scope: dict[str, Any],
    files: dict[Path, bytes],
    root: Path,
) -> None:
    rows = [
        {
            **scope,
            "capability": feature,
            "operation_id": feature,
            "requested_state": reference["requested_state"],
            "direction": "write",
            "action_stage": reference["action_stage"],
            "verdict": "ok",
            "physical_outcome": "pass",
            "session_generation": reference["session_generation"],
            "source_trace_sha256": reference["trace_sha256"],
            "source_frame_sha256": reference["frame_sha256"],
            "source_frame_seq": reference["frame_seq"],
            "source_transaction_sha256": reference["transaction_sha256"],
            "source_step_id": reference["source_step_id"],
            "source_action_index": reference["source_action_index"],
        }
        for reference in references
    ]
    rows.sort(key=lambda row: (row["session_generation"], row["source_frame_seq"]))
    files[root / path] = "".join(
        _core.json.dumps(row, sort_keys=True) + "\n" for row in rows
    ).encode()


def _apply_feature_reviews(
    accepted_cycles: dict[str, Any],
    presence_evidence: dict[str, Any],
    common_evidence: list[str],
    updated: dict[str, Any],
    tier: str,
    run_rel: Path,
    root: Path,
    files: dict[Path, bytes],
    scope: dict[str, Any],
    reviewer: str,
    reviewed_at: str,
    assurance: str,
    review_tag: str,
) -> list[str]:
    applied_capabilities: list[str] = []
    for feature, cycles in accepted_cycles.items():
        updated["feature_presence"][feature] = {
            "status": "present",
            "evidence": presence_evidence.get(feature, common_evidence),
            "reviewed_by": reviewer,
            "reviewed_at": reviewed_at,
            "assurance": assurance,
            "evidence_sha256": _evidence_digests(
                presence_evidence.get(feature, common_evidence), files, root
            ),
        }
        if tier == "gold" and feature not in {"ac_output", "dc_output", "light_output"}:
            if len(cycles) != 1:
                continue
            cycle = cycles[0]
            path = (run_rel / f"{review_tag}-{feature}-restoration.json").as_posix()
            restoration_capture = _review_capture_path(run_rel, review_tag, feature, 1)
            _write_review_capture(
                restoration_capture,
                [cycle["change_frame_evidence"], cycle["restore_frame_evidence"]],
                feature,
                scope,
                files,
                root,
            )
            artifact = {
                "artifact_type": "feature_restoration",
                **scope,
                "feature": feature,
                "restored": True,
                "pre_state": cycle["initial_state"],
                "restored_state": cycle["initial_state"],
            }
            files[root / path] = (
                _core.json.dumps(artifact, sort_keys=True, indent=2) + "\n"
            ).encode()
            evidence = [*common_evidence, restoration_capture, path]
            updated["write_capabilities"][feature] = {
                "status": "pass",
                "evidence": evidence,
                "physical_review": {
                    "outcome": "confirmed_pass",
                    "reviewed_by": reviewer,
                    "reviewed_at": reviewed_at,
                    "assurance": assurance,
                    "restoration_evidence": path,
                    "restoration_capture": restoration_capture,
                },
            }
            updated["write_capabilities"][feature]["physical_review"][
                "evidence_sha256"
            ] = _evidence_digests(evidence, files, root)
            applied_capabilities.append(feature)
            continue
        if feature not in {"ac_output", "dc_output", "light_output"}:
            continue
        by_state: dict[str, dict[str, _core.Any]] = {}
        for cycle in cycles:
            target = cycle["target_state"]
            if target in {"on", "off"} and target not in by_state:
                by_state[target] = cycle
        if set(by_state) != {"on", "off"}:
            continue
        final_state = cycles[0]["final_restore_state"]
        final_reference = cycles[0]["final_restore_frame_evidence"]
        if (
            final_state not in {"on", "off"}
            or final_reference.get("source_action_index") != 3
            or final_reference.get("action_stage") != "restoration"
            or final_reference.get("requested_state") != (final_state == "on")
            or any(
                cycle["final_restore_state"] != final_state
                or cycle["final_restore_frame_evidence"] != final_reference
                for cycle in cycles
            )
        ):
            continue
        final_capture = _review_capture_path(run_rel, review_tag, feature, 3)
        _write_review_capture(
            final_capture, [final_reference], feature, scope, files, root
        )
        transitions = []
        evidence = [*common_evidence, final_capture]
        for state_index, state in enumerate(("on", "off"), start=1):
            cycle = by_state[state]
            expected_initial = "off" if state == "on" else "on"
            if cycle["initial_state"] != expected_initial:
                continue
            capture = _review_capture_path(run_rel, review_tag, feature, state_index)
            _write_review_capture(
                capture,
                [
                    cycle["change_frame_evidence"],
                    cycle["restore_frame_evidence"],
                ],
                feature,
                scope,
                files,
                root,
            )
            artifact_path = (
                run_rel / f"{review_tag}-{feature}-{state}-transition.json"
            ).as_posix()
            artifact = {
                "artifact_type": "output_transition",
                **scope,
                "feature": feature,
                "requested_state": state,
                "observed_state": state,
                "initial_state": expected_initial,
                "restored": True,
                "restored_state": expected_initial,
            }
            files[root / artifact_path] = (
                _core.json.dumps(artifact, sort_keys=True, indent=2) + "\n"
            ).encode()
            evidence.extend((capture, artifact_path))
            transitions.append(
                {
                    "state": state,
                    "evidence": artifact_path,
                    "capture_evidence": capture,
                    "restoration_capture": capture,
                }
            )
        if len(transitions) != 2:
            continue
        updated["write_capabilities"][feature] = {
            "status": "pass",
            "evidence": evidence,
            "physical_review": {
                "outcome": "confirmed_pass",
                "reviewed_by": reviewer,
                "reviewed_at": reviewed_at,
                "assurance": assurance,
                "reviewer_independent_from_operator": assurance
                == "independently_reviewed",
                "output_transitions": transitions,
                "final_restoration": {
                    "state": final_state,
                    "capture_evidence": final_capture,
                    "frame_evidence": final_reference,
                    "confirmed": True,
                    "reviewer_independent_from_operator": assurance
                    == "independently_reviewed",
                    "assurance": assurance,
                },
            },
        }
        updated["write_capabilities"][feature]["physical_review"]["evidence_sha256"] = (
            _evidence_digests(evidence, files, root)
        )
        applied_capabilities.append(feature)
    return applied_capabilities


def apply_tier_review_changes(
    accepted_cycles: dict[str, Any],
    history: list[Any],
    review_file: Path,
    presence_evidence: dict[str, Any],
    reviewed_scenarios: list[dict[str, Any]],
    reviewed_absences: list[dict[str, Any]],
    updated: dict[str, Any],
    tier: str,
    run_rel: Path,
    root: Path,
    files: dict[Path, bytes],
    scope: dict[str, Any],
    common_evidence: list[str],
    reviewer: str,
    reviewed_at: str,
    assurance: str,
    session_evidence: str | None,
) -> tuple[list[str], list[str], str]:
    updated["review_history"] = history
    applied_scenarios: list[str] = []
    review_tag = _core.Path(review_file).name.removesuffix(".json")

    applied_capabilities = _apply_feature_reviews(
        accepted_cycles,
        presence_evidence,
        common_evidence,
        updated,
        tier,
        run_rel,
        root,
        files,
        scope,
        reviewer,
        reviewed_at,
        assurance,
        review_tag,
    )

    for decision in reviewed_scenarios:
        capture = (run_rel / "reconnect-failover-review.jsonl").as_posix()
        row = {
            **scope,
            "scenario": "reconnect_failover",
            "operation_id": "reconnect_failover",
            "direction": "write",
            "frame_hex": _core.STATUS_REQUEST_HEX,
            "verdict": "ok",
            "physical_outcome": "pass",
            "source_trace_sha256": decision["trace_sha256"],
            "source_frame_sha256": decision["frame_sha256"],
            "source_transaction_sha256": decision["transaction_sha256"],
            "source_frame_seq": decision["frame_seq"],
            "source_step_id": decision["source_step_id"],
            "session_generation": decision["session_generation"],
        }
        files[root / capture] = (_core.json.dumps(row, sort_keys=True) + "\n").encode()
        evidence = [*common_evidence, capture]
        result: dict[str, _core.Any] = {
            "status": "pass",
            "evidence": evidence,
            "physical_review": {
                "outcome": "confirmed_pass",
                "reviewed_by": reviewer,
                "reviewed_at": reviewed_at,
                "assurance": assurance,
            },
        }
        result["physical_review"]["evidence_sha256"] = _evidence_digests(
            evidence, files, root
        )
        updated["scenarios"]["reconnect_failover"] = result
        applied_scenarios.append("reconnect_failover")

    for decision in reviewed_absences:
        feature = decision["feature"]
        path = (run_rel / f"{review_tag}-{feature}-physical-absence.json").as_posix()
        artifact = {
            "artifact_type": "physical_absence",
            **scope,
            "feature": feature,
            "source_step_id": decision["source_step_id"],
            "physical_absence_confirmed": True,
            "safe_disable_confirmed": True,
            "reviewed_by": reviewer,
            "reviewed_at": reviewed_at,
            "assurance": assurance,
        }
        files[root / path] = (
            _core.json.dumps(artifact, sort_keys=True, indent=2) + "\n"
        ).encode()
        evidence = [
            *common_evidence,
            *([session_evidence] if session_evidence else []),
            path,
        ]
        updated["feature_presence"][feature] = {
            "status": "absent",
            "evidence": evidence,
            "reviewed_by": reviewer,
            "reviewed_at": reviewed_at,
            "assurance": assurance,
            "evidence_sha256": _evidence_digests(evidence, files, root),
        }
        updated["write_capabilities"][feature] = {
            "status": "not_applicable",
            "evidence": evidence,
            "rationale": "reviewed physical absence and safe disable",
        }
        applied_capabilities.append(f"{feature}: absent")
    return applied_capabilities, applied_scenarios, review_tag
