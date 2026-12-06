"""Strict schema checks for public step transaction evidence."""

from __future__ import annotations

import re
from typing import Any


def _valid_guided_state(step_id: Any, value: Any) -> bool:
    """Validate the state type encoded by one guided feature step."""
    if step_id in {"ac_output_cycle", "dc_output_cycle", "light_output_cycle"}:
        return isinstance(value, str) and value in {"on", "off"}
    if step_id in {"eco_mode_reversal", "car_charger_reversal"}:
        return type(value) is bool
    if step_id == "work_mode_reversal":
        return type(value) is int and value in {0, 1, 2}
    if step_id == "eco_timeout_reversal":
        return type(value) is int and value in {1, 2, 4, 6}
    return False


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
