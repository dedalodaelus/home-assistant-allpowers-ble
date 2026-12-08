"""Resolve an unambiguous loaded integration entry for HIL traces."""

from __future__ import annotations

import argparse
import re
from typing import Any

from ..api import HAAPIError


def _selected_trace_entry(
    api: Any, args: argparse.Namespace, selected: Any
) -> str | None:
    if args.command != "trace":
        return None
    if not 1 <= args.duration <= 30:
        raise HAAPIError("Trace duration must be 1-30 seconds; split long scenarios")
    if re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", args.scenario_id) is None:
        raise HAAPIError("Scenario ID must be 1-80 safe characters")
    _, registry_devices, _, entries = api.discovery()
    if entries is None:
        raise HAAPIError("Admin config entry registry is required for HIL trace")
    matched = [
        row
        for row in registry_devices
        if isinstance(row, dict) and row.get("id") == selected.device_id
    ]
    if len(matched) != 1:
        raise HAAPIError("Selected HA device registry record is ambiguous")
    allowed = {
        row["entry_id"]
        for row in entries
        if isinstance(row, dict)
        and row.get("domain") == "allpowers_ble"
        and isinstance(row.get("entry_id"), str)
        and row.get("state") == "loaded"
    }
    candidates = set()
    value = matched[0].get("config_entry_id")
    if isinstance(value, str) and value in allowed:
        candidates.add(value)
    other = matched[0].get("config_entries")
    if isinstance(other, list):
        candidates.update(v for v in other if isinstance(v, str) and v in allowed)
    if len(candidates) != 1:
        raise HAAPIError("Cannot determine one loaded ALLPOWERS config entry")
    return next(iter(candidates))
