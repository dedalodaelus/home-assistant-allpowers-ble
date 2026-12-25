"""Strict public model vocabulary shared by standalone HIL consumers."""

from __future__ import annotations

import re
from typing import Any

PUBLIC_MODELS = frozenset(
    {
        "R600",
        "VOLIX P1800",
        "AP R1500 LITE",
        "S700 V2.0",
        "BLE power station",
        "S500",
        "S700",
    }
)


def is_public_model(value: Any) -> bool:
    """Return whether value is an exact public model identity."""
    return isinstance(value, str) and (
        value in PUBLIC_MODELS or re.fullmatch(r"S[0-9]{3,4}", value) is not None
    )


def safe_model(value: Any) -> str:
    """Project a model into the public vocabulary, with a fixed fallback."""
    if value == "BLE power station":
        return "unknown"
    return value if is_public_model(value) else "unknown"
