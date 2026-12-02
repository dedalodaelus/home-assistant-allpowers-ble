#!/usr/bin/env python3
"""Enforce progressive physical-line budgets for repository Python modules."""

from __future__ import annotations

import argparse
import os
from pathlib import Path, PurePosixPath
import sys
import tomllib
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LIMITS = {
    "custom_components/allpowers_ble": 600,
    "scripts": 600,
    "tests": 1000,
}
IGNORED_PARTS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    ".venv-hil",
    "__pycache__",
    "build",
    "dist",
    "env",
    "venv",
}


def _is_positive_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _source_files(root: Path) -> dict[str, Path]:
    """Return source files under the three owned roots, in stable path order."""
    files: dict[str, Path] = {}
    for relative_root in DEFAULT_LIMITS:
        source_root = root / relative_root
        if not source_root.is_dir():
            continue
        for current, directories, names in os.walk(source_root, followlinks=False):
            directories[:] = sorted(
                name
                for name in directories
                if not _is_ignored_directory(name)
                and not (Path(current) / name).is_symlink()
            )
            for name in sorted(names):
                if not name.endswith(".py"):
                    continue
                path = Path(current) / name
                if path.is_symlink() or not path.is_file():
                    continue
                relative = path.relative_to(root).as_posix()
                files[relative] = path
    return dict(sorted(files.items()))


def _is_ignored_directory(name: str) -> bool:
    """Match generated directory names and pytest's per-invocation prefixes."""
    return name in IGNORED_PARTS or name.startswith((".pytest-tmp-", ".pytest_cache-"))


def validate_module_sizes(root: Path = ROOT) -> list[str]:
    """Return configuration and source-size violations for ``root``."""
    root = root.resolve()
    config_path = root / "pyproject.toml"
    try:
        config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as ex:
        return [f"cannot read module-size configuration {config_path}: {ex}"]

    section = config.get("tool", {}).get("module-size-budgets")
    if not isinstance(section, dict):
        return ["pyproject.toml must define [tool.module-size-budgets]"]

    errors: list[str] = []
    expected_limits = set(DEFAULT_LIMITS)
    actual_limits = {key for key in section if key != "legacy"}
    if actual_limits != expected_limits:
        errors.append(
            "[tool.module-size-budgets] must define exactly "
            + ", ".join(sorted(expected_limits))
        )
    limits = dict(DEFAULT_LIMITS)
    for scope in sorted(expected_limits & actual_limits):
        value = section[scope]
        if not _is_positive_integer(value):
            errors.append(f"module-size limit for {scope} must be a positive integer")
        else:
            limits[scope] = value

    legacy = section.get("legacy", {})
    if not isinstance(legacy, dict):
        errors.append(
            "[tool.module-size-budgets.legacy] must be a table of exact paths"
        )
        legacy = {}

    valid_legacy: dict[str, int] = {}
    for relative, budget in sorted(legacy.items()):
        if not isinstance(relative, str):
            errors.append("legacy budget paths must be strings")
            continue
        normalized = PurePosixPath(relative)
        if (
            normalized.is_absolute()
            or normalized.as_posix() != relative
            or ".." in normalized.parts
            or any(character in relative for character in "*?[]")
            or not relative.endswith(".py")
            or not any(relative.startswith(scope + "/") for scope in expected_limits)
        ):
            errors.append(
                f"legacy budget path {relative!r} must be a normalized exact Python "
                "path under a managed source root"
            )
            continue
        if not _is_positive_integer(budget):
            errors.append(f"legacy budget for {relative} must be a positive integer")
            continue
        default = next(
            limits[scope]
            for scope in expected_limits
            if relative.startswith(scope + "/")
        )
        if budget <= default:
            errors.append(
                f"legacy budget for {relative} is obsolete at {budget} lines; "
                f"remove it because the default is {default}"
            )
            continue
        valid_legacy[relative] = budget

    source_files = _source_files(root)
    for relative in valid_legacy:
        if relative not in source_files:
            errors.append(f"legacy budget for {relative} is unused; remove it")

    for relative, path in source_files.items():
        try:
            count = len(path.read_text(encoding="utf-8").splitlines())
        except (OSError, UnicodeDecodeError) as ex:
            errors.append(f"cannot count Python source lines in {relative}: {ex}")
            continue
        default = next(
            limits[scope]
            for scope in expected_limits
            if relative.startswith(scope + "/")
        )
        budget = valid_legacy.get(relative)
        if budget is None:
            if count > default:
                errors.append(
                    f"{relative}: {count} physical lines exceeds default maximum "
                    f"{default}; refactor or request a reviewed exact-path exception"
                )
        elif count > budget:
            errors.append(
                f"{relative}: {count} physical lines exceeds legacy maximum {budget}; "
                "refactor or justify and review an explicit budget increase"
            )
        elif count < budget:
            if count <= default:
                errors.append(
                    f"{relative}: {count} physical lines is within default maximum "
                    f"{default}; remove its obsolete legacy budget {budget}"
                )
            else:
                errors.append(
                    f"{relative}: {count} physical lines is below legacy ceiling "
                    f"{budget}; lower the declared budget to {count}"
                )
    return sorted(errors)


def main() -> int:
    """Run the size check, optionally against an isolated fixture repository."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    errors = validate_module_sizes(args.root)
    if errors:
        print("Python module-size validation failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print("Python module-size validation passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
