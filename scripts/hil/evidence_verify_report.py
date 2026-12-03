"""Check that report bytes match the public evidence represented in the archive."""

from __future__ import annotations

import json
from typing import Any

from .api import HAAPIError
from .evidence_report import _render_report
from .evidence_schema import _load_public_json


def _validate_public_report(
    data: dict[str, bytes], manifest: dict[str, Any], captures: dict[str, Any]
) -> None:
    session_data = json.loads(data["session.json"])["data"]
    scenario_data = (
        json.loads(data["scenarios.json"])
        if "scenarios.json" in data
        else {"steps": []}
    )
    expected_report = _render_report(
        session_data.get("run_id", "unavailable"),
        json.loads(data["environment.json"]),
        json.loads(data["session.json"]),
        scenario_data,
        captures["events"],
        captures["count"],
        (
            captures["by_capture"][0]["route"]
            if len({row["route"] for row in captures["by_capture"]}) == 1
            else "mixed"
            if captures["by_capture"]
            else "unverified"
        ),
        _load_public_json(data["tier-execution.json"])
        if "tier-execution.json" in data
        and b"## Guided tier acquisition" in data["report.md"]
        else None,
        _load_public_json(data["tier-artifacts.json"])
        if "tier-artifacts.json" in data
        and b"## Guided tier acquisition" in data["report.md"]
        else None,
        _load_public_json(data["tier-bronze-read-only.json"])
        if "tier-bronze-read-only.json" in data
        and b"## Guided tier acquisition" in data["report.md"]
        else None,
        captures["by_capture"],
    )
    if data["report.md"] != expected_report:
        raise HAAPIError("HIL report does not match public evidence")
    if manifest.get("run_id") != session_data.get("run_id", "unavailable"):
        raise HAAPIError("HIL archive run identity mismatch")
