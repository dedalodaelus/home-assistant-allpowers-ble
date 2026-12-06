"""Strict validation for public guided tier artifacts."""

from __future__ import annotations

import math
import re
from typing import Any

from ..contract_proofs import _safe_utc
from .common import (
    EVENT_NAMES,
    OUTCOMES,
    REQUESTED_ROUTES,
    SCENARIO_IDS,
    STEP_IDS,
    TIER_STEP_IDS,
    _valid_status_measurement,
)
from .observations import _valid_public_observation
from .steps import _valid_guided_state, _valid_public_transaction


def _action_indices_are_consecutive(change: Any, restore: Any) -> bool:
    return (
        type(change) is int
        and type(restore) is int
        and isinstance(change, int)
        and isinstance(restore, int)
        and restore == change + 1
    )


def _valid_public_tier_artifact(value: dict[str, Any]) -> bool:
    """Enforce the public artifact allowlist again when importing a ZIP."""
    kind = value.get("kind")
    if kind == "gatt_trace_metadata":
        base_keys = {
            "kind",
            "schema_version",
            "scenario_id",
            "requested_route",
            "observed_route",
            "complete",
            "event_count",
            "frame_count",
            "dropped_events",
            "dropped_frames",
        }
        bundle_keys = {
            "events_sha256",
            "frames_sha256",
            "events",
            "frames",
        }
        bundled_trace = set(value) == base_keys | bundle_keys
        return bool(
            frozenset(value)
            in {frozenset(base_keys), frozenset(base_keys | bundle_keys)}
            and value.get("schema_version") in {1, 2}
            and value.get("scenario_id") in SCENARIO_IDS | {None}
            and value.get("requested_route") in REQUESTED_ROUTES
            and value.get("observed_route")
            in {"local_adapter", "active_proxy", "unverified", "mixed"}
            and type(value.get("complete")) is bool
            and all(
                type(value.get(key)) is int and 0 <= value[key] <= 1_000_000
                for key in (
                    "event_count",
                    "frame_count",
                    "dropped_events",
                    "dropped_frames",
                )
            )
            and (
                not bundled_trace
                or all(
                    isinstance(value.get(key), str)
                    and re.fullmatch(r"[a-f0-9]{64}", value[key]) is not None
                    for key in ("events_sha256", "frames_sha256")
                )
                and isinstance(value.get("events"), list)
                and isinstance(value.get("frames"), list)
                and _valid_public_tier_artifact(
                    {"kind": "gatt_events", "rows": value["events"]}
                )
                and _valid_public_tier_artifact(
                    {"kind": "gatt_frames", "rows": value["frames"]}
                )
            )
        )
    if kind == "gatt_events":
        rows = value.get("rows")
        if (
            set(value) != {"kind", "rows"}
            or not isinstance(rows, list)
            or len(rows) > 100_000
        ):
            return False
        for row in rows:
            if not isinstance(row, dict) or set(row) - {
                "seq",
                "event",
                "utc",
                "elapsed_ms",
                "session_generation",
                "observed_route",
                "transaction_kind",
                "transaction_sha256",
                "transaction_reason",
                "decoded_packet_types",
                "status_measurement",
            }:
                return False
            if (
                type(row.get("seq")) is not int
                or row["seq"] < 1
                or row.get("event") not in EVENT_NAMES
                or row.get("utc") is not None
                and _safe_utc(row["utc"]) != row["utc"]
                or row.get("elapsed_ms") is not None
                and (
                    type(row["elapsed_ms"]) not in (int, float)
                    or not math.isfinite(row["elapsed_ms"])
                    or not 0 <= row["elapsed_ms"] <= 86_400_000
                )
                or row.get("session_generation") is not None
                and (
                    type(row["session_generation"]) is not int
                    or not 1 <= row["session_generation"] <= 1_000_000
                )
                or row.get("observed_route")
                not in {"local_adapter", "active_proxy", "unverified"}
                or row.get("transaction_kind") not in {None, "output", "settings"}
                or "transaction_sha256" in row
                and (
                    not isinstance(row["transaction_sha256"], str)
                    or re.fullmatch(r"[a-f0-9]{64}", row["transaction_sha256"]) is None
                )
                or "transaction_reason" in row
                and row["transaction_reason"] != "matching_validated_telemetry"
                or row.get("decoded_packet_types") is not None
                and (
                    not isinstance(row["decoded_packet_types"], list)
                    or len(row["decoded_packet_types"]) > 8
                    or any(
                        item not in {"StatusData", "SettingsData", "DeviceNameData"}
                        for item in row["decoded_packet_types"]
                    )
                )
                or row.get("status_measurement") is not None
                and (
                    row.get("event") != "notification_decoded"
                    or not _valid_status_measurement(row["status_measurement"])
                )
            ):
                return False
        return True
    if kind == "gatt_frames":
        rows = value.get("rows")
        if (
            set(value) != {"kind", "rows"}
            or not isinstance(rows, list)
            or len(rows) > 100_000
        ):
            return False
        return all(
            isinstance(row, dict)
            and {
                "seq",
                "event",
                "direction",
                "command_type",
                "frame_validation",
                "session_generation",
                "payload_omitted",
            }.issubset(row)
            and set(row)
            <= {
                "seq",
                "event",
                "direction",
                "command_type",
                "frame_validation",
                "session_generation",
                "payload_omitted",
                "frame_sha256",
                "transaction_sha256",
                "output_states",
                "setting_states",
            }
            and type(row.get("seq")) is int
            and row["seq"] >= 1
            and row.get("event") in EVENT_NAMES
            and row.get("direction") in {"rx", "tx"}
            and row.get("command_type")
            in {"status_request", "output_control", "settings_control", "unknown"}
            and row.get("frame_validation") in {"validated_tx", "unvalidated_chunk"}
            and (
                row.get("session_generation") is None
                or type(row["session_generation"]) is int
                and 1 <= row["session_generation"] <= 1_000_000
            )
            and row.get("payload_omitted") is True
            and (
                "frame_sha256" not in row
                or isinstance(row["frame_sha256"], str)
                and re.fullmatch(r"[a-f0-9]{64}", row["frame_sha256"]) is not None
            )
            and (
                "transaction_sha256" not in row
                or isinstance(row["transaction_sha256"], str)
                and re.fullmatch(r"[a-f0-9]{64}", row["transaction_sha256"]) is not None
            )
            and (
                "output_states" not in row
                or isinstance(row["output_states"], dict)
                and set(row["output_states"])
                == {"ac_output", "dc_output", "light_output"}
                and all(type(state) is bool for state in row["output_states"].values())
                and row.get("command_type") == "output_control"
                and row.get("direction") == "tx"
                and row.get("frame_validation") == "validated_tx"
                and "frame_sha256" in row
            )
            and (
                "setting_states" not in row
                or isinstance(row["setting_states"], dict)
                and set(row["setting_states"])
                == {"eco_mode", "work_mode", "car_charger", "eco_timeout"}
                and type(row["setting_states"].get("eco_mode")) is bool
                and row["setting_states"].get("work_mode") in {0, 1, 2}
                and type(row["setting_states"].get("car_charger")) is bool
                and row["setting_states"].get("eco_timeout") in {1, 2, 4, 6}
                and row.get("command_type") == "settings_control"
                and row.get("direction") == "tx"
                and row.get("frame_validation") == "validated_tx"
                and "frame_sha256" in row
            )
            for row in rows
        )
    if kind == "scenario_checkpoint":
        steps = value.get("steps")
        if (
            set(value) != {"kind", "scenario_id", "qualification_status", "steps"}
            or value.get("scenario_id") not in SCENARIO_IDS | {None}
            or value.get("qualification_status") != "inconclusive"
            or not isinstance(steps, list)
            or len(steps) > 128
        ):
            return False
        return all(
            isinstance(step, dict)
            and set(step) == {"step_id", "outcome", "observation"}
            and step.get("step_id") in STEP_IDS
            and step.get("outcome") in OUTCOMES
            and _valid_public_observation(step.get("observation"))
            for step in steps
        )
    if kind == "guided_step_evidence":
        allowed = {
            "kind",
            "step_id",
            "outcome",
            "initial_state",
            "target_state",
            "restored_state",
            "readback_state",
            "physical_change_outcome",
            "physical_restore_outcome",
            "output_cycles",
            "final_restore_action_index",
            "final_restore_outcome",
            "actions",
        }
        actions = value.get("actions")
        if (
            set(value) - allowed
            or not {"kind", "step_id", "outcome", "actions"}.issubset(value)
            or value.get("step_id") not in TIER_STEP_IDS
            or value.get("outcome") not in OUTCOMES | {"blocked"}
            or any(
                not _valid_guided_state(value.get("step_id"), value.get(key))
                for key in (
                    "initial_state",
                    "target_state",
                    "restored_state",
                    "readback_state",
                )
                if key in value
            )
            or any(
                value.get(key) not in {"correct", "incorrect", "unable_to_observe"}
                for key in ("physical_change_outcome", "physical_restore_outcome")
                if key in value
            )
            or not isinstance(actions, list)
            or len(actions) > 4
            or "output_cycles" in value
            and (
                value.get("step_id")
                not in {"ac_output_cycle", "dc_output_cycle", "light_output_cycle"}
                or not isinstance(value.get("output_cycles"), list)
                or len(value["output_cycles"]) != 2
                or any(
                    not isinstance(cycle, dict)
                    or set(cycle)
                    != {
                        "initial_state",
                        "target_state",
                        "change_action_index",
                        "restore_action_index",
                        "physical_change_outcome",
                        "physical_restore_outcome",
                    }
                    or cycle.get("initial_state") not in {"on", "off"}
                    or cycle.get("target_state") not in {"on", "off"}
                    or cycle.get("initial_state") == cycle.get("target_state")
                    or not _action_indices_are_consecutive(
                        cycle.get("change_action_index"),
                        cycle.get("restore_action_index"),
                    )
                    or cycle.get("physical_change_outcome")
                    not in {"correct", "incorrect", "unable_to_observe"}
                    or cycle.get("physical_restore_outcome")
                    not in {"correct", "incorrect", "unable_to_observe"}
                    for cycle in value["output_cycles"]
                )
            )
            or "final_restore_action_index" in value
            and (
                value.get("step_id")
                not in {"ac_output_cycle", "dc_output_cycle", "light_output_cycle"}
                or type(value.get("final_restore_action_index")) is not int
                or value.get("final_restore_action_index") != 3
                or value.get("final_restore_outcome")
                not in {"correct", "incorrect", "unable_to_observe"}
            )
        ):
            return False
        action_fields = {
            "outcome",
            "confirmed",
            "trace_valid",
            "trace_complete",
            "backend_failed",
            "route",
            "trace_route",
            "session_generation",
            "transaction",
            "trace_evidence_sha256",
        }
        for action in actions:
            if (
                not isinstance(action, dict)
                or set(action) - action_fields
                or action.get("outcome") not in {"confirmed", "inconclusive"}
                or any(
                    type(action[key]) is not bool
                    for key in action
                    if key
                    in {"confirmed", "trace_valid", "trace_complete", "backend_failed"}
                )
                or any(
                    action.get(key)
                    not in {"local_adapter", "active_proxy", "unverified"}
                    for key in ("route", "trace_route")
                    if key in action
                )
                or action.get("session_generation") is not None
                and (
                    type(action["session_generation"]) is not int
                    or not 1 <= action["session_generation"] <= 1_000_000
                )
                or action.get("transaction") is not None
                and not _valid_public_transaction(action["transaction"])
                or action.get("trace_evidence_sha256") is not None
                and (
                    not isinstance(action["trace_evidence_sha256"], list)
                    or len(action["trace_evidence_sha256"]) > 3
                    or any(
                        not isinstance(digest, str)
                        or re.fullmatch(r"[a-f0-9]{64}", digest) is None
                        for digest in action["trace_evidence_sha256"]
                    )
                )
            ):
                return False
        return True
    return False
