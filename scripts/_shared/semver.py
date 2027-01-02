"""Dependency-free SemVer 2.0.0 syntax and precedence helpers."""

from __future__ import annotations

import re

_SEMVER = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-((?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


def is_semver(value: str) -> bool:
    """Return whether value follows the complete SemVer 2.0.0 grammar."""
    return _SEMVER.fullmatch(value) is not None


def semver_key(value: str) -> tuple[object, ...]:
    """Return SemVer precedence; build metadata is ignored, so this is not identity."""
    match = _SEMVER.fullmatch(value)
    if match is None:
        raise ValueError(f"Invalid semantic version: {value!r}")
    major, minor, patch, prerelease = match.groups()
    if prerelease is None:
        prerelease_key: tuple[object, ...] = (1,)
    else:
        identifiers: list[tuple[int, int | str]] = []
        for identifier in prerelease.split("."):
            if identifier.isascii() and identifier.isdigit():
                identifiers.append((0, int(identifier)))
            else:
                identifiers.append((1, identifier))
        prerelease_key = (0, tuple(identifiers))
    return int(major), int(minor), int(patch), prerelease_key
