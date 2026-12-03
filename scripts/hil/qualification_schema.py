from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import re
from typing import Any
from scripts.hil import qualification_context

MATRIX_SCHEMA_VERSION = 3

DEFAULT_MATRIX = (
    qualification_context.ROOT / "tests" / "hil" / "qualification_matrix.json"
)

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


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", default=str(DEFAULT_MATRIX))
    parser.add_argument(
        "--require-pass",
        action="store_true",
        help="Require reviewed eligible scoped passes; evidence does not expire by age",
    )
    parser.add_argument("--route", choices=sorted(VERIFIED_ROUTES))
    parser.add_argument(
        "--revision", help="Limit strict qualification to one revision ID"
    )
    parser.add_argument(
        "--firmware", help="Limit strict qualification to one firmware version"
    )
    parser.add_argument("--feature", choices=REQUIRED_WRITE_CAPABILITIES)
    parser.add_argument(
        "--max-age-days",
        type=int,
        default=None,
        help="Opt-in evidence freshness audit; support qualification does not expire by age",
    )
    args = parser.parse_args()
    if args.max_age_days is not None and args.max_age_days < 0:
        parser.error("--max-age-days must be a non-negative integer")
    scope_values = (args.revision, args.firmware, args.route, args.feature)
    if any(scope_values) and not all(scope_values):
        parser.error(
            "--revision, --firmware, --route, and --feature must be supplied together"
        )
    if any(scope_values) and not args.require_pass:
        parser.error("scoped qualification requires --require-pass")
    return args


def read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("matrix root must be a JSON object")
    return payload


def _error(errors: list[str], message: str) -> None:
    errors.append(message)


def _strings(value: Any):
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


def _valid_protocol_frame(
    frame_hex: str,
    direction: Any,
    operation: str,
    requested_state: Any = None,
) -> bool:
    """Validate documented R600 notification and outbound GATT frame forms."""
    try:
        frame = bytes.fromhex(frame_hex)
    except ValueError:
        return False
    if len(frame) < 8 or frame[:2] != PROTOCOL_HEADER:
        return False

    if direction == "write" and frame == STATUS_REQUEST:
        return operation in {"stale_timeout_recovery", "reconnect_failover"}
    if _xor(frame) != 0:
        return False

    if direction == "notify":
        if frame[5] > 128 or len(frame) != 8 + frame[5]:
            return False
        command, payload = frame[6], frame[7:-1]
        if command == 0x01:
            valid = len(payload) >= 8 and payload[1] <= 100
        elif command == 0x03:
            valid = len(payload) >= 6
        elif command == 0x35:
            try:
                payload.rstrip(b"\x00").decode("utf-8")
                valid = True
            except UnicodeDecodeError:
                valid = False
        else:
            return False
        return valid and operation in {
            "golden_vector_replay",
            "reconnect_failover",
            "stale_timeout_recovery",
            "soak_24h",
            "upgrade_reload",
            "vendor_app_contention",
        }

    if direction != "write":
        return False
    # The observed status request is a special outbound envelope, distinct
    # from notification frames and the normal command-write envelope.
    if frame[2:5] != bytes((0x00, 0xB1, 0x01)):
        return False
    command, payload_length, payload = frame[5], frame[6], frame[7:-1]
    if command == 0x01:
        # Combined output control has an empty encoded payload length and one
        # flags byte, as documented by encode_output_control().
        if not (
            len(frame) == 9
            and payload_length == 0
            and len(payload) == 1
            and payload[0] & ~0x23 == 0
        ):
            return False
        if operation not in {
            "rapid_consecutive_writes",
            "ac_output",
            "dc_output",
            "light_output",
        }:
            return False
        if operation == "rapid_consecutive_writes":
            return True
        mask = {"ac_output": 0x02, "dc_output": 0x01, "light_output": 0x20}[operation]
        return (
            type(requested_state) is bool and bool(payload[0] & mask) is requested_state
        )
    if command == 0x02:
        if not (
            len(frame) == 8 + payload_length
            and payload_length == 2
            and len(payload) == 2
            and ((payload[0] & 0x06) >> 1) != 0x03
            and payload[1] in VALID_ECO_TIMEOUTS
        ):
            return False
        if operation == "rapid_consecutive_writes":
            return True
        if operation == "eco_mode":
            return (
                type(requested_state) is bool
                and bool(payload[0] & 0x01) is requested_state
            )
        if operation == "car_charger":
            return (
                type(requested_state) is bool
                and bool(payload[0] & 0x10) is requested_state
            )
        if operation == "work_mode":
            return (
                type(requested_state) is int
                and requested_state in {0, 1, 2}
                and ((payload[0] & 0x06) >> 1) == requested_state
            )
        if operation == "eco_timeout":
            return (
                type(requested_state) is int
                and requested_state in VALID_ECO_TIMEOUTS
                and payload[1] == requested_state
            )
    return False


def _xor(frame: bytes) -> int:
    checksum = 0
    for byte in frame:
        checksum ^= byte
    return checksum


def _check_evidence(
    values: Any, context: str, errors: list[str], *, required: bool = False
) -> None:
    if not isinstance(values, list) or (required and not values):
        _error(
            errors,
            f"{context} evidence must be {'a non-empty' if required else 'a'} list",
        )
        return
    for index, value in enumerate(values, 1):
        if (
            not isinstance(value, str)
            or not value
            or "\\" in value
            or Path(value).is_absolute()
            or ".." in Path(value).parts
        ):
            _error(
                errors,
                f"{context} evidence[{index}] must be a safe repository-relative path",
            )
            continue
        path = (qualification_context.ROOT / value).resolve()
        try:
            path.relative_to(qualification_context.ROOT)
        except ValueError:
            _error(errors, f"{context} evidence[{index}] escapes the repository")
            continue
        if not path.is_file():
            _error(errors, f"{context} evidence file not found: {value}")
            continue
        try:
            contents = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            _error(errors, f"{context} evidence file unreadable {value}: {exc}")
            continue
        if MAC_ADDRESS.search(contents):
            _error(errors, f"{value} contains a Bluetooth MAC address")


def _supports_documented_protocol(revision: dict[str, Any]) -> bool:
    return (
        revision.get("model"),
        revision.get("id"),
        revision.get("hardware_version"),
        revision.get("raw_hardware_version"),
    ) in SUPPORTED_PROTOCOL_PROFILES
