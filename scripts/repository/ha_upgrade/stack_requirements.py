"""Read package requirements that define the selected HA test stack."""

from __future__ import annotations

import json
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

COMPONENTS = ("bluetooth", "esphome", "usb")
FIXTURE_DISTRIBUTION = "pytest-homeassistant"
FIXTURE_EXTRA = "bluetooth"
XDIST_DISTRIBUTION = "pytest-xdist"


class SyncError(ValueError):
    """Raised when selected package metadata cannot define a consistent stack."""


def _requirement_map(requirements: Sequence[str], *, source: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw in requirements:
        try:
            requirement = Requirement(raw)
        except InvalidRequirement as err:
            raise SyncError(f"invalid requirement in {source}: {raw!r}") from err
        name = canonicalize_name(requirement.name)
        normalized = str(requirement)
        previous = result.get(name)
        if previous is not None and previous != normalized:
            raise SyncError(
                f"conflicting requirements for {requirement.name} in {source}: "
                f"{previous!r} and {normalized!r}"
            )
        result[name] = normalized
    return result


def read_manifest_requirements(components_root: Path) -> dict[str, str]:
    """Read direct requirements from the selected HA component manifests."""
    requirements: dict[str, str] = {}
    for component in COMPONENTS:
        manifest_path = components_root / component / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as err:
            raise SyncError(f"cannot read HA {component} manifest: {err}") from err
        if not isinstance(manifest, dict):
            raise SyncError(f"HA {component} manifest root must be an object")
        if manifest.get("domain") != component:
            raise SyncError(
                f"HA {component} manifest has unexpected domain "
                f"{manifest.get('domain')!r}"
            )
        raw_requirements = manifest.get("requirements", [])
        if not isinstance(raw_requirements, list) or not all(
            isinstance(item, str) for item in raw_requirements
        ):
            raise SyncError(f"HA {component} manifest requirements must be strings")
        component_requirements = _requirement_map(
            raw_requirements, source=f"HA {component} manifest"
        )
        for name, requirement in component_requirements.items():
            previous = requirements.get(name)
            if previous is not None and previous != requirement:
                raise SyncError(
                    f"HA component manifests disagree on {name}: "
                    f"{previous!r} and {requirement!r}"
                )
            requirements[name] = requirement
    return requirements


def fixture_xdist_requirement(requirements: Sequence[str]) -> str:
    """Return the exact pytest-xdist pin required by the selected fixture."""
    active: dict[str, Requirement] = {}
    for raw in requirements:
        try:
            requirement = Requirement(raw)
        except InvalidRequirement as err:
            raise SyncError(
                f"invalid pytest-homeassistant requirement {raw!r}"
            ) from err
        if canonicalize_name(requirement.name) != canonicalize_name(XDIST_DISTRIBUTION):
            continue
        if requirement.marker and not any(
            requirement.marker.evaluate({"extra": extra})
            for extra in ("", FIXTURE_EXTRA)
        ):
            continue
        active[str(requirement)] = requirement

    if len(active) != 1:
        raise SyncError(
            "pytest-homeassistant must declare exactly one active pytest-xdist requirement"
        )
    normalized, requirement = next(iter(active.items()))
    specifiers = tuple(requirement.specifier)
    if (
        len(specifiers) != 1
        or specifiers[0].operator != "=="
        or "*" in specifiers[0].version
    ):
        raise SyncError(
            "pytest-homeassistant pytest-xdist requirement must use one exact == pin"
        )
    return normalized


def installed_fixture_requirements() -> Sequence[str]:
    """Read dependency metadata from the selected installed pytest fixture."""
    try:
        fixture = metadata.distribution(FIXTURE_DISTRIBUTION)
    except metadata.PackageNotFoundError as err:
        raise SyncError(
            f"{FIXTURE_DISTRIBUTION} is not installed in this Python environment"
        ) from err
    return fixture.requires or ()
