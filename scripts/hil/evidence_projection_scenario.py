"""Project scenario checkpoints and correlate primary and cleanup evidence."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .evidence_contract_proofs import (
    _safe_utc,
    _verified_transaction_references,
)
from .evidence_projection_observation import _public_observation
from .evidence_projection_sources import _read_json
from .evidence_schema import (
    OUTCOMES,
    PUBLIC_SCHEMA,
    STEP_IDS,
)


def _project_scenario_records(
    private: Path, trace_references: dict[str, Any]
) -> bytes | None:
    scenario_path = private / "scenarios.json"
    if scenario_path.exists():
        scenario = _read_json(scenario_path)
        safe_steps = []
        for step in scenario["steps"]:
            if not isinstance(step, dict):
                continue
            step_id, outcome = step.get("step_id"), step.get("outcome")
            if not isinstance(step_id, str) or step_id not in STEP_IDS:
                continue
            if not isinstance(outcome, str) or outcome not in OUTCOMES:
                continue
            safe_fields = _public_observation(scenario["scenario_id"], step)
            evidence: list[str] = []
            cleanup_evidence: list[str] = []
            missing_evidence = True
            cleanup_missing_evidence = True
            for trace_key, transaction_key, destination in (
                ("trace", "transaction", "primary"),
                ("cleanup_trace", "cleanup_transaction", "cleanup"),
            ):
                entry = trace_references.get(step.get(trace_key))
                if not entry:
                    continue
                all_refs, capture_incomplete, source_events, source_frames = entry
                seqs = _verified_transaction_references(
                    step.get(transaction_key), source_events, source_frames
                )
                if seqs and all_refs:
                    capture_id = all_refs[0].split(":", 1)[0]
                    refs = [f"{capture_id}:{seq}" for seq in seqs]
                    if destination == "primary":
                        evidence = refs
                        missing_evidence = capture_incomplete
                    else:
                        cleanup_evidence = refs
                        cleanup_missing_evidence = capture_incomplete
            missing_evidence = missing_evidence or not evidence
            cleanup_missing_evidence = cleanup_missing_evidence or not cleanup_evidence
            observation_evidence: list[str] = []
            observation_incomplete = True
            observation_trace = step.get("trace") or step.get("last_trace")
            observation_entry = trace_references.get(observation_trace)
            if observation_entry:
                all_refs, capture_incomplete, source_events, _ = observation_entry
                capture_id = all_refs[0].split(":", 1)[0] if all_refs else None
                if capture_id:
                    observation_evidence = [
                        f"{capture_id}:{seq}"
                        for seq, event in source_events.items()
                        if event.get("event") == "route_observed"
                    ]
                observation_incomplete = (
                    capture_incomplete
                    or step.get("trace_complete") is False
                    or not observation_evidence
                )
            safe_steps.append(
                {
                    "step_id": step_id,
                    "outcome": outcome,
                    **safe_fields,
                    "evidence": evidence,
                    "missing_evidence": missing_evidence,
                    "cleanup_evidence": cleanup_evidence,
                    "cleanup_missing_evidence": cleanup_missing_evidence,
                    "observation_evidence": observation_evidence,
                    "missing_observation_evidence": observation_incomplete,
                    "physical_observation": step.get("physical_outcome")
                    if isinstance(step.get("physical_outcome"), str)
                    and step["physical_outcome"] in {"yes", "no", "unable_to_observe"}
                    else None,
                    "cleanup_physical_observation": step.get("cleanup_physical_outcome")
                    if isinstance(step.get("cleanup_physical_outcome"), str)
                    and step["cleanup_physical_outcome"]
                    in {"yes", "no", "unable_to_observe"}
                    else None,
                    "started_at_utc": _safe_utc(step.get("started_utc")),
                    "ended_at_utc": _safe_utc(step.get("ended_utc")),
                    "elapsed_seconds": step.get("elapsed_seconds")
                    if type(step.get("elapsed_seconds")) in (int, float)
                    and 0 <= step["elapsed_seconds"] <= 86_400
                    and math.isfinite(step["elapsed_seconds"])
                    else None,
                }
            )
        return (
            json.dumps(
                {
                    "schema_version": PUBLIC_SCHEMA,
                    "source_schema_version": 2,
                    "scenario_id": scenario["scenario_id"],
                    "qualification_status": "inconclusive",
                    "steps": safe_steps,
                },
                sort_keys=True,
                indent=2,
            )
            + "\n"
        ).encode()
    return None
