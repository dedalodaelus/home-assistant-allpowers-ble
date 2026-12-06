"""Read operator-reviewed trace artifacts into Tier review evidence maps."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from . import review_wizard_support as _wizard


def collect_tier_trace_evidence(
    steps: list[Any],
    by_id: Mapping[Any, Any],
    by_source_digest: dict[str, Any],
    execution_by_step: Mapping[Any, Any],
    final_restorations: dict[str, Any],
    recorded_cycles: dict[str, Any],
    recorded_targets: dict[str, Any],
    route: str,
    run: dict[str, Any],
    tier: str,
) -> None:
    for step in steps:
        if not isinstance(step, dict):
            continue
        _wizard.present(
            f"  {step.get('step_id')}: machine outcome {step.get('outcome')}"
        )
        for reference in step.get("machine_evidence", []):
            if not isinstance(reference, dict):
                continue
            content = by_id.get(reference.get("artifact_id"), {})
            kind = (
                content.get("kind", "unknown")
                if isinstance(content, dict)
                else "unknown"
            )
            _wizard.present(f"    {reference.get('artifact_id')}: {kind}")
            if kind == "guided_step_evidence" and isinstance(content, dict):
                _wizard.present(
                    "      physical change / restoration reported by operator: "
                    f"{content.get('physical_change_outcome', 'unavailable')} / "
                    f"{content.get('physical_restore_outcome', 'unavailable')}"
                )
                for index, action in enumerate(content.get("actions", []), start=1):
                    if not isinstance(action, dict):
                        continue
                    _wizard.present(
                        f"      action {index}: {action.get('outcome')} on "
                        f"{action.get('route', 'unknown')} route, "
                        f"session generation {action.get('session_generation', 'unknown')}"
                    )
                    for digest in action.get("trace_evidence_sha256", []):
                        trace = by_source_digest.get(digest, {})
                        if (
                            not isinstance(trace, dict)
                            or trace.get("kind") != "gatt_trace_metadata"
                        ):
                            continue
                        _wizard.present(
                            f"        capture {digest[:12]}: "
                            f"route {trace.get('observed_route')}, "
                            f"complete={trace.get('complete')}"
                        )
                        for frame in trace.get("frames", []):
                            if not isinstance(frame, dict) or not (
                                "output_states" in frame or "setting_states" in frame
                            ):
                                continue
                            decoded = frame.get(
                                "output_states", frame.get("setting_states")
                            )
                            _wizard.present(
                                f"          seq {frame.get('seq')}, "
                                f"generation {frame.get('session_generation')}, "
                                f"{decoded}, frame SHA-256 {frame.get('frame_sha256')}"
                            )
                content_step_id = content.get("step_id")
                if not isinstance(content_step_id, str):
                    continue
                artifact_feature = _wizard._FEATURE_STEPS.get(content_step_id)
                if artifact_feature is None:
                    continue
                step_execution = execution_by_step.get(content_step_id, {})
                production_authorized = (
                    isinstance(step_execution, dict)
                    and step_execution.get("authorization_context") == "production"
                    and step_execution.get("authorization_context_source")
                    == "runtime_production_authorized"
                )
                if not production_authorized:
                    _wizard.present(
                        "      This write has no verified production authorization "
                        "context; it cannot contribute to a Silver or Gold PASS."
                    )
                actions = content.get("actions", [])
                is_output = artifact_feature in {
                    "ac_output",
                    "dc_output",
                    "light_output",
                }
                is_setting = artifact_feature in {
                    "eco_mode",
                    "work_mode",
                    "eco_timeout",
                    "car_charger",
                }
                output_cycles = content.get("output_cycles")
                if (
                    production_authorized
                    and is_output
                    and content.get("outcome") == "pass"
                    and len(actions) == 4
                    and isinstance(output_cycles, list)
                    and len(output_cycles) == 2
                    and content.get("final_restore_action_index") == 3
                    and content.get("final_restore_outcome") == "correct"
                ):
                    final_state = content.get("initial_state")
                    final_restore = (
                        _wizard._trace_operation_reference(
                            actions[3],
                            by_source_digest,
                            feature=artifact_feature,
                            state=final_state,
                            route=route,
                            action_index=3,
                            action_stage="restoration",
                            step_id=content.get("step_id"),
                        )
                        if final_state in {"on", "off"}
                        else None
                    )
                    if final_restore is None:
                        output_cycles = []
                    else:
                        final_restorations[artifact_feature] = {
                            "step_id": content.get("step_id"),
                            "frame_evidence": final_restore,
                            "trace_sha256": sorted(
                                actions[3].get("trace_evidence_sha256", [])
                            ),
                        }
                    for cycle in output_cycles:
                        if not isinstance(cycle, dict):
                            continue
                        change_index = cycle.get("change_action_index")
                        restore_index = cycle.get("restore_action_index")
                        initial = cycle.get("initial_state")
                        target = cycle.get("target_state")
                        if (
                            type(change_index) is not int
                            or type(restore_index) is not int
                            or change_index not in range(4)
                            or restore_index not in range(4)
                            or initial not in {"on", "off"}
                            or target not in {"on", "off"}
                            or initial == target
                            or cycle.get("physical_change_outcome") != "correct"
                            or cycle.get("physical_restore_outcome") != "correct"
                        ):
                            continue
                        change = actions[change_index]
                        restore = actions[restore_index]
                        change_reference = _wizard._trace_operation_reference(
                            change,
                            by_source_digest,
                            feature=artifact_feature,
                            state=target,
                            route=route,
                            action_index=change_index,
                            action_stage="transition",
                            step_id=content.get("step_id"),
                        )
                        restore_reference = _wizard._trace_operation_reference(
                            restore,
                            by_source_digest,
                            feature=artifact_feature,
                            state=initial,
                            route=route,
                            action_index=restore_index,
                            action_stage="restoration",
                            step_id=content.get("step_id"),
                        )
                        if change_reference and restore_reference:
                            recorded_targets.setdefault(artifact_feature, set()).add(
                                target
                            )
                            record = {
                                "step_id": content.get("step_id"),
                                "initial_state": initial,
                                "target_state": target,
                                "change_frame_evidence": change_reference,
                                "restore_frame_evidence": restore_reference,
                                "change_trace_sha256": sorted(
                                    change.get("trace_evidence_sha256", [])
                                ),
                                "restore_trace_sha256": sorted(
                                    restore.get("trace_evidence_sha256", [])
                                ),
                                "final_restore_frame_evidence": final_restore,
                                "final_restore_trace_sha256": sorted(
                                    actions[3].get("trace_evidence_sha256", [])
                                ),
                                "final_restore_state": content.get("initial_state"),
                            }
                            if record not in recorded_cycles.setdefault(
                                artifact_feature, []
                            ):
                                recorded_cycles[artifact_feature].append(record)
                if (
                    production_authorized
                    and (tier == "gold" and is_setting)
                    and content.get("outcome") == "pass"
                    and content.get("physical_change_outcome") == "correct"
                    and content.get("physical_restore_outcome") == "correct"
                    and len(actions) == 2
                ):
                    change, restore = actions
                    target = content.get("target_state")
                    initial = content.get("initial_state")
                    if (
                        isinstance(change, dict)
                        and isinstance(restore, dict)
                        and change.get("confirmed") is True
                        and restore.get("confirmed") is True
                        and change.get("trace_valid") is True
                        and restore.get("trace_valid") is True
                        and change.get("route") == run.get("route")
                        and restore.get("route") == run.get("route")
                        and type(change.get("session_generation")) is int
                        and change.get("session_generation")
                        == restore.get("session_generation")
                        and target in {"on", "off"}
                        and initial in {"on", "off"}
                        and type(target) is type(initial)
                        and target != initial
                    ):
                        change_reference = _wizard._trace_operation_reference(
                            change,
                            by_source_digest,
                            feature=artifact_feature,
                            state=target,
                            route=route,
                            action_index=0,
                            step_id=content.get("step_id"),
                        )
                        restore_reference = _wizard._trace_operation_reference(
                            restore,
                            by_source_digest,
                            feature=artifact_feature,
                            state=initial,
                            route=route,
                            action_index=1,
                            step_id=content.get("step_id"),
                        )
                        if change_reference and restore_reference:
                            recorded_targets.setdefault(artifact_feature, set()).add(
                                target
                            )
                            cycle = {
                                "step_id": content.get("step_id"),
                                "initial_state": initial,
                                "target_state": target,
                                "change_frame_evidence": change_reference,
                                "restore_frame_evidence": restore_reference,
                                "change_trace_sha256": sorted(
                                    change.get("trace_evidence_sha256", [])
                                ),
                                "restore_trace_sha256": sorted(
                                    restore.get("trace_evidence_sha256", [])
                                ),
                                "final_restore_frame_evidence": restore_reference,
                                "final_restore_trace_sha256": sorted(
                                    restore.get("trace_evidence_sha256", [])
                                ),
                                "final_restore_state": initial,
                            }
                            if cycle not in recorded_cycles.setdefault(
                                artifact_feature, []
                            ):
                                recorded_cycles[artifact_feature].append(cycle)
                    elif (
                        production_authorized
                        and tier == "gold"
                        and is_setting
                        and isinstance(change, dict)
                        and isinstance(restore, dict)
                        and content.get("outcome") == "pass"
                        and content.get("physical_change_outcome") == "correct"
                        and content.get("physical_restore_outcome") == "correct"
                        and change.get("confirmed") is True
                        and restore.get("confirmed") is True
                        and change.get("trace_valid") is True
                        and restore.get("trace_valid") is True
                        and change.get("route") == run.get("route")
                        and restore.get("route") == run.get("route")
                        and type(change.get("session_generation")) is int
                        and change.get("session_generation")
                        == restore.get("session_generation")
                        and type(target) is type(initial)
                        and target != initial
                        and _wizard._trace_operation_reference(
                            change,
                            by_source_digest,
                            feature=artifact_feature,
                            state=target,
                            route=route,
                            action_index=0,
                            step_id=content.get("step_id"),
                        )
                        and _wizard._trace_operation_reference(
                            restore,
                            by_source_digest,
                            feature=artifact_feature,
                            state=initial,
                            route=route,
                            action_index=1,
                            step_id=content.get("step_id"),
                        )
                    ):
                        change_reference = _wizard._trace_operation_reference(
                            change,
                            by_source_digest,
                            feature=artifact_feature,
                            state=target,
                            route=route,
                            action_index=0,
                            step_id=content.get("step_id"),
                        )
                        restore_reference = _wizard._trace_operation_reference(
                            restore,
                            by_source_digest,
                            feature=artifact_feature,
                            state=initial,
                            route=route,
                            action_index=1,
                            step_id=content.get("step_id"),
                        )
                        cycle = {
                            "step_id": content.get("step_id"),
                            "initial_state": initial,
                            "target_state": target,
                            "change_frame_evidence": change_reference,
                            "restore_frame_evidence": restore_reference,
                            "change_trace_sha256": sorted(
                                change.get("trace_evidence_sha256", [])
                            ),
                            "restore_trace_sha256": sorted(
                                restore.get("trace_evidence_sha256", [])
                            ),
                            "final_restore_frame_evidence": restore_reference,
                            "final_restore_trace_sha256": sorted(
                                restore.get("trace_evidence_sha256", [])
                            ),
                            "final_restore_state": initial,
                        }
                        if cycle not in recorded_cycles.setdefault(
                            artifact_feature, []
                        ):
                            recorded_cycles[artifact_feature].append(cycle)
