"""Per-step evidence checks for objective HIL run eligibility."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def assess_planned_steps(
    run_directory: Path,
    *,
    blockers: list[dict[str, str]],
    by_id: dict[str, list[dict[str, Any]]],
    execution: dict[str, Any],
    execution_path: Path,
    plan_steps: list[Any],
    requested_route: Any,
    requested_tier: str,
    routes: Any,
    session: dict[str, Any],
    session_path: Path,
    status_exchange: Any,
) -> list[dict[str, str]]:
    """Append blockers for planned steps whose evidence is incomplete or unsafe."""
    from ..onboard import (
        PASS_OUTCOMES,
        TIER_OPTIONAL_ABSENCE_FEATURES,
        TIER_REQUIRED_STEP_IDS,
        _bronze_sample_window_is_only_freshness_failure,
        _finding,
        _safe_read_file,
        _valid_bronze_capture,
        _valid_tier_step_acquisition,
        _verified_artifact_refs,
    )

    for planned in plan_steps:
        if not isinstance(planned, dict) or not isinstance(planned.get("id"), str):
            blockers.append(
                _finding(
                    "plan_step",
                    "invalid",
                    "planned step record is malformed",
                    session_path,
                )
            )
            continue
        step_id = planned["id"]
        if planned.get("action") == "exclude":
            capabilities = session.get("runtime_capabilities")
            capability_flags = (
                capabilities.get("capabilities")
                if isinstance(capabilities, dict)
                else None
            )
            controls = session.get("controls")
            control = (
                controls.get("car_charger") if isinstance(controls, dict) else None
            )
            feature_facts = (
                capabilities.get("features", {}).get("car_charger")
                if isinstance(capabilities, dict)
                and isinstance(capabilities.get("features"), dict)
                else None
            )
            from ..guided import capability_identity_matches_session

            proof = planned.get("safe_disable_proof")
            rows = by_id.get(step_id, [])
            substantiated = (
                step_id == "car_charger_reversal"
                and planned.get("feature") == "car_charger"
                and planned.get("eligibility") == "review_required"
                and isinstance(proof, dict)
                and proof.get("runtime_option_enabled") is False
                and proof.get("normal_control_available") is False
                and isinstance(capability_flags, dict)
                and isinstance(capabilities, dict)
                and capabilities.get("schema_version") == 2
                and capabilities.get("available", True) is True
                and capabilities.get("verified") is True
                and capabilities.get("identity_conflicted") is False
                and capabilities.get("connected") is True
                and capabilities.get("settings_fresh") is True
                and capabilities.get("pending_transaction") is False
                and type(capabilities.get("session_generation")) is int
                and capabilities["session_generation"] >= 1
                and capability_identity_matches_session(capabilities, session)
                and capability_flags.get("car_charger_enabled") is False
                and isinstance(control, dict)
                and control.get("available") is False
                and control.get("availability_verified") is True
                and isinstance(feature_facts, dict)
                and feature_facts.get("runtime_ready") is True
                and feature_facts.get("physical_presence") == "unknown"
                and len(rows) == 1
                and rows[0].get("outcome") == "pending_review"
                and rows[0].get("reason")
                == "optional control is safely disabled; pending explicit reviewed exclusion"
                and rows[0].get("safe_disable_proof") == proof
            )
            if not substantiated:
                blockers.append(
                    _finding(
                        step_id,
                        "invalid_exclusion",
                        "optional-control exclusion lacks verified disabled-option and unavailable-control evidence",
                        execution_path,
                    )
                )
            continue
        if (
            planned.get("eligibility") == "not_applicable"
            or planned.get("action") == "not_applicable"
        ):
            capabilities = session.get("runtime_capabilities")
            features = (
                capabilities.get("features") if isinstance(capabilities, dict) else None
            )
            feature = planned.get("feature")
            feature_facts = (
                features.get(feature) if isinstance(features, dict) else None
            )
            reasons = planned.get("reasons")
            expected_absent_feature = TIER_OPTIONAL_ABSENCE_FEATURES.get(step_id)
            substantiated_absence = (
                planned.get("action") == "not_applicable"
                and planned.get("eligibility") == "not_applicable"
                and (
                    step_id not in TIER_REQUIRED_STEP_IDS.get(requested_tier, set())
                    or (
                        expected_absent_feature is not None
                        and feature == expected_absent_feature
                    )
                )
                and isinstance(feature_facts, dict)
                and feature_facts.get("physical_presence") == "absent"
                and isinstance(reasons, list)
                and "runtime profile substantiates physical absence" in reasons
            )
            rows = by_id.get(step_id, [])
            if (
                not substantiated_absence
                or len(rows) != 1
                or rows[0].get("outcome") != "not_applicable"
            ):
                blockers.append(
                    _finding(
                        step_id,
                        "invalid_exclusion",
                        "step exclusion is not backed by a unique execution result and verified physical absence",
                        execution_path,
                    )
                )
            continue
        if planned.get("eligibility") not in {"eligible", "pending_authorization"}:
            if step_id == "minimum_output_requirement" and requested_tier in {
                "silver",
                "gold",
            }:
                continue
            blockers.append(
                _finding(
                    step_id,
                    str(planned.get("eligibility", "missing")),
                    "planned step was not eligible for execution",
                    session_path,
                )
            )
            continue
        rows = by_id.get(step_id, [])
        if len(rows) != 1:
            blockers.append(
                _finding(
                    step_id,
                    "missing_or_ambiguous",
                    "required planned step has no unique execution record",
                    execution_path,
                )
            )
            continue
        row = rows[0]
        outcome = row.get("outcome")
        if step_id == "guarded_recovery" and outcome == "shared_evidence":
            reconnect_rows = by_id.get("basic_reconnect", [])
            source = reconnect_rows[0] if len(reconnect_rows) == 1 else {}
            source_artifacts = _verified_artifact_refs(source, run_directory)
            if (
                source.get("outcome") == "pass"
                and row.get("evidence_run") == source.get("evidence_run")
                and source_artifacts
                and isinstance(source.get("observed_routes"), list)
                and isinstance(routes, list)
                and any(route in routes for route in source["observed_routes"])
            ):
                # The runner deliberately reuses the one real reconnect recovery
                # acquisition for Gold's guarded recovery step.
                continue
            blockers.append(
                _finding(
                    step_id,
                    "invalid_shared_evidence",
                    "guarded recovery does not reference the unique verified basic reconnect acquisition",
                    execution_path,
                )
            )
            continue
        if (
            step_id == "minimum_output_requirement"
            and requested_tier in {"silver", "gold"}
            and outcome == "pending_review"
        ):
            # The independent reviewer and tier evaluator resolve this gate from
            # reviewed output evidence. It is not an acquisition failure.
            continue
        if outcome not in PASS_OUTCOMES:
            failure_category = row.get("failure_category")
            if step_id == "read_only_probe":
                artifacts = _verified_artifact_refs(row, run_directory)
                bronze_artifact = next(
                    (
                        item
                        for item in artifacts
                        if Path(item["path"]).name == "tier-bronze-read-only.json"
                    ),
                    None,
                )
                bronze_bytes = (
                    _safe_read_file(run_directory, bronze_artifact["path"])
                    if bronze_artifact is not None
                    else None
                )
                try:
                    bronze = (
                        json.loads(bronze_bytes) if bronze_bytes is not None else None
                    )
                except UnicodeError, ValueError:
                    bronze = None
                if (
                    isinstance(bronze, dict)
                    and bronze.get("fresh_verified_samples") is not True
                ):
                    freshness = bronze.get("status_freshness")
                    marker_advanced = bool(
                        isinstance(freshness, dict)
                        and type(freshness.get("status_notification_count_before"))
                        is int
                        and type(freshness.get("status_notification_count_after"))
                        is int
                        and freshness["status_notification_count_after"]
                        > freshness["status_notification_count_before"]
                    )
                    window_exceeded = bool(
                        marker_advanced
                        and _bronze_sample_window_is_only_freshness_failure(bronze)
                        and status_exchange is not None
                        and isinstance(routes, list)
                        and isinstance(requested_route, str)
                        and _valid_bronze_capture(
                            run_directory,
                            bronze,
                            run_id=execution.get("run_id", ""),
                            routes=routes,
                            requested_route=requested_route,
                            status_exchange=status_exchange,
                        )
                    )
                    blockers.append(
                        _finding(
                            step_id,
                            (
                                "sample_window_exceeded"
                                if marker_advanced and window_exceeded
                                else "uncorrelated_capture"
                                if marker_advanced
                                else "missing_new_status_notification"
                            ),
                            (
                                "the interval between REST samples exceeds the 60-second freshness window"
                                if marker_advanced and window_exceeded
                                else "the accepted status notification is not correlated with the sampled values"
                                if marker_advanced
                                else "no advancing status-notification marker was observed in the current session"
                            ),
                            execution_path,
                        )
                    )
            refresh_failed = failure_category in {
                "refresh_failed",
                "refresh_unavailable",
            }
            blockers.append(
                _finding(
                    step_id,
                    str(failure_category)
                    if failure_category in {"refresh_failed", "refresh_unavailable"}
                    else str(outcome or "missing"),
                    (
                        "the read-only refresh button could not be safely resolved "
                        "or invoked; check that exactly one enabled ALLPOWERS Refresh "
                        "status button is linked to the selected device and loaded entry"
                        if refresh_failed
                        else "required applicable step did not pass"
                    ),
                    execution_path,
                )
            )
            continue
        if outcome == "not_applicable":
            if planned.get("eligibility") != "not_applicable":
                blockers.append(
                    _finding(
                        step_id,
                        outcome,
                        "step exclusion is not substantiated by the plan",
                        execution_path,
                    )
                )
            continue
        artifacts = _verified_artifact_refs(row, run_directory)
        if not artifacts:
            blockers.append(
                _finding(
                    step_id,
                    "missing_or_invalid_artifact",
                    "passed step has no valid referenced checkpoint or artifact",
                    execution_path,
                )
            )
            continue
        if planned.get("action") == "write" and not _valid_tier_step_acquisition(
            run_directory, step_id, artifacts
        ):
            blockers.append(
                _finding(
                    step_id,
                    "incomplete_or_unsafe_restoration",
                    "the action artifact does not prove complete transactions and confirmed final restoration",
                    execution_path,
                )
            )
            continue
        observed = row.get("observed_routes")
        if (
            not isinstance(observed, list)
            or not isinstance(routes, list)
            or not any(route in routes for route in observed)
        ):
            blockers.append(
                _finding(
                    step_id,
                    "route_mismatch",
                    "step evidence is not bound to the verified connected route",
                    execution_path,
                )
            )
            continue
        if step_id in {"read_only_probe", "physical_plausibility_observation"}:
            bronze_artifact = next(
                (
                    item
                    for item in artifacts
                    if Path(item["path"]).name == "tier-bronze-read-only.json"
                ),
                None,
            )
            bronze_bytes = (
                _safe_read_file(run_directory, bronze_artifact["path"])
                if bronze_artifact is not None
                else None
            )
            try:
                bronze = json.loads(bronze_bytes) if bronze_bytes is not None else None
            except UnicodeError, ValueError:
                bronze = None
            try:
                from ..evidence import _bronze_samples_fresh

                samples_fresh = bool(
                    isinstance(bronze, dict)
                    and _bronze_samples_fresh(
                        bronze.get("samples", []),
                        status_evidence=bronze.get("status_freshness"),
                        status_event=(
                            {
                                "event": "notification_decoded",
                                "capture_id": bronze["status_freshness"].get(
                                    "capture_id"
                                ),
                                "session_generation": bronze["status_freshness"].get(
                                    "session_generation"
                                ),
                                "seq": bronze["status_freshness"].get(
                                    "decoded_response_seq"
                                ),
                                "utc": bronze["status_freshness"].get(
                                    "decoded_response_at_utc"
                                ),
                                "capture_started_seq": bronze["status_freshness"].get(
                                    "capture_started_seq"
                                ),
                                "capture_stopped_seq": bronze["status_freshness"].get(
                                    "capture_stopped_seq"
                                ),
                                "status_measurement": bronze["status_freshness"].get(
                                    "status_measurement"
                                ),
                            }
                            if isinstance(bronze.get("status_freshness"), dict)
                            else None
                        ),
                    )
                )
            except ImportError, TypeError:
                samples_fresh = False
            status_capture_valid = bool(
                isinstance(bronze, dict)
                and status_exchange is not None
                and isinstance(routes, list)
                and isinstance(requested_route, str)
                and _valid_bronze_capture(
                    run_directory,
                    bronze,
                    run_id=execution.get("run_id", ""),
                    routes=routes,
                    requested_route=requested_route,
                    status_exchange=status_exchange,
                )
            )
            if not samples_fresh:
                freshness = (
                    bronze.get("status_freshness") if isinstance(bronze, dict) else None
                )
                if (
                    not isinstance(freshness, dict)
                    or type(freshness.get("status_notification_count_before"))
                    is not int
                    or type(freshness.get("status_notification_count_after")) is not int
                    or freshness["status_notification_count_after"]
                    <= freshness["status_notification_count_before"]
                ):
                    freshness_reason = "missing_new_status_notification"
                    freshness_message = "no advancing status-notification marker was observed in the current session"
                elif not status_capture_valid:
                    freshness_reason = "uncorrelated_capture"
                    freshness_message = "the status notification is not bound to the captured request and current session"
                elif _bronze_sample_window_is_only_freshness_failure(bronze):
                    freshness_reason = "sample_window_exceeded"
                    freshness_message = "the interval between REST samples exceeds the 60-second freshness window"
                else:
                    freshness_reason = "rest_timestamp_stale"
                    freshness_message = "REST sample timestamps are stale and the accepted status does not prove both samples fresh within 60 seconds"
                blockers.append(
                    _finding(
                        step_id,
                        freshness_reason,
                        freshness_message,
                        execution_path,
                    )
                )
            if (
                not isinstance(bronze, dict)
                or bronze.get("fresh_verified_samples") is not True
                or not samples_fresh
                or bronze.get("physical_observation") != "plausible"
                or not status_capture_valid
            ):
                blockers.append(
                    _finding(
                        step_id,
                        "incomplete_protocol_proof",
                        "physical observation or correlated complete status trace is missing",
                        execution_path,
                    )
                )
    return blockers
