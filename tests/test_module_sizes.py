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


def make_repository(
    tmp_path: Path,
    *,
    runtime_limit: int = 2,
    scripts_limit: int = 2,
    tests_limit: int = 2,
    legacy: dict[str, int] | None = None,
) -> Path:
    """Create a minimal repository tree with the real TOML configuration shape."""
    legacy_lines = "\n".join(
        f'"{path}" = {budget}' for path, budget in (legacy or {}).items()
    )
    (tmp_path / "pyproject.toml").write_text(
        "\n".join(
            [
                "[tool.module-size-budgets]",
                f'"custom_components/allpowers_ble" = {runtime_limit}',
                f'"scripts" = {scripts_limit}',
                f'"tests" = {tests_limit}',
                "",
                "[tool.module-size-budgets.legacy]",
                legacy_lines,
                "",
            ]
        ),
        encoding="utf-8",
    )
    for directory in ("custom_components/allpowers_ble", "scripts", "tests"):
        (tmp_path / directory).mkdir(parents=True)
    return tmp_path


def write_source(root: Path, relative: str, lines: int) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join("pass" for _ in range(lines)), encoding="utf-8")


@pytest.mark.parametrize(
    ("relative", "limit"),
    [
        ("custom_components/allpowers_ble/a.py", 2),
        ("scripts/a.py", 2),
        ("tests/a.py", 2),
    ],
)
def test_default_limit_accepts_below_and_at_boundary(
    tmp_path: Path, relative: str, limit: int
) -> None:
    root = make_repository(tmp_path)
    write_source(root, relative, limit - 1)
    assert validate_module_sizes(root) == []
    write_source(root, relative, limit)
    assert validate_module_sizes(root) == []


@pytest.mark.parametrize(
    "relative",
    [
        "custom_components/allpowers_ble/a.py",
        "scripts/a.py",
        "tests/a.py",
    ],
)
def test_default_limit_rejects_one_line_over(tmp_path: Path, relative: str) -> None:
    root = make_repository(tmp_path)
    write_source(root, relative, 3)
    assert (
        "3 physical lines exceeds default maximum 2" in validate_module_sizes(root)[0]
    )


@pytest.mark.parametrize(
    ("relative", "limit"),
    [
        ("custom_components/allpowers_ble/a.py", 3),
        ("scripts/a.py", 2),
        ("tests/a.py", 4),
    ],
)
def test_each_scope_uses_its_own_configured_limit(
    tmp_path: Path, relative: str, limit: int
) -> None:
    root = make_repository(
        tmp_path,
        runtime_limit=3,
        scripts_limit=2,
        tests_limit=4,
    )
    write_source(root, relative, limit)
    assert validate_module_sizes(root) == []
    write_source(root, relative, limit + 1)
    assert f"exceeds default maximum {limit}" in validate_module_sizes(root)[0]


def test_line_count_includes_blank_and_comment_lines_with_trailing_newline(
    tmp_path: Path,
) -> None:
    root = make_repository(tmp_path, scripts_limit=2)
    (root / "scripts" / "physical.py").write_text(
        "pass\n\n# comment\n", encoding="utf-8"
    )
    assert validate_module_sizes(root) == [
        "scripts/physical.py: 3 physical lines exceeds default maximum 2; "
        "refactor or request a reviewed exact-path exception"
    ]


def test_new_oversize_file_fails_recursively_with_path_and_count(
    tmp_path: Path,
) -> None:
    root = make_repository(tmp_path)
    write_source(root, "scripts/nested/new.py", 3)
    errors = validate_module_sizes(root)
    assert errors == [
        "scripts/nested/new.py: 3 physical lines exceeds default maximum 2; "
        "refactor or request a reviewed exact-path exception"
    ]


def test_legacy_budget_accepts_exact_ceiling_and_rejects_growth(tmp_path: Path) -> None:
    relative = "scripts/legacy.py"
    root = make_repository(tmp_path, legacy={relative: 4})
    write_source(root, relative, 4)
    assert validate_module_sizes(root) == []
    write_source(root, relative, 5)
    assert "exceeds legacy maximum 4" in validate_module_sizes(root)[0]


def test_legacy_budget_must_shrink_with_file_and_be_removed_at_default(
    tmp_path: Path,
) -> None:
    relative = "scripts/legacy.py"
    root = make_repository(tmp_path, legacy={relative: 4})
    write_source(root, relative, 3)
    assert "lower the declared budget to 3" in validate_module_sizes(root)[0]
    write_source(root, relative, 2)
    assert "remove its obsolete legacy budget 4" in validate_module_sizes(root)[0]


@pytest.mark.parametrize(
    "legacy",
    [
        {"scripts/*.py": 4},
        {"scripts/../outside.py": 4},
        {"README.py": 4},
        {"scripts/bad.py": 0},
    ],
)
def test_invalid_or_broad_legacy_path_is_rejected(
    tmp_path: Path, legacy: dict[str, int]
) -> None:
    root = make_repository(tmp_path, legacy=legacy)
    errors = validate_module_sizes(root)
    assert errors
    if "*" in next(iter(legacy)):
        assert "normalized exact Python path" in errors[0]


def test_unused_legacy_exception_is_rejected(tmp_path: Path) -> None:
    root = make_repository(tmp_path, legacy={"scripts/missing.py": 4})
    assert "is unused; remove it" in validate_module_sizes(root)[0]


@pytest.mark.parametrize("raw_limit", ["0", "-1", "true", '"2"'])
def test_default_limit_must_be_a_positive_integer(
    tmp_path: Path, raw_limit: str
) -> None:
    root = make_repository(tmp_path)
    config = (root / "pyproject.toml").read_text(encoding="utf-8")
    (root / "pyproject.toml").write_text(
        config.replace(
            '"custom_components/allpowers_ble" = 2',
            f'"custom_components/allpowers_ble" = {raw_limit}',
        ),
        encoding="utf-8",
    )
    assert "must be a positive integer" in validate_module_sizes(root)[0]


def test_non_python_and_out_of_scope_files_are_not_scanned(tmp_path: Path) -> None:
    root = make_repository(tmp_path)
    write_source(root, "custom_components/other_integration/large.py", 20)
    write_source(root, "docs/large.py", 20)
    assert validate_module_sizes(root) == []


def test_generated_directories_are_not_scanned(tmp_path: Path) -> None:
    root = make_repository(tmp_path)
    write_source(root, "scripts/__pycache__/cache.py", 3)
    write_source(root, "tests/.venv/lib/noise.py", 3)
    write_source(root, "scripts/.venv-hil/lib/python3.14/site-packages/noise.py", 3)
    write_source(root, "scripts/env/lib/python3.14/site-packages/noise.py", 3)
    write_source(root, "tests/.pytest-tmp-unit/noise.py", 3)
    write_source(root, "tests/.pytest_cache-unit/noise.py", 3)
    (root / "scripts" / "data.txt").write_text("x\n" * 10, encoding="utf-8")
    assert validate_module_sizes(root) == []


def test_oversized_source_next_to_generated_directories_still_fails(
    tmp_path: Path,
) -> None:
    root = make_repository(tmp_path)
    write_source(root, "scripts/env/lib/noise.py", 3)
    write_source(root, "scripts/vendor/large.py", 3)
    assert validate_module_sizes(root) == [
        "scripts/vendor/large.py: 3 physical lines exceeds default maximum 2; "
        "refactor or request a reviewed exact-path exception"
    ]


def test_pre_commit_hook_runs_the_full_tree_independently_of_filenames() -> None:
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


def test_real_command_fails_for_injected_oversize_module(tmp_path: Path) -> None:
    root = make_repository(tmp_path)
    write_source(root, "tests/nested/too_large.py", 3)
    result = subprocess.run(
        [sys.executable, str(CHECKER), "--root", str(root)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "tests/nested/too_large.py: 3 physical lines" in result.stderr


def test_repository_validator_commands_leave_a_clean_checkout(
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
