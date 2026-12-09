"""Project private tier artifacts and sanitized frame state summaries."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any

from ...api import HAAPIError
from ..contract_proofs import _safe_utc
from .observation import _public_observation
from ..schema.common import (
    EVENT_NAMES,
    OUTCOMES,
    REQUESTED_ROUTES,
    SCENARIO_IDS,
    STEP_IDS,
    TIER_STEP_IDS,
    _load_public_json,
)


def _action_indices_are_consecutive(change: Any, restore: Any) -> bool:
    return (
        type(change) is int
        and type(restore) is int
        and isinstance(change, int)
        and isinstance(restore, int)
        and restore == change + 1
    )


def _xor_bytes(frame: bytes) -> int:
    checksum = 0
    for value in frame:
        checksum ^= value
    return checksum


def _public_output_states(frame: bytes) -> dict[str, bool] | None:
    """Expose decoded output targets from a checksummed private TX frame."""
    if (
        len(frame) != 9
        or frame[:6] != bytes.fromhex("a56500b10101")
        or frame[6] != 0
        or frame[7] & ~0x23
        or _xor_bytes(frame) != 0
    ):
        return None
    flags = frame[7]
    return {
        "ac_output": bool(flags & 0x02),
        "dc_output": bool(flags & 0x01),
        "light_output": bool(flags & 0x20),
    }


def _public_setting_states(frame: bytes) -> dict[str, Any] | None:
    """Expose only decoded setting targets from a checksummed private TX frame."""
    if (
        len(frame) != 10
        or frame[:6] != bytes.fromhex("a56500b10102")
        or frame[6] != 2
        or (frame[7] & 0x06) >> 1 not in {0, 1, 2}
        or frame[8] not in {1, 2, 4, 6}
        or _xor_bytes(frame) != 0
    ):
        return None
    return {
        "eco_mode": bool(frame[7] & 0x01),
        "work_mode": (frame[7] & 0x06) >> 1,
        "car_charger": bool(frame[7] & 0x10),
        "eco_timeout": frame[8],
    }


def _project_trace_metadata(
    content: bytes, trace_files: dict[str, bytes] | None
) -> dict[str, Any]:
    """Project safe trace metadata and optional event/frame rows."""
    value = _load_public_json(content)
    route = value.get("observed_route")
    requested_route = value.get("requested_route")
    projected = {
        "kind": "gatt_trace_metadata",
        "schema_version": value.get("schema_version")
        if type(value.get("schema_version")) is int
        else None,
        "scenario_id": value.get("scenario_id")
        if value.get("scenario_id") in SCENARIO_IDS
        else None,
        "requested_route": requested_route
        if requested_route in REQUESTED_ROUTES
        else "auto",
        "observed_route": route
        if route in {"local_adapter", "active_proxy", "unverified", "mixed"}
        else "unverified",
        "complete": value.get("complete") is True,
        "event_count": value.get("event_count")
        if type(value.get("event_count")) is int
        and 0 <= value["event_count"] <= 1_000_000
        else 0,
        "frame_count": value.get("frame_count")
        if type(value.get("frame_count")) is int
        and 0 <= value["frame_count"] <= 1_000_000
        else 0,
        "dropped_events": value.get("dropped_events")
        if type(value.get("dropped_events")) is int
        and 0 <= value["dropped_events"] <= 1_000_000
        else 0,
        "dropped_frames": value.get("dropped_frames")
        if type(value.get("dropped_frames")) is int
        and 0 <= value["dropped_frames"] <= 1_000_000
        else 0,
    }
    if trace_files is not None:
        event_content = _public_tier_artifact(
            "events.jsonl", trace_files["events.jsonl"]
        )
        frame_content = _public_tier_artifact(
            "frames.jsonl", trace_files["frames.jsonl"]
        )
        projected.update(
            events_sha256=hashlib.sha256(trace_files["events.jsonl"]).hexdigest(),
            frames_sha256=hashlib.sha256(trace_files["frames.jsonl"]).hexdigest(),
            events=event_content["rows"],
            frames=frame_content["rows"],
        )
    return projected


def _project_event_artifact(content: bytes) -> dict[str, Any]:
    """Project the allowlisted event fields."""
    rows = []
    for raw in content.splitlines():
        if not raw:
            continue
        row = _load_public_json(raw)
        event = row.get("event")
        if event not in EVENT_NAMES:
            continue
        projected = {
            "seq": row.get("seq"),
            "event": event,
            "utc": _safe_utc(row.get("utc")),
            "elapsed_ms": row.get("elapsed_ms")
            if type(row.get("elapsed_ms")) in (int, float)
            and math.isfinite(row["elapsed_ms"])
            and 0 <= row["elapsed_ms"] <= 86_400_000
            else None,
            "session_generation": row.get("session_generation")
            if type(row.get("session_generation")) is int
            and 1 <= row["session_generation"] <= 1_000_000
            else None,
            "observed_route": row.get("observed_route")
            if row.get("observed_route")
            in {"local_adapter", "active_proxy", "unverified"}
            else "unverified",
        }
        transaction_id = row.get("transaction_id")
        if isinstance(transaction_id, str) and transaction_id:
            projected["transaction_sha256"] = hashlib.sha256(
                transaction_id.encode("utf-8")
            ).hexdigest()
        kind = row.get("transaction_kind")
        if kind in {"output", "settings"}:
            projected["transaction_kind"] = kind
        if row.get("reason") == "matching_validated_telemetry":
            projected["transaction_reason"] = row["reason"]
        packet_types = row.get("decoded_packet_types")
        if isinstance(packet_types, list) and all(
            item in {"StatusData", "SettingsData", "DeviceNameData"}
            for item in packet_types
        ):
            projected["decoded_packet_types"] = sorted(set(packet_types))
        measurement = row.get("status_measurement")
        if isinstance(measurement, dict):
            projected["status_measurement"] = dict(measurement)
        rows.append(projected)
    return {"kind": "gatt_events", "rows": rows}


def _project_frame_artifact(content: bytes) -> dict[str, Any]:
    """Project sanitized frame metadata and hashes."""
    rows = []
    for raw in content.splitlines():
        if not raw:
            continue
        row = _load_public_json(raw)
        if row.get("event") not in EVENT_NAMES:
            continue
        projected = {
            "seq": row.get("seq"),
            "event": row.get("event"),
            "direction": row.get("direction")
            if row.get("direction") in {"rx", "tx"}
            else "rx",
            "command_type": row.get("command_type")
            if row.get("command_type")
            in {
                "status_request",
                "output_control",
                "settings_control",
                "unknown",
            }
            else "unknown",
            "frame_validation": row.get("frame_validation")
            if row.get("frame_validation") in {"validated_tx", "unvalidated_chunk"}
            else "unvalidated_chunk",
            "session_generation": row.get("session_generation")
            if type(row.get("session_generation")) is int
            and 1 <= row["session_generation"] <= 1_000_000
            else None,
            "payload_omitted": True,
        }
        encoded = row.get("hex")
        if (
            isinstance(encoded, str)
            and len(encoded) % 2 == 0
            and re.fullmatch(r"[0-9a-f]*", encoded) is not None
        ):
            frame = bytes.fromhex(encoded)
            projected["frame_sha256"] = hashlib.sha256(frame).hexdigest()
            output_states = _public_output_states(frame)
            setting_states = _public_setting_states(frame)
            if output_states is not None:
                projected["output_states"] = output_states
            if setting_states is not None:
                projected["setting_states"] = setting_states
        transaction_id = row.get("transaction_id")
        if isinstance(transaction_id, str) and transaction_id:
            projected["transaction_sha256"] = hashlib.sha256(
                transaction_id.encode("utf-8")
            ).hexdigest()
        rows.append(projected)
    return {"kind": "gatt_frames", "rows": rows}


def _project_checkpoint_artifact(content: bytes) -> dict[str, Any]:
    """Project a verified guided child checkpoint."""
    value = _load_public_json(content)
    steps = value.get("steps")
    if not isinstance(steps, list) or len(steps) > 128:
        raise HAAPIError("Invalid guided child checkpoint")
    safe_steps = []
    for step in steps:
        if (
            not isinstance(step, dict)
            or step.get("step_id") not in STEP_IDS
            or step.get("outcome") not in OUTCOMES
        ):
            raise HAAPIError("Invalid guided child checkpoint step")
        safe_steps.append(
            {
                "step_id": step["step_id"],
                "outcome": step["outcome"],
                "observation": _public_observation(value.get("scenario_id", ""), step),
            }
        )
    scenario_id = value.get("scenario_id")
    return {
        "kind": "scenario_checkpoint",
        "scenario_id": scenario_id if scenario_id in SCENARIO_IDS else None,
        "qualification_status": "inconclusive",
        "steps": safe_steps,
    }


def _project_step_states(
    value: dict[str, Any], step_id: str, safe: dict[str, Any]
) -> None:
    setting_types = {
        "eco_mode_reversal": bool,
        "car_charger_reversal": bool,
        "work_mode_reversal": int,
        "eco_timeout_reversal": int,
    }
    state_keys = ("initial_state", "target_state", "restored_state", "readback_state")
    for key in state_keys:
        state = value.get(key)
        if isinstance(state, str) and state in {"on", "off"}:
            safe[key] = state
        elif step_id in setting_types and type(state) is setting_types[step_id]:
            valid = (
                state in {True, False}
                if setting_types[step_id] is bool
                else state
                in ({0, 1, 2} if step_id == "work_mode_reversal" else {1, 2, 4, 6})
            )
            if valid:
                safe[key] = state
    outcomes = {"correct", "incorrect", "unable_to_observe"}
    for key in ("physical_change_outcome", "physical_restore_outcome"):
        if value.get(key) in outcomes:
            safe[key] = value[key]


def _project_output_cycles(
    value: dict[str, Any], step_id: str, safe: dict[str, Any]
) -> None:
    cycle_steps = {"ac_output_cycle", "dc_output_cycle", "light_output_cycle"}
    if step_id not in cycle_steps:
        return
    output_cycles = value.get("output_cycles")
    if isinstance(output_cycles, list) and len(output_cycles) == 2:
        safe_cycles = []
        for cycle in output_cycles:
            if not isinstance(cycle, dict) or set(cycle) != {
                "initial_state",
                "target_state",
                "change_action_index",
                "restore_action_index",
                "physical_change_outcome",
                "physical_restore_outcome",
            }:
                raise HAAPIError("Invalid guided output cycle evidence")
            if (
                cycle.get("initial_state") not in {"on", "off"}
                or cycle.get("target_state") not in {"on", "off"}
                or cycle["initial_state"] == cycle["target_state"]
                or not _action_indices_are_consecutive(
                    cycle.get("change_action_index"),
                    cycle.get("restore_action_index"),
                )
                or cycle.get("physical_change_outcome")
                not in {"correct", "incorrect", "unable_to_observe"}
                or cycle.get("physical_restore_outcome")
                not in {"correct", "incorrect", "unable_to_observe"}
            ):
                raise HAAPIError("Invalid guided output cycle evidence")
            safe_cycles.append(dict(cycle))
        safe["output_cycles"] = safe_cycles
    if type(value.get("final_restore_action_index")) is int:
        safe["final_restore_action_index"] = value["final_restore_action_index"]
    if value.get("final_restore_outcome") in {
        "correct",
        "incorrect",
        "unable_to_observe",
    }:
        safe["final_restore_outcome"] = value["final_restore_outcome"]


def _project_trace_digests(action: dict[str, Any]) -> list[str]:
    digests = []
    for artifact in action.get("trace_evidence", []):
        if not isinstance(artifact, dict):
            raise HAAPIError("Invalid guided trace evidence reference")
        digest = artifact.get("sha256")
        if not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None:
            raise HAAPIError("Invalid guided trace evidence digest")
        digests.append(digest)
    return sorted(set(digests))


def _project_transaction(transaction: Any) -> dict[str, Any] | None:
    if not isinstance(transaction, dict):
        return None
    kind = transaction.get("kind")
    generation = transaction.get("session_generation")
    if kind not in {"output", "settings"} or type(generation) is not int:
        return None
    safe = {"kind": kind, "session_generation": generation}
    transaction_id = transaction.get("transaction_id")
    sequence_keys = ("write_seq", "submitted_seq", "confirmed_seq")
    sequences = [transaction.get(key) for key in sequence_keys]
    write_seq, submitted_seq, confirmed_seq = sequences
    if (
        isinstance(transaction_id, str)
        and transaction_id
        and all(type(value) is int and value > 0 for value in sequences)
        and type(write_seq) is int
        and type(submitted_seq) is int
        and type(confirmed_seq) is int
        and write_seq < submitted_seq < confirmed_seq
    ):
        safe.update(
            transaction_sha256=hashlib.sha256(
                transaction_id.encode("utf-8")
            ).hexdigest(),
            **dict(zip(sequence_keys, sequences, strict=True)),
        )
    return safe


def _project_action(action: Any) -> dict[str, Any]:
    if not isinstance(action, dict):
        raise HAAPIError("Invalid guided step action evidence")
    projected = {
        key: action[key]
        for key in (
            "outcome",
            "confirmed",
            "trace_valid",
            "trace_complete",
            "backend_failed",
        )
        if (key == "outcome" and action.get(key) in {"confirmed", "inconclusive"})
        or (key != "outcome" and type(action.get(key)) is bool)
    }
    for key in ("route", "trace_route"):
        if action.get(key) in {"local_adapter", "active_proxy", "unverified"}:
            projected[key] = action[key]
    generation = action.get("session_generation")
    if type(generation) is int and 1 <= generation <= 1_000_000:
        projected["session_generation"] = generation
    transaction = _project_transaction(action.get("transaction"))
    if transaction is not None:
        projected["transaction"] = transaction
    trace_digests = _project_trace_digests(action)
    if trace_digests:
        projected["trace_evidence_sha256"] = trace_digests
    return projected


def _project_actions(value: dict[str, Any]) -> list[dict[str, Any]]:
    actions = value.get("actions", [])
    if not isinstance(actions, list) or len(actions) > 4:
        raise HAAPIError("Invalid guided step action evidence")
    return [_project_action(action) for action in actions]


def _project_tier_step_artifact(name: str, content: bytes) -> dict[str, Any]:
    """Project allowlisted state from one guided tier step artifact."""
    if not name.startswith("tier-") or not name.endswith(".json"):
        raise HAAPIError("Unsupported guided evidence artifact")
    value = _load_public_json(content)
    step_id = value.get("step_id")
    if step_id not in TIER_STEP_IDS:
        raise HAAPIError("Invalid guided evidence step")
    safe: dict[str, Any] = {
        "kind": "guided_step_evidence",
        "step_id": step_id,
        "outcome": value.get("outcome")
        if value.get("outcome") in OUTCOMES | {"blocked"}
        else "inconclusive",
    }
    _project_step_states(value, step_id, safe)
    _project_output_cycles(value, step_id, safe)
    safe["actions"] = _project_actions(value)
    return safe


def _public_tier_artifact(
    name: str,
    content: bytes,
    *,
    trace_files: dict[str, bytes] | None = None,
) -> dict[str, Any]:
    """Project one verified private guided artifact without paths or run IDs."""
    if name == "trace.json":
        return _project_trace_metadata(content, trace_files)
    if name == "events.jsonl":
        return _project_event_artifact(content)
    if name == "frames.jsonl":
        return _project_frame_artifact(content)
    if name == "checkpoint.json":
        return _project_checkpoint_artifact(content)
    return _project_tier_step_artifact(name, content)
