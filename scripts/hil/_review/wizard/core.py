"""Shared trace and confirmation checks for imported HIL review flows."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from ...interaction import prompt_text

_FEATURE_STEPS = {
    "ac_output_cycle": "ac_output",
    "dc_output_cycle": "dc_output",
    "light_output_cycle": "light_output",
    "eco_mode_reversal": "eco_mode",
    "work_mode_reversal": "work_mode",
    "eco_timeout_reversal": "eco_timeout",
    "car_charger_reversal": "car_charger",
}


def _confirm(message: str) -> bool:
    """Ask a closed yes/no question with a safe no default."""
    return (
        prompt_text(message, choices=("yes", "no"), default="no").strip().lower()
        == "yes"
    )


def _trace_operation_reference(
    action: dict[str, Any],
    traces_by_digest: Mapping[str, Any],
    *,
    feature: str,
    state: Any,
    route: str,
    action_index: int | None = None,
    action_stage: str | None = None,
    step_id: str | None = None,
) -> dict[str, Any] | None:
    """Find a validated TX and matching transaction events in the action's trace."""
    state_key = (
        "output_states"
        if feature in {"ac_output", "dc_output", "light_output"}
        else "setting_states"
    )
    expected_state = state == "on" if state in {"on", "off"} else state
    generation = action.get("session_generation")
    transaction = action.get("transaction")
    if not isinstance(transaction, dict):
        return None
    transaction_sha256 = transaction.get("transaction_sha256")
    write_seq, submitted_seq, confirmed_seq = (
        transaction.get("write_seq"),
        transaction.get("submitted_seq"),
        transaction.get("confirmed_seq"),
    )
    transaction_kind = "output" if state_key == "output_states" else "settings"
    if not all(
        type(seq) is int and seq >= 1
        for seq in (write_seq, submitted_seq, confirmed_seq)
    ):
        return None
    if (
        transaction.get("kind") != transaction_kind
        or transaction.get("session_generation") != generation
        or not isinstance(transaction_sha256, str)
        or re.fullmatch(r"[a-f0-9]{64}", transaction_sha256) is None
        or not isinstance(write_seq, int)
        or not isinstance(submitted_seq, int)
        or not isinstance(confirmed_seq, int)
        or not write_seq < submitted_seq < confirmed_seq
    ):
        return None
    for digest in action.get("trace_evidence_sha256", []):
        trace = traces_by_digest.get(digest)
        if (
            not isinstance(trace, dict)
            or trace.get("kind") != "gatt_trace_metadata"
            or trace.get("complete") is not True
            or trace.get("dropped_events") != 0
            or trace.get("dropped_frames") != 0
            or trace.get("observed_route") != route
        ):
            continue
        for frame in trace.get("frames", []):
            if not isinstance(frame, dict):
                continue
            states = frame.get(state_key)
            frame_matches = (
                frame.get("event") == "write_attempt"
                and frame.get("direction") == "tx"
                and frame.get("frame_validation") == "validated_tx"
                and frame.get("session_generation") == generation
                and frame.get("seq") == write_seq
                and frame.get("transaction_sha256") == transaction_sha256
                and frame.get("command_type")
                == (
                    "output_control"
                    if state_key == "output_states"
                    else "settings_control"
                )
                and isinstance(states, dict)
                and states.get(feature) == expected_state
                and isinstance(frame.get("frame_sha256"), str)
            )
            if not frame_matches:
                continue
            events = trace.get("events", [])
            write = next(
                (
                    event
                    for event in events
                    if isinstance(event, dict)
                    and event.get("seq") == write_seq
                    and event.get("event") == "write_attempt"
                    and event.get("session_generation") == generation
                    and event.get("observed_route") == route
                    and event.get("transaction_sha256") == transaction_sha256
                ),
                None,
            )
            submitted = [
                event
                for event in events
                if isinstance(event, dict)
                and event.get("event") == "transaction_submitted"
                and event.get("session_generation") == generation
                and event.get("transaction_kind") == transaction_kind
                and event.get("observed_route") == route
                and event.get("transaction_sha256") == transaction_sha256
                and event.get("seq") == submitted_seq
            ]
            confirmed = [
                event
                for event in events
                if isinstance(event, dict)
                and event.get("event") == "transaction_confirmed"
                and event.get("session_generation") == generation
                and event.get("observed_route") == route
                and event.get("transaction_sha256") == transaction_sha256
                and event.get("transaction_reason") == "matching_validated_telemetry"
                and event.get("seq") == confirmed_seq
            ]
            if write is not None and len(submitted) == 1 and len(confirmed) == 1:
                reference = {
                    "trace_sha256": digest,
                    "frame_sha256": frame["frame_sha256"],
                    "frame_seq": frame["seq"],
                    "transaction_sha256": transaction_sha256,
                    "session_generation": generation,
                }
                if action_index is not None:
                    reference["source_action_index"] = action_index
                    reference["action_stage"] = action_stage or (
                        "transition" if action_index == 0 else "restoration"
                    )
                if step_id is not None:
                    reference["source_step_id"] = step_id
                reference["requested_state"] = expected_state
                return reference
    return None


def _has_trace_operation(
    action: dict[str, Any],
    traces_by_digest: dict[str, Any],
    *,
    feature: str,
    state: Any,
    route: str,
) -> bool:
    return (
        _trace_operation_reference(
            action,
            traces_by_digest,
            feature=feature,
            state=state,
            route=route,
        )
        is not None
    )
