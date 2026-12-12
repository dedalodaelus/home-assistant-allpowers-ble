"""Shared, dependency-free grammar for selected Home Assistant releases."""

from __future__ import annotations

import re
from dataclasses import dataclass

HA_VERSION_PATTERN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
VERSIONED_UPGRADE_BRANCH_PATTERN = re.compile(
    r"automation/ha-stack-upgrades/([0-9]+\.[0-9]+\.[0-9]+)"
)


@dataclass(frozen=True, order=True)
class HAVersion:
    """Numerically ordered three-part Home Assistant release."""

    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, value: str) -> HAVersion:
        """Parse a plain stable version, rejecting prefixes and prereleases."""
        if not is_ha_version(value):
            raise ValueError("HA version must be a plain three-part package version")
        major, minor, patch = (int(part) for part in value.split("."))
        return cls(major, minor, patch)


def selected_ha_version(requirements_text: str, *, source: str) -> HAVersion:
    """Read exactly one active Home Assistant pin from requirements text."""
    matches = re.findall(r"(?m)^homeassistant==([^\s;#]+)\s*$", requirements_text)
    if len(matches) != 1:
        raise ValueError(f"{source} must contain exactly one HA pin")
    return HAVersion.parse(matches[0])


def selected_stack_version(requirements_text: str, *, source: str) -> HAVersion:
    """Require matching active HA and official fixture pins."""
    active = re.findall(r"(?m)^homeassistant==([^\s;#]+)\s*$", requirements_text)
    fixtures = re.findall(
        r"(?m)^pytest-homeassistant\[bluetooth\]==([^\s;#]+)\s*$",
        requirements_text,
    )
    if len(active) != 1 or fixtures != active:
        raise ValueError(f"{source} HA and official fixture pins must match exactly")
    return HAVersion.parse(active[0])


def validate_upgrade_transition(
    baseline_text: str,
    candidate_text: str,
    *,
    source: str,
    head_ref: str | None = None,
) -> None:
    """Reject an incoherent candidate or a downgrade from its trusted baseline."""
    baseline = selected_stack_version(baseline_text, source=f"{source} baseline")
    candidate = selected_stack_version(candidate_text, source=f"{source} candidate")
    if head_ref is not None:
        branch = VERSIONED_UPGRADE_BRANCH_PATTERN.fullmatch(head_ref)
        if head_ref.startswith("automation/ha-stack-upgrades/") and branch is None:
            raise ValueError("versioned coordinated upgrade ref is malformed")
        if branch is not None:
            head_pin = re.findall(r"(?m)^homeassistant==([^\s;#]+)\s*$", candidate_text)
            if len(head_pin) != 1 or branch.group(1) != head_pin[0]:
                raise ValueError(
                    "versioned coordinated upgrade ref does not match its selected HA version"
                )
    if candidate < baseline:
        raise ValueError(
            f"Home Assistant test baseline regressed from "
            f"{baseline.major}.{baseline.minor}.{baseline.patch} to "
            f"{candidate.major}.{candidate.minor}.{candidate.patch}"
        )


def is_ha_version(value: str) -> bool:
    """Return whether a value is a plain three-component HA version."""
    return HA_VERSION_PATTERN.fullmatch(value) is not None
