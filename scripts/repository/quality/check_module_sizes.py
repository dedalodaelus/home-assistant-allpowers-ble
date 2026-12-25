#!/usr/bin/env python3
"""Enforce module and AST function-span budgets for repository Python."""

from __future__ import annotations

import argparse
import ast
import os
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_LIMITS = {
    "custom_components/allpowers_ble": 600,
    "scripts": 600,
    "tests": 1000,
}
ABSOLUTE_LIMITS = {
    "custom_components/allpowers_ble": 900,
    "scripts": 900,
    "tests": 1500,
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
FUNCTION_SPAN_LIMITS = {
    "custom_components/allpowers_ble": 200,
    "scripts": 200,
    "tests": 300,
}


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


def _configured_limits(section: dict[str, Any]) -> list[str]:
    expected_limits = set(DEFAULT_LIMITS)
    actual_limits = {key for key in section if key not in {"legacy", "exceptions"}}
    errors = []
    if actual_limits != expected_limits:
        errors.append(
            "[tool.module-size-budgets] must define exactly "
            + ", ".join(sorted(expected_limits))
        )
    for scope in sorted(expected_limits & actual_limits):
        value = section[scope]
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or value != DEFAULT_LIMITS[scope]
        ):
            errors.append(
                f"module-size limit for {scope} must equal approved fixed limit "
                f"{DEFAULT_LIMITS[scope]}"
            )
    return errors


def _validate_legacy_budgets(section: dict[str, Any]) -> list[str]:
    legacy = section.get("legacy", {})
    if not isinstance(legacy, dict):
        return ["[tool.module-size-budgets.legacy] must be a table"]
    if legacy:
        return [
            "[tool.module-size-budgets.legacy] must be empty; legacy allowances are prohibited"
        ]
    return []


def _configured_exceptions(
    section: dict[str, Any], source_files: dict[str, Path]
) -> tuple[dict[str, int], list[str]]:
    configured = section.get("exceptions", {})
    if not isinstance(configured, dict):
        return {}, ["[tool.module-size-budgets.exceptions] must be a table"]

    limits: dict[str, int] = {}
    errors: list[str] = []
    for relative, entry in sorted(configured.items()):
        if not isinstance(relative, str):
            errors.append("module-size exception paths must be strings")
            continue
        if (
            not relative.endswith(".py")
            or relative.startswith("/")
            or "\\" in relative
            or any(part in {"", ".", ".."} for part in relative.split("/"))
            or any(char in relative for char in "*?[]")
        ):
            errors.append(
                f"invalid exact Python source path for module-size exception: {relative!r}"
            )
            continue
        scope = next(
            (scope for scope in DEFAULT_LIMITS if relative.startswith(scope + "/")),
            None,
        )
        if scope is None:
            errors.append(
                f"module-size exception path is outside owned source scopes: {relative}"
            )
            continue
        if relative not in source_files:
            errors.append(
                f"module-size exception path must identify an existing owned Python source file: {relative}"
            )
            continue
        if not isinstance(entry, dict):
            errors.append(f"module-size exception for {relative} must be a table")
            continue
        if set(entry) != {"max_lines", "reason"}:
            errors.append(
                f"module-size exception for {relative} must define exactly max_lines and reason"
            )
            continue
        maximum = entry["max_lines"]
        if not isinstance(maximum, int) or isinstance(maximum, bool):
            errors.append(
                f"module-size exception max_lines for {relative} must be an integer"
            )
            continue
        if not DEFAULT_LIMITS[scope] < maximum <= ABSOLUTE_LIMITS[scope]:
            errors.append(
                f"module-size exception max_lines for {relative} must be greater than "
                f"{DEFAULT_LIMITS[scope]} and no greater than {ABSOLUTE_LIMITS[scope]}"
            )
            continue
        reason = entry["reason"]
        if not isinstance(reason, str) or not reason.strip():
            errors.append(
                f"module-size exception reason for {relative} must be nonempty text"
            )
            continue
        limits[relative] = maximum
    return limits, errors


def _source_size_errors(
    relative: str,
    path: Path,
    exception_limits: dict[str, int],
) -> list[str]:
    try:
        count = len(path.read_text(encoding="utf-8").splitlines())
    except (OSError, UnicodeDecodeError) as ex:
        return [f"cannot count Python source lines in {relative}: {ex}"]
    default = next(
        DEFAULT_LIMITS[scope]
        for scope in DEFAULT_LIMITS
        if relative.startswith(scope + "/")
    )
    maximum = exception_limits.get(relative, default)
    if count > maximum:
        label = "approved maximum" if relative in exception_limits else "fixed maximum"
        return [
            f"{relative}: {count} physical lines exceeds {label} "
            f"{maximum}; refactor the module"
        ]
    return []


def _function_span_errors(relative: str, path: Path) -> list[str]:
    """Check every function/method using its inclusive AST source span."""
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=relative)
    except (OSError, UnicodeDecodeError, SyntaxError) as ex:
        return [f"cannot parse Python source {relative}: {ex}"]
    scope = next(
        scope for scope in FUNCTION_SPAN_LIMITS if relative.startswith(scope + "/")
    )
    maximum = FUNCTION_SPAN_LIMITS[scope]
    errors: list[str] = []

    def visit(node: ast.AST, parents: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualified_name = ".".join((*parents, child.name))
                end = child.end_lineno or child.lineno
                span = end - child.lineno + 1
                if span > maximum:
                    errors.append(
                        f"{relative}:{child.lineno}: {qualified_name} spans {span} "
                        f"physical lines; maximum is {maximum}"
                    )
                visit(child, (*parents, child.name))
            elif isinstance(child, ast.ClassDef):
                visit(child, (*parents, child.name))
            else:
                visit(child, parents)

    visit(tree, ())
    return errors


def function_span_inventory(
    root: Path = ROOT,
) -> list[tuple[str, str, int, int]]:
    """Return source function spans with their approved limits for reports."""
    root = root.resolve()
    inventory: list[tuple[str, str, int, int]] = []
    for relative, path in _source_files(root).items():
        scope = next(
            scope for scope in FUNCTION_SPAN_LIMITS if relative.startswith(scope + "/")
        )
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=relative)
        except (OSError, UnicodeDecodeError, SyntaxError) as ex:
            raise ValueError(f"cannot inventory Python source {relative}: {ex}") from ex

        def visit(
            node: ast.AST,
            parents: tuple[str, ...],
            relative_path: str = relative,
            function_limit: int = FUNCTION_SPAN_LIMITS[scope],
        ) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    name = ".".join((*parents, child.name))
                    end = child.end_lineno or child.lineno
                    inventory.append(
                        (
                            relative_path,
                            name,
                            end - child.lineno + 1,
                            function_limit,
                        )
                    )
                    visit(child, (*parents, child.name), relative_path, function_limit)
                elif isinstance(child, ast.ClassDef):
                    visit(child, (*parents, child.name), relative_path, function_limit)
                else:
                    visit(child, parents, relative_path, function_limit)

        visit(tree, ())
    return inventory


def _configured_function_limits(section: dict[str, Any]) -> list[str]:
    expected_limits = set(FUNCTION_SPAN_LIMITS)
    errors = []
    if set(section) != expected_limits:
        errors.append(
            "[tool.function-span-budgets] must define exactly "
            + ", ".join(sorted(expected_limits))
        )
    for scope in sorted(expected_limits & set(section)):
        value = section[scope]
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or value != FUNCTION_SPAN_LIMITS[scope]
        ):
            errors.append(
                f"function-span limit for {scope} must equal approved fixed limit "
                f"{FUNCTION_SPAN_LIMITS[scope]}"
            )
    return errors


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

    source_files = _source_files(root)
    errors = _configured_limits(section)
    errors.extend(_validate_legacy_budgets(section))
    exception_limits, exception_errors = _configured_exceptions(section, source_files)
    errors.extend(exception_errors)

    function_section = config.get("tool", {}).get("function-span-budgets")
    if not isinstance(function_section, dict):
        errors.append("pyproject.toml must define [tool.function-span-budgets]")
    else:
        errors.extend(_configured_function_limits(function_section))

    for relative, path in source_files.items():
        errors.extend(_source_size_errors(relative, path, exception_limits))
        errors.extend(_function_span_errors(relative, path))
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
    print("Python size and function-span validation passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
