from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from collections.abc import Iterator
import re
from typing import Any

from scripts.hil._qualification.context import DEFAULT_ROOT

MATRIX_SCHEMA_VERSION = 3

DEFAULT_MATRIX = DEFAULT_ROOT / "tests" / "hil" / "qualification_matrix.json"

STATUSES = {"pass", "fail", "pending", "not_applicable", "inconclusive"}

STRICT_SCENARIO_STATUSES = {"pass"}

STRICT_CAPABILITY_STATUSES = {"pass", "not_applicable"}

VERIFIED_ROUTES = {"local_adapter", "active_proxy"}

REQUIRED_ROUTES = VERIFIED_ROUTES  # compatibility for callers using the old constant

RUN_ROUTES = VERIFIED_ROUTES | {"unverified", "mixed", "auto"}

CAPTURE_COMPLETENESS = {"complete", "incomplete", "unknown"}

BUILD_VERIFICATION = {"verified", "unverified", "mismatch"}

REQUIRED_SCENARIOS = (
    "golden_vector_replay",
    "reconnect_failover",
    "rapid_consecutive_writes",
    "stale_timeout_recovery",
    "soak_24h",
    "upgrade_reload",
    "vendor_app_contention",
)

REQUIRED_WRITE_CAPABILITIES = (
    "ac_output",
    "dc_output",
    "light_output",
    "eco_mode",
    "work_mode",
    "eco_timeout",
    "car_charger",
)

MAC_ADDRESS = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")

PROTOCOL_HEADER = bytes((0xA5, 0x65))

STATUS_REQUEST = bytes.fromhex("A5 65 B1 00 01 06 01 00 00 00 00 00")

VALID_ECO_TIMEOUTS = frozenset((1, 2, 4, 6))

SUPPORTED_PROTOCOL_PROFILES = {
    ("ALLPOWERS R600", "r600-hw03", "0.3", "0x03"),
    ("VOLIX P1800", "volix-p1800-hw03", "0.3", "0x03"),
}


def read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("matrix root must be a JSON object")
    return payload


def _error(errors: list[str], message: str) -> None:
    errors.append(message)


def _strings(value: Any) -> Iterator[str]:
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            yield current
        elif isinstance(current, dict):
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)


def _check_date(value: Any, context: str, errors: list[str]) -> date | None:
    if not isinstance(value, str):
        _error(errors, f"{context} must be a YYYY-MM-DD date")
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        _error(errors, f"{context} must be a YYYY-MM-DD date")
        return None


def _supports_documented_protocol(revision: dict[str, Any]) -> bool:
    return (
        revision.get("model"),
        revision.get("id"),
        revision.get("hardware_version"),
        revision.get("raw_hardware_version"),
    ) in SUPPORTED_PROTOCOL_PROFILES
