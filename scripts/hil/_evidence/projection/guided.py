"""Project guided tier acquisitions and their verified source artifacts."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from ...api import HAAPIError
from .artifacts import _public_tier_artifact
from .sources import _read_json, _regular
from ..schema.common import (
    OUTCOMES,
    PUBLIC_SCHEMA,
    TIER_STEP_IDS,
    _load_public_json,
)
from ...storage import load_scenario_checkpoint
from ...trace import _validate_trace_result


def _validate_tier_execution(tier_execution: dict[str, Any], raw_run_id: Any) -> None:
    if (
        tier_execution.get("schema_version") != 1
        or tier_execution.get("run_id") != raw_run_id
        or tier_execution.get("review_state") != "pending"
        or tier_execution.get("attained_tier") is not None
        or tier_execution.get("requested_tier") not in {"bronze", "silver", "gold"}
        or tier_execution.get("execution_tier", tier_execution.get("requested_tier"))
        not in {"bronze", "silver", "gold"}
        or not isinstance(tier_execution.get("steps"), list)
        or len(tier_execution["steps"]) > 32
    ):
        raise HAAPIError("Invalid private guided tier execution")


def _resolve_child_run(
    private: Path,
    run_dir: Path,
    raw_run_id: Any,
    tier_execution: dict[str, Any],
    step: dict[str, Any],
    earlier_steps: list[Any],
) -> tuple[str | None, dict[str, Any] | None]:
    evidence_run = step.get("evidence_run")
    if evidence_run is None:
        return None, None
    if not isinstance(evidence_run, str):
        raise HAAPIError("Invalid guided child run reference")
    try:
        child_private = (private / evidence_run).resolve(strict=True)
        child_private.relative_to(run_dir.parent.resolve())
        child_session = _read_json(child_private / "session.json")
        _, child_checkpoint = load_scenario_checkpoint(child_private)
    except (OSError, ValueError, HAAPIError) as exc:
        raise HAAPIError("Guided child run identity is unavailable") from exc
    directory_run_id = child_private.parent.name.removeprefix("tier_")
    expected_child_step_id = step["step_id"]
    shared_reconnect = (
        step["outcome"] == "shared_evidence"
        and step["step_id"] == "guarded_recovery"
        and any(
            isinstance(previous, dict)
            and previous.get("step_id") == "basic_reconnect"
            and previous.get("scenario_id") == step.get("scenario_id")
            and previous.get("outcome") == "pass"
            and previous.get("evidence_run") == evidence_run
            for previous in earlier_steps
        )
    )
    if shared_reconnect:
        expected_child_step_id = "basic_reconnect"
    invalid_shared_reconnect = (
        step["outcome"] == "shared_evidence"
        and step["step_id"] == "guarded_recovery"
        and not shared_reconnect
    )
    if (
        invalid_shared_reconnect
        or child_private.name != "private"
        or re.fullmatch(r"[a-f0-9]{16}", directory_run_id) is None
        or child_session.get("run_id") != directory_run_id
        or child_session.get("parent_tier_run_id") != raw_run_id
        or child_session.get("tier_step_id") != expected_child_step_id
        or child_session.get("requested_route") != tier_execution.get("requested_route")
        or child_session.get("device") != tier_execution.get("device")
        or child_checkpoint.get("schema_version") != 2
        or child_checkpoint.get("run_id") != directory_run_id
        or child_checkpoint.get("scenario_id") != step.get("scenario_id")
        or child_checkpoint.get("qualification_status") != "inconclusive"
        or not isinstance(child_checkpoint.get("steps"), list)
        or not child_checkpoint["steps"]
    ):
        raise HAAPIError("Guided child run identity failed validation")
    return directory_run_id, child_session


def _validate_guided_trace(
    evidence_path: Path,
    step: dict[str, Any],
    raw_run_id: Any,
    child_run_id: str | None,
    child_session: dict[str, Any] | None,
) -> tuple[dict[str, bytes], list[tuple[Path, str]]]:
    trace_meta = _read_json(evidence_path)
    expected_scenario_id = step.get("scenario_id")
    if child_run_id is None and expected_scenario_id is None:
        expected_scenario_id = trace_meta.get("scenario_id")
    expected_requested_route = (
        child_session.get("requested_route")
        if child_session is not None
        else trace_meta.get("requested_route")
    )
    if (
        trace_meta.get("scenario_id") != expected_scenario_id
        or trace_meta.get("requested_route") != expected_requested_route
    ):
        raise HAAPIError("Guided child trace scope failed validation")
    events_path = evidence_path.with_name("events.jsonl")
    frames_path = evidence_path.with_name("frames.jsonl")
    try:
        events_bytes = _regular(events_path)
        frames_bytes = _regular(frames_path)
        trace = {
            **trace_meta,
            "events": [
                _load_public_json(line) for line in events_bytes.splitlines() if line
            ],
            "frames": [
                _load_public_json(line) for line in frames_bytes.splitlines() if line
            ],
        }
        if not isinstance(expected_scenario_id, str) or not isinstance(
            expected_requested_route, str
        ):
            raise HAAPIError("Private HIL trace identity is incomplete")
        trace_capture_id = trace_meta.get("capture_id")
        if not isinstance(trace_capture_id, str):
            raise HAAPIError("Private HIL trace has no capture ID")
        _validate_trace_result(
            trace,
            run_id=child_run_id or raw_run_id,
            scenario_id=expected_scenario_id,
            capture_id=trace_capture_id,
            requested_route=expected_requested_route,
            expected_version=trace_meta.get("schema_version"),
            expected_scope=trace_meta.get("capture_scope", "runtime_entry"),
        )
    except (OSError, HAAPIError, TypeError, ValueError, KeyError) as exc:
        raise HAAPIError("Guided child GATT trace failed validation") from exc
    siblings = []
    for sibling_path, sibling_bytes in (
        (events_path, events_bytes),
        (frames_path, frames_bytes),
    ):
        siblings.append((sibling_path, hashlib.sha256(sibling_bytes).hexdigest()))
    return {"events.jsonl": events_bytes, "frames.jsonl": frames_bytes}, siblings


def _machine_evidence_sources(
    private: Path, run_dir: Path, machine_evidence: Any
) -> list[tuple[Path, str | None]]:
    if not isinstance(machine_evidence, list) or len(machine_evidence) > 32:
        raise HAAPIError("Invalid guided tier evidence list")
    pending_sources: list[tuple[Path, str | None]] = []
    for item in machine_evidence:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise HAAPIError("Invalid guided tier evidence reference")
        try:
            evidence_path = (private / item["path"]).resolve(strict=True)
            evidence_path.relative_to(run_dir.parent.resolve())
        except (OSError, ValueError) as exc:
            raise HAAPIError("Guided tier evidence is unavailable") from exc
        expected_digest = item.get("sha256")
        if (
            not isinstance(expected_digest, str)
            or re.fullmatch(r"[a-f0-9]{64}", expected_digest) is None
        ):
            raise HAAPIError("Invalid guided tier evidence digest")
        pending_sources.append((evidence_path, expected_digest))
    return pending_sources


def _append_action_trace_sources(
    private: Path,
    run_dir: Path,
    evidence_path: Path,
    evidence_bytes: bytes,
    pending_sources: list[tuple[Path, str | None]],
) -> None:
    if not evidence_path.name.startswith("tier-") or not evidence_path.name.endswith(
        ".json"
    ):
        return
    private_value = _load_public_json(evidence_bytes)
    for action in private_value.get("actions", []):
        if not isinstance(action, dict):
            continue
        for trace_item in action.get("trace_evidence", []):
            if (
                not isinstance(trace_item, dict)
                or not isinstance(trace_item.get("path"), str)
                or not isinstance(trace_item.get("sha256"), str)
            ):
                raise HAAPIError("Invalid guided trace evidence reference")
            try:
                trace_source = (private / trace_item["path"]).resolve(strict=True)
                trace_source.relative_to(run_dir.parent.resolve())
            except (OSError, ValueError) as exc:
                raise HAAPIError("Guided tier evidence is unavailable") from exc
            pending_sources.append((trace_source, trace_item["sha256"]))


def _step_review_fields(step: dict[str, Any]) -> dict[str, Any]:
    fields = {}
    authorization_context = step.get("authorization_context")
    authorization_source = step.get("authorization_context_source")
    expected_source = (
        {
            "production": "runtime_production_authorized",
            "experimental_hil": "experimental_hil_grant",
        }.get(authorization_context)
        if isinstance(authorization_context, str)
        else None
    )
    authorized_steps = {
        "ac_output_cycle",
        "dc_output_cycle",
        "light_output_cycle",
        "eco_mode_reversal",
        "work_mode_reversal",
        "eco_timeout_reversal",
        "car_charger_reversal",
    }
    if authorization_context is not None:
        if (
            authorization_source != expected_source
            or step["step_id"] not in authorized_steps
        ):
            raise HAAPIError("Invalid guided step authorization provenance")
        fields["authorization_context"] = authorization_context
        fields["authorization_context_source"] = authorization_source
    elif authorization_source is not None:
        raise HAAPIError("Invalid guided step authorization provenance")
    if step.get("human_review") in {"pending", "reviewed"}:
        fields["human_review"] = step["human_review"]
    exclusion_reason = (
        "optional control is safely disabled; pending explicit reviewed exclusion"
    )
    exclusion_proof = {
        "runtime_option_enabled": False,
        "normal_control_available": False,
    }
    if (
        step["step_id"] == "car_charger_reversal"
        and step["outcome"] == "pending_review"
        and step.get("reason") == exclusion_reason
        and step.get("safe_disable_proof") == exclusion_proof
    ):
        fields["reason"] = exclusion_reason
        fields["safe_disable_proof"] = exclusion_proof
    return fields


def _project_guided_tier_execution(
    private: Path, run_dir: Path, raw_run_id: Any
) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    tier_execution_path = private / "tier-execution.json"
    if tier_execution_path.exists():
        tier_execution = _read_json(tier_execution_path)
        _validate_tier_execution(tier_execution, raw_run_id)
        public_steps = []
        public_artifacts = []
        seen_step_ids: set[str] = set()
        for step_index, step in enumerate(tier_execution["steps"]):
            if (
                not isinstance(step, dict)
                or not isinstance(step.get("step_id"), str)
                or step["step_id"] not in TIER_STEP_IDS
                or not isinstance(step.get("outcome"), str)
                or step.get("outcome")
                not in OUTCOMES | {"blocked", "pending_review", "shared_evidence"}
            ):
                raise HAAPIError("Invalid private guided tier step")
            if step["step_id"] in seen_step_ids:
                raise HAAPIError("Duplicate private guided tier step")
            seen_step_ids.add(step["step_id"])
            evidence_hashes = []
            evidence_refs: list[dict[str, str]] = []
            seen_sources: set[Path] = set()
            child_run_id, child_session = _resolve_child_run(
                private,
                run_dir,
                raw_run_id,
                tier_execution,
                step,
                tier_execution["steps"][:step_index],
            )
            pending_sources = _machine_evidence_sources(
                private, run_dir, step.get("machine_evidence", [])
            )
            trace_files: dict[str, bytes] | None = None
            cursor = 0
            while cursor < len(pending_sources):
                evidence_path, expected_digest = pending_sources[cursor]
                cursor += 1
                if evidence_path in seen_sources:
                    continue
                seen_sources.add(evidence_path)
                try:
                    evidence_bytes = _regular(evidence_path)
                except OSError as exc:
                    raise HAAPIError("Guided tier evidence is unavailable") from exc
                digest = hashlib.sha256(evidence_bytes).hexdigest()
                if digest != expected_digest:
                    raise HAAPIError("Guided tier evidence digest mismatch")
                evidence_hashes.append(digest)
                if evidence_path.name == "trace.json":
                    trace_files, siblings = _validate_guided_trace(
                        evidence_path,
                        step,
                        raw_run_id,
                        child_run_id,
                        child_session,
                    )
                    for sibling_path, sibling_digest in siblings:
                        evidence_hashes.append(sibling_digest)
                        if sibling_path not in seen_sources:
                            pending_sources.append((sibling_path, sibling_digest))
                projected = _public_tier_artifact(
                    evidence_path.name,
                    evidence_bytes,
                    trace_files=trace_files
                    if evidence_path.name == "trace.json"
                    else None,
                )
                artifact_id = (
                    f"step-{step_index + 1:02d}-evidence-{len(evidence_refs) + 1:02d}"
                )
                public_artifacts.append(
                    {
                        "artifact_id": artifact_id,
                        "source_sha256": digest,
                        "content": projected,
                    }
                )
                evidence_refs.append(
                    {
                        "artifact_id": artifact_id,
                        "source_sha256": digest,
                    }
                )
                _append_action_trace_sources(
                    private,
                    run_dir,
                    evidence_path,
                    evidence_bytes,
                    pending_sources,
                )
            public_step = {
                "step_id": step["step_id"],
                "outcome": step["outcome"],
                "machine_evidence_sha256": sorted(set(evidence_hashes)),
                "machine_evidence": evidence_refs,
            }
            public_step.update(_step_review_fields(step))
            public_steps.append(public_step)
        files["tier-artifacts.json"] = (
            json.dumps(
                {"schema_version": PUBLIC_SCHEMA, "artifacts": public_artifacts},
                sort_keys=True,
                indent=2,
            )
            + "\n"
        ).encode()
        public_execution = {
            "schema_version": PUBLIC_SCHEMA,
            "requested_tier": tier_execution["requested_tier"],
            "attained_tier": None,
            "review_state": "pending",
            "qualification_status": "inconclusive",
            "steps": public_steps,
        }
        execution_tier = tier_execution.get(
            "execution_tier", tier_execution["requested_tier"]
        )
        if execution_tier != tier_execution["requested_tier"]:
            public_execution["execution_tier"] = execution_tier
        files["tier-execution.json"] = (
            json.dumps(
                public_execution,
                sort_keys=True,
                indent=2,
            )
            + "\n"
        ).encode()
    return files
