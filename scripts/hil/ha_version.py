"""Supported Home Assistant minimum enforced by the live HIL preflight."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from scripts.repository.ha_upgrade.version import HAVersion

from .api import HAAPIError

HACS_CONFIG = Path(__file__).resolve().parents[2] / "hacs.json"
_DETECTED_VERSION = re.compile(
    r"([0-9]{4}\.[0-9]{1,2}\.[0-9]{1,3})(b[0-9]{1,3}|\.dev[0-9]{1,14})?"
)


def minimum_ha_version() -> str:
    """Read the supported minimum from this checkout on every call."""
    try:
        config: Any = json.loads(HACS_CONFIG.read_text(encoding="utf-8"))
        value = config["homeassistant"]
        if not isinstance(value, str):
            raise ValueError("homeassistant minimum must be a string")
        HAVersion.parse(value)
    except (OSError, ValueError, KeyError, TypeError) as ex:
        raise HAAPIError(
            "Unable to read the supported Home Assistant minimum from hacs.json"
        ) from ex
    return value


def check_ha_version(value: Any) -> None:
    """Reject a missing, malformed, or below-minimum Home Assistant version."""
    minimum = minimum_ha_version()
    if not isinstance(value, str):
        raise HAAPIError(
            f"Unable to verify Home Assistant version (requires {minimum} or later)"
        )
    match = _DETECTED_VERSION.fullmatch(value)
    if match is None:
        raise HAAPIError(
            f"Unrecognized Home Assistant version (requires {minimum} or later)"
        )
    detected, required = HAVersion.parse(match[1]), HAVersion.parse(minimum)
    if detected < required or (detected == required and match[2] is not None):
        raise HAAPIError(
            f"Unsupported Home Assistant version: detected {value}, "
            f"requires {minimum} or later"
        )
