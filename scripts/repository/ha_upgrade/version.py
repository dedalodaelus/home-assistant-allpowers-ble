"""Shared, dependency-free grammar for selected Home Assistant releases."""

from __future__ import annotations

import re

HA_VERSION_PATTERN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


def is_ha_version(value: str) -> bool:
    """Return whether a value is a plain three-component HA version."""
    return HA_VERSION_PATTERN.fullmatch(value) is not None
