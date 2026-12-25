#!/usr/bin/env python3
"""Synchronize test requirements with the installed Home Assistant manifests."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path

import yaml
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version
from scripts.repository.ha_upgrade.version import is_ha_version

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_REQUIREMENTS = ROOT / "requirements_test.txt"
COMPONENTS = ("bluetooth", "esphome", "usb")
START_MARKER = "# BEGIN HA TEST STACK (managed by scripts/sync_ha_test_deps.py)"
END_MARKER = "# END HA TEST STACK"
STACK_HEADER = (
    "# These pins come from selected HA component manifests and its matching "
    "official pytest fixture."
)
HA_DISTRIBUTION = "homeassistant"
FIXTURE_DISTRIBUTION = "pytest-homeassistant"
FIXTURE_EXTRA = "bluetooth"
LEGACY_FIXTURE_DISTRIBUTION = "pytest-homeassistant-custom-component"


class SyncError(ValueError):
    """Raised when the selected HA environment and test requirements disagree."""


class MissingDistributionError(SyncError):
    """Raised when an exact HA or fixture distribution is unavailable."""


def _validated_version(value: str, *, label: str) -> str:
    if not is_ha_version(value):
        raise SyncError(f"invalid {label} version {value!r}")
    try:
        return str(Version(value))
    except InvalidVersion as err:
        raise SyncError(f"invalid {label} version {value!r}") from err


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


def expected_stack(components_root: Path, *, ha_version: str) -> dict[str, str]:
    """Return the complete generated requirement set for one HA test stack."""
    ha_version = _validated_version(ha_version, label="Home Assistant")
    result = read_manifest_requirements(components_root)
    for distribution, version in (
        (HA_DISTRIBUTION, ha_version),
        (FIXTURE_DISTRIBUTION, ha_version),
    ):
        name = canonicalize_name(distribution)
        if name in result:
            raise SyncError(
                f"HA component manifests unexpectedly manage {distribution}"
            )
        if distribution == FIXTURE_DISTRIBUTION:
            result[name] = f"{distribution}[{FIXTURE_EXTRA}]=={version}"
        else:
            result[name] = f"{distribution}=={version}"
    return dict(sorted(result.items()))


def _block_bounds(lines: list[str]) -> tuple[int, int]:
    starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == START_MARKER]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == END_MARKER]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise SyncError(
            "requirements_test.txt must contain exactly one ordered HA test stack block"
        )
    return starts[0], ends[0]


def unmanaged_requirements_text(text: str) -> str:
    """Return the exact requirements content outside the generated HA block."""
    lines = text.splitlines(keepends=True)
    start, end = _block_bounds(lines)
    return "".join((*lines[:start], *lines[end + 1 :]))


def render_stack_block(expected: dict[str, str]) -> str:
    """Render the deterministic, script-managed requirements block."""
    lines = [START_MARKER, STACK_HEADER]
    lines.extend(requirement for _, requirement in sorted(expected.items()))
    lines.append(END_MARKER)
    return "\n".join(lines) + "\n"


def synchronize_text(text: str, expected: dict[str, str]) -> str:
    """Replace the managed stack block, preserving the rest of the file."""
    lines = text.splitlines(keepends=True)
    start, end = _block_bounds(lines)
    prefix = "".join(lines[:start])
    suffix = "".join(lines[end + 1 :])
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if suffix and not suffix.startswith("\n"):
        suffix = "\n" + suffix
    return prefix + render_stack_block(expected) + suffix


def validate_requirements_text(text: str, expected: dict[str, str]) -> list[str]:
    """Report stale, missing, duplicate, or out-of-block stack requirements."""
    lines = text.splitlines()
    try:
        start, end = _block_bounds(lines)
    except SyncError as err:
        return [str(err)]

    errors: list[str] = []
    actual: dict[str, str] = {}
    for line_number, raw in enumerate(lines[start + 1 : end], start=start + 2):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            requirement = Requirement(stripped)
        except InvalidRequirement:
            errors.append(f"invalid managed requirement on line {line_number}: {raw!r}")
            continue
        name = canonicalize_name(requirement.name)
        if name in actual:
            errors.append(f"duplicate managed requirement for {requirement.name}")
        actual[name] = str(requirement)

    for requirement_name in sorted(set(expected) | set(actual)):
        expected_requirement = expected.get(requirement_name)
        actual_requirement = actual.get(requirement_name)
        if expected_requirement != actual_requirement:
            errors.append(
                f"{requirement_name}: expected {expected_requirement or 'no requirement'}, "
                f"found {actual_requirement or 'no requirement'}"
            )

    managed_names = set(expected)
    for raw in (*lines[:start], *lines[end + 1 :]):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("-"):
            continue
        try:
            requirement = Requirement(stripped)
        except InvalidRequirement:
            continue
        name = canonicalize_name(requirement.name)
        if name in managed_names:
            errors.append(
                f"{requirement.name} is also specified outside the managed block"
            )
    return errors


def validate_dependabot_ignores(
    requirements_text: str, dependabot_text: str
) -> list[str]:
    """Require routine Dependabot ignores to match the complete managed stack."""
    lines = requirements_text.splitlines()
    try:
        start, end = _block_bounds(lines)
    except SyncError as err:
        return [str(err)]

    managed_names: set[str] = set()
    try:
        for raw in lines[start + 1 : end]:
            stripped = raw.strip()
            if stripped and not stripped.startswith("#"):
                managed_names.add(canonicalize_name(Requirement(stripped).name))
    except InvalidRequirement as err:
        return [f"invalid managed requirement while checking Dependabot ignores: {err}"]

    try:
        config = yaml.safe_load(dependabot_text)
    except yaml.YAMLError as err:
        return [f"invalid .github/dependabot.yml: {err}"]
    if not isinstance(config, dict) or not isinstance(config.get("updates"), list):
        return [".github/dependabot.yml must define an updates list"]
    pip_updates = [
        item
        for item in config["updates"]
        if isinstance(item, dict)
        and item.get("package-ecosystem") == "pip"
        and item.get("directory") == "/"
    ]
    if len(pip_updates) != 1:
        return [".github/dependabot.yml must define exactly one root pip update"]

    pip_update = pip_updates[0]
    errors: list[str] = []
    if pip_update.get("versioning-strategy") != "increase-if-necessary":
        errors.append("pip Dependabot updates must use increase-if-necessary")
    ignored_names: list[str] = []
    raw_ignores = pip_update.get("ignore", [])
    if not isinstance(raw_ignores, list):
        return [*errors, "pip Dependabot ignore must be a list"]
    for entry in raw_ignores:
        if not isinstance(entry, dict) or not isinstance(
            entry.get("dependency-name"), str
        ):
            errors.append("each pip Dependabot ignore must name one dependency")
            continue
        if set(entry) != {"dependency-name"}:
            errors.append(
                "managed stack Dependabot ignores must exclude all versions "
                "using dependency-name only"
            )
        ignored_names.append(canonicalize_name(entry["dependency-name"]))

    if len(ignored_names) != len(set(ignored_names)):
        errors.append("pip Dependabot ignore list contains duplicate dependencies")
    ignored = set(ignored_names)
    missing = sorted(managed_names - ignored)
    extra = sorted(ignored - managed_names)
    if missing:
        errors.append(f"new managed packages need Dependabot ignores; added {missing}")
    if extra:
        errors.append(f"Dependabot ignores packages no longer managed; removed {extra}")
    return errors


def validate_python_compatibility(
    distribution: str,
    version: str,
    requires_python: str | None,
    *,
    python_version: str | None = None,
) -> None:
    """Reject an installed package whose declared Python range excludes this runner."""
    if not requires_python:
        return
    try:
        supported = SpecifierSet(requires_python)
    except InvalidSpecifier as err:
        raise SyncError(
            f"{distribution}=={version} has invalid Requires-Python metadata "
            f"{requires_python!r}"
        ) from err
    running = python_version or (
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    )
    try:
        parsed_running = Version(running)
    except InvalidVersion as err:
        raise SyncError(f"invalid runner Python version {running!r}") from err
    if parsed_running not in supported:
        raise SyncError(
            f"{distribution}=={version} requires Python {requires_python}; "
            f"runner is using Python {parsed_running}"
        )


def installed_version(distribution: str) -> str:
    """Get an installed distribution version with a useful failure message."""
    try:
        installed = metadata.distribution(distribution)
    except metadata.PackageNotFoundError as err:
        raise MissingDistributionError(
            f"{distribution} is not installed in this Python environment"
        ) from err
    validate_python_compatibility(
        distribution,
        installed.version,
        installed.metadata.get("Requires-Python"),
    )
    return installed.version


def validate_installed_stack(requirements_text: str) -> str:
    """Require every applicable managed distribution to satisfy its declaration."""
    lines = requirements_text.splitlines()
    start, end = _block_bounds(lines)
    selected_ha = selected_ha_version_from_requirements(requirements_text)
    ensure_legacy_fixture_absent()
    errors: list[str] = []
    for raw in lines[start + 1 : end]:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        requirement = Requirement(raw.strip())
        if requirement.marker and not any(
            requirement.marker.evaluate({"extra": extra})
            for extra in ("", *requirement.extras)
        ):
            continue
        try:
            actual = installed_version(requirement.name)
        except MissingDistributionError:
            errors.append(
                f"{requirement.name}: expected {requirement}, observed missing"
            )
            continue
        except SyncError as err:
            errors.append(f"{requirement.name}: expected {requirement}; {err}")
            continue
        if requirement.specifier and not requirement.specifier.contains(actual):
            errors.append(
                f"{requirement.name}: expected {requirement}, observed {actual}"
            )
    if errors:
        raise SyncError("; ".join(errors))
    return selected_ha


def selected_ha_version_from_requirements(text: str) -> str:
    """Read and validate the matching exact HA and official fixture pins."""
    lines = text.splitlines()
    start, end = _block_bounds(lines)
    requirements = _requirement_map(
        [
            line.strip()
            for line in lines[start + 1 : end]
            if line.strip() and not line.strip().startswith("#")
        ],
        source="managed requirements block",
    )
    versions: dict[str, str] = {}
    for distribution, label in (
        (HA_DISTRIBUTION, "Home Assistant"),
        (FIXTURE_DISTRIBUTION, "pytest fixture"),
    ):
        raw = requirements.get(canonicalize_name(distribution))
        if raw is None:
            raise SyncError(f"managed requirements block is missing {distribution}")
        requirement = Requirement(raw)
        specifiers = list(requirement.specifier)
        if (
            len(specifiers) != 1
            or specifiers[0].operator != "=="
            or "*" in specifiers[0].version
        ):
            raise SyncError(f"managed {label} requirement must use one exact == pin")
        if distribution == FIXTURE_DISTRIBUTION and set(requirement.extras) != {
            FIXTURE_EXTRA
        }:
            raise SyncError(
                f"managed pytest-homeassistant requirement must include the "
                f"{FIXTURE_EXTRA!r} extra"
            )
        versions[distribution] = _validated_version(specifiers[0].version, label=label)
    if versions[HA_DISTRIBUTION] != versions[FIXTURE_DISTRIBUTION]:
        raise SyncError(
            "pytest-homeassistant must match the selected Home Assistant version "
            f"(HA {versions[HA_DISTRIBUTION]}, fixture {versions[FIXTURE_DISTRIBUTION]})"
        )
    if canonicalize_name(LEGACY_FIXTURE_DISTRIBUTION) in requirements:
        raise SyncError(
            f"legacy {LEGACY_FIXTURE_DISTRIBUTION} must be removed from the managed stack"
        )
    return versions[HA_DISTRIBUTION]


def ensure_legacy_fixture_absent() -> None:
    """Reject reused environments that still contain the overlapping legacy plugin."""
    try:
        metadata.version(LEGACY_FIXTURE_DISTRIBUTION)
    except metadata.PackageNotFoundError:
        return
    raise SyncError(
        f"legacy {LEGACY_FIXTURE_DISTRIBUTION} is installed; use a clean environment"
    )


def components_root_for_ha() -> Path:
    """Locate manifests from the installed Home Assistant distribution."""
    try:
        distribution = metadata.distribution(HA_DISTRIBUTION)
    except metadata.PackageNotFoundError as err:
        raise SyncError(
            "Home Assistant is not installed in this Python environment"
        ) from err
    return Path(str(distribution.locate_file("homeassistant/components")))


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--sync",
        action="store_true",
        help="write pins from the explicitly selected, installed HA release",
    )
    mode.add_argument(
        "--check", action="store_true", help="check pins without modifying files"
    )
    mode.add_argument(
        "--support-only",
        action="store_true",
        help="check managed support declarations without installed HA packages",
    )
    parser.add_argument(
        "--ha-version",
        help="explicit HA release selected for --sync",
    )
    parser.add_argument(
        "--requirements",
        type=Path,
        default=DEFAULT_REQUIREMENTS,
        help=(
            "requirements file to update or check (default: requirements_test.txt); "
            "support declarations are read or written beside this file"
        ),
    )
    args = parser.parse_args(argv)
    if args.sync and args.ha_version is None:
        parser.error("--sync requires --ha-version")
    if args.check and args.ha_version is not None:
        parser.error("--check reads the HA version from the requirements file")
    if args.support_only and args.ha_version is not None:
        parser.error("--support-only reads the HA version from the requirements file")
    return args


def _check_support_only(requirements: Path) -> int:
    """Validate managed support declarations without installed HA packages."""
    from scripts.repository.ha_upgrade.support_baseline import (
        read_support_texts,
        validate_support_texts,
    )

    text = requirements.read_text(encoding="utf-8")
    selected_ha = selected_ha_version_from_requirements(text)
    errors = validate_support_texts(
        read_support_texts(requirements.resolve().parent), selected_ha
    )
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"HA {selected_ha} support declarations are synchronized")
    return 0


def _validate_installed_selection(selected_ha: str) -> None:
    ensure_legacy_fixture_absent()
    try:
        installed_ha = installed_version(HA_DISTRIBUTION)
    except MissingDistributionError as err:
        raise SyncError(f"selected HA {selected_ha} is unavailable: {err}") from err
    try:
        installed_fixture = installed_version(FIXTURE_DISTRIBUTION)
    except MissingDistributionError as err:
        raise SyncError(
            f"official pytest-homeassistant fixture matching HA "
            f"{selected_ha} is unavailable: {err}"
        ) from err
    if installed_ha != selected_ha:
        raise SyncError(
            f"selected HA {selected_ha} is not installed (found {installed_ha}); "
            "install the selected release before synchronizing"
        )
    if installed_fixture != selected_ha:
        raise SyncError(
            f"pytest-homeassistant {selected_ha} is not installed "
            f"(found {installed_fixture}); install the fixture matching HA"
        )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        from scripts.repository.ha_upgrade.support_baseline import (
            SUPPORT_PATHS,
            SupportBaselineError,
            read_support_texts,
            synchronize_support_texts,
            validate_support_texts,
        )

        if args.sync:
            selected_ha = _validated_version(args.ha_version, label="Home Assistant")
            _validate_installed_selection(selected_ha)
        elif args.support_only:
            return _check_support_only(args.requirements)
        else:
            text = args.requirements.read_text(encoding="utf-8")
            try:
                selected_ha = validate_installed_stack(text)
            except SyncError as err:
                raise SyncError(f"{args.requirements}: {err}") from err
        expected = expected_stack(
            components_root_for_ha(),
            ha_version=selected_ha,
        )
        support_root = args.requirements.resolve().parent
        if args.sync:
            current = args.requirements.read_text(encoding="utf-8")
            updated = synchronize_text(current, expected)
            errors = validate_requirements_text(updated, expected)
            if errors:
                raise SyncError("; ".join(errors))
            support_current = read_support_texts(support_root)
            support_updated = synchronize_support_texts(support_current, selected_ha)
            changed_support = [
                path
                for path in SUPPORT_PATHS
                if support_current[path] != support_updated[path]
            ]
            if updated != current:
                args.requirements.write_text(updated, encoding="utf-8")
            for path in changed_support:
                (support_root / path).write_text(
                    support_updated[path], encoding="utf-8"
                )
            if updated != current or changed_support:
                changed = [
                    str(args.requirements) if updated != current else "",
                    *changed_support,
                ]
                print(
                    f"Synchronized HA {selected_ha} baseline: {', '.join(p for p in changed if p)}"
                )
            else:
                print(f"HA {selected_ha} test dependencies are already synchronized")
            return 0

        errors = [
            f"{args.requirements}: {error}"
            for error in validate_requirements_text(text, expected)
        ]
        errors.extend(
            validate_support_texts(read_support_texts(support_root), selected_ha)
        )
        if errors:
            for error in errors:
                print(f"error: {error}", file=sys.stderr)
            return 1
        print(
            f"HA {selected_ha}, pytest-homeassistant {selected_ha}, and component manifest pins are synchronized"
        )
    except (OSError, SyncError, SupportBaselineError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
