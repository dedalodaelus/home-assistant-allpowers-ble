"""Dispatch public archive members to strict schema validators."""

from __future__ import annotations

from typing import Any

from .api import HAAPIError
from .evidence_schema import PUBLIC_SCHEMA, _load_public_json
from .evidence_verify_records import (
    _validate_environment_session,
    _validate_scenario_member,
)
from .evidence_verify_tiers import (
    _validate_bronze_member,
    _validate_tier_artifact_member,
    _validate_tier_execution_member,
)


def _validate_public_json_member(
    name: str, raw: bytes, data: dict[str, bytes], captures: dict[str, Any]
) -> None:
    try:
        value = _load_public_json(raw)
    except (UnicodeError, ValueError) as exc:
        raise HAAPIError("Malformed JSON in HIL archive") from exc
    if (
        not isinstance(value, dict)
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != PUBLIC_SCHEMA
    ):
        raise HAAPIError("Unsupported JSON schema in HIL archive")
    if name in {"environment.json", "session.json"}:
        _validate_environment_session(name, value)
    elif name == "scenarios.json":
        _validate_scenario_member(value)
    elif name == "tier-execution.json":
        _validate_tier_execution_member(value)
    elif name == "tier-artifacts.json":
        _validate_tier_artifact_member(value)
    elif name == "tier-bronze-read-only.json":
        _validate_bronze_member(value, data, captures)
