"""Tests for the full-tree Python module-size guardrail."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts.check_module_sizes import validate_module_sizes

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CHECKER = PROJECT_ROOT / "scripts" / "check_module_sizes.py"
LEGACY_SECTION = "[tool.module-size-budgets.legacy]"
EXPECTED_LIMITS = {
    "custom_components/allpowers_ble": 600,
    "scripts": 600,
    "tests": 1000,
}


def make_repository(
    tmp_path: Path,
    *,
    legacy: str | None = None,
    limits: dict[str, str] | None = None,
) -> Path:
    """Create a minimal repository with optional TOML policy mutations."""
    configured = {scope: str(limit) for scope, limit in EXPECTED_LIMITS.items()}
    configured.update(limits or {})
    lines = [
        "[tool.module-size-budgets]",
        *(f'"{scope}" = {value}' for scope, value in configured.items()),
    ]
    if legacy is not None:
        lines.extend(["", legacy])
    (tmp_path / "pyproject.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    for directory in EXPECTED_LIMITS:
        (tmp_path / directory).mkdir(parents=True)
    return tmp_path


def write_source(root: Path, relative: str, lines: int) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join("pass" for _ in range(lines)), encoding="utf-8")


def run_checker(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), "--root", str(root)],
        check=False,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("legacy", [None, LEGACY_SECTION])
def test_absent_or_empty_legacy_table_passes(
    tmp_path: Path, legacy: str | None
) -> None:
    assert validate_module_sizes(make_repository(tmp_path, legacy=legacy)) == []
    result = run_checker(tmp_path)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("relative", "limit"),
    [(f"{scope}/fixture.py", limit) for scope, limit in EXPECTED_LIMITS.items()],
)
def test_fixed_limits_accept_boundary_and_reject_one_over(
    tmp_path: Path, relative: str, limit: int
) -> None:
    root = make_repository(tmp_path)
    write_source(root, relative, limit)
    assert validate_module_sizes(root) == []
    write_source(root, relative, limit + 1)
    assert validate_module_sizes(root) == [
        f"{relative}: {limit + 1} physical lines exceeds fixed maximum {limit}; "
        "refactor the module"
    ]


@pytest.mark.parametrize(
    ("scope", "raw_limit"),
    [
        (scope, str(limit + step))
        for scope, limit in EXPECTED_LIMITS.items()
        for step in (-1, 1)
    ]
    + [("scripts", "true"), ("scripts", '"600"'), ("scripts", "600.0")],
)
def test_toml_cannot_change_approved_limits(
    tmp_path: Path, scope: str, raw_limit: str
) -> None:
    root = make_repository(tmp_path, limits={scope: raw_limit})
    assert validate_module_sizes(root) == [
        f"module-size limit for {scope} must equal approved fixed limit "
        f"{EXPECTED_LIMITS[scope]}"
    ]


def test_line_count_includes_blank_and_comment_lines_with_trailing_newline(
    tmp_path: Path,
) -> None:
    root = make_repository(tmp_path)
    (root / "scripts" / "physical.py").write_text(
        "\n".join(["pass"] * 599 + ["", "# comment"]) + "\n",
        encoding="utf-8",
    )
    assert validate_module_sizes(root) == [
        "scripts/physical.py: 601 physical lines exceeds fixed maximum 600; "
        "refactor the module"
    ]


def test_nested_oversized_module_is_rejected(tmp_path: Path) -> None:
    root = make_repository(tmp_path)
    write_source(root, "scripts/nested/large.py", 601)
    assert (
        "scripts/nested/large.py: 601 physical lines" in validate_module_sizes(root)[0]
    )


@pytest.mark.parametrize(
    ("legacy", "limits", "source", "diagnostic"),
    [
        (
            f'{LEGACY_SECTION}\n"scripts/large.py" = 601',
            None,
            ("scripts/large.py", 601),
            "exceptions are prohibited",
        ),
        ("legacy = 1", None, None, f"{LEGACY_SECTION} must be a table"),
        (None, {"scripts": "601"}, None, "approved fixed limit 600"),
        (None, None, ("scripts/large.py", 601), "exceeds fixed maximum 600"),
    ],
)
def test_real_command_rejects_exception_malformed_table_limit_change_and_oversize(
    tmp_path: Path,
    legacy: str | None,
    limits: dict[str, str] | None,
    source: tuple[str, int] | None,
    diagnostic: str,
) -> None:
    root = make_repository(tmp_path, legacy=legacy, limits=limits)
    if source is not None:
        write_source(root, *source)
    result = run_checker(root)
    assert result.returncode == 1
    assert diagnostic in result.stderr


def test_non_python_and_out_of_scope_files_are_not_scanned(tmp_path: Path) -> None:
    root = make_repository(tmp_path)
    write_source(root, "custom_components/other_integration/large.py", 601)
    write_source(root, "docs/large.py", 1001)
    write_source(root, "scripts/large.txt", 1001)
    assert validate_module_sizes(root) == []


def test_generated_directories_are_not_scanned(tmp_path: Path) -> None:
    root = make_repository(tmp_path)
    write_source(root, "scripts/__pycache__/cache.py", 601)
    write_source(root, "tests/.venv/lib/noise.py", 1001)
    write_source(root, "scripts/.venv-hil/lib/noise.py", 601)
    write_source(root, "scripts/env/lib/noise.py", 601)
    write_source(root, "tests/.pytest-tmp-unit/noise.py", 1001)
    write_source(root, "tests/.pytest_cache-unit/noise.py", 1001)
    write_source(root, "scripts/vendor/large.py", 601)
    assert validate_module_sizes(root) == [
        "scripts/vendor/large.py: 601 physical lines exceeds fixed maximum 600; "
        "refactor the module"
    ]


def test_pre_commit_hook_runs_full_tree_independently_of_filenames() -> None:
    config = yaml.safe_load(
        (PROJECT_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    )
    hooks = [
        hook
        for repository in config["repos"]
        for hook in repository.get("hooks", [])
        if hook["id"] == "module-size-budgets"
    ]
    assert hooks == [
        {
            "id": "module-size-budgets",
            "name": "Python module-size budgets",
            "entry": "python scripts/check_module_sizes.py",
            "language": "system",
            "pass_filenames": False,
            "always_run": True,
        }
    ]


def test_repository_validation_and_make_validate_enforce_fixed_limits(
    tmp_path: Path,
) -> None:
    checkout = tmp_path / "checkout"
    ignored = shutil.ignore_patterns(
        ".git",
        ".agents",
        ".coverage*",
        ".mypy_cache",
        ".pytest_cache*",
        ".pytest-tmp-*",
        ".ruff_cache",
        ".venv*",
        "__pycache__",
        "dist",
        "htmlcov",
    )
    shutil.copytree(PROJECT_ROOT, checkout, ignore=ignored)
    environment = os.environ.copy()
    environment.pop("PYTHONDONTWRITEBYTECODE", None)

    for command in (
        [sys.executable, "scripts/validate_repository.py"],
        ["make", "validate"],
    ):
        result = subprocess.run(
            command,
            cwd=checkout,
            env=environment,
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert not list(checkout.rglob("__pycache__"))

    config = checkout / "pyproject.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace("scripts = 600", "scripts = 601"),
        encoding="utf-8",
    )
    result = subprocess.run(
        ["make", "validate"],
        cwd=checkout,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "must equal approved fixed limit 600" in result.stdout + result.stderr
