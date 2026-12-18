"""Strict schema checks for public step transaction evidence."""

from __future__ import annotations

import re
from typing import Any

from ...tier_contract import valid_feature_state


_GUIDED_STEP_FEATURES = {
    "ac_output_cycle": "ac_output",
    "dc_output_cycle": "dc_output",
    "light_output_cycle": "light_output",
    "eco_mode_reversal": "eco_mode",
    "work_mode_reversal": "work_mode",
    "eco_timeout_reversal": "eco_timeout",
    "car_charger_reversal": "car_charger",
}


def _valid_guided_state(step_id: Any, value: Any) -> bool:
    """Validate the state type encoded by one guided feature step."""
    feature = _GUIDED_STEP_FEATURES.get(step_id) if isinstance(step_id, str) else None
    return valid_feature_state(feature, value)


def _valid_public_transaction(value: Any) -> bool:
    """Validate a payload-free transaction reference in exported tier evidence."""
    basic_keys = {"kind", "session_generation"}
    complete_keys = basic_keys | {
        "transaction_sha256",
        "write_seq",
        "submitted_seq",
        "confirmed_seq",
    }
    if (
        not isinstance(value, dict)
        or frozenset(value) not in {frozenset(basic_keys), frozenset(complete_keys)}
        or value.get("kind") not in {"output", "settings"}
        or type(value.get("session_generation")) is not int
        or not 1 <= value["session_generation"] <= 1_000_000
    ):
        return False
    if set(value) == basic_keys:
        return True
    sequences = [
        value.get(key) for key in ("write_seq", "submitted_seq", "confirmed_seq")
    ]
    write_seq, submitted_seq, confirmed_seq = sequences
    if not all(type(seq) is int and seq >= 1 for seq in sequences):
        return False
    return bool(
        isinstance(value.get("transaction_sha256"), str)
        and re.fullmatch(r"[a-f0-9]{64}", value["transaction_sha256"]) is not None
        and type(write_seq) is int
        and type(submitted_seq) is int
        and type(confirmed_seq) is int
        and write_seq < submitted_seq < confirmed_seq
    )
